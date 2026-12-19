from pathlib import Path
from typing import BinaryIO

import pytest
from nautionette_backend import backup_jobs
from nautionette_backend.backup_admission import BackupDrainTimeout, BackupPhase, BackupRecoveryRequired
from nautionette_backend.backup_archive import MIN_OVERRIDE_FREE_BYTES
from nautionette_backend.backup_jobs import BackupJobBusy, BackupJobRequest, BackupJobs
from nautionette_backend.backup_storage import BackupStorageError, DatasetSize
from pydantic import ValidationError

_REQUEST = BackupJobRequest(destination="download", recipient="age1" + "q" * 58)


class Adapter:
    def __init__(self, jobs: BackupJobs) -> None:
        self.jobs = jobs
        self.events: list[str] = []
        self.drain_timeout = False
        self.release_failed = False

    def capacity(self) -> tuple[list[DatasetSize], int, int]:
        return [DatasetSize(name="backend", bytes=1, entries=1)], 10**12, self.jobs.scratch.stat().st_dev

    def fence_starts(self, deadline: float) -> None:
        assert self.jobs.admission.phase() is BackupPhase.DRAINING
        self.events.append("starts")
        if self.drain_timeout:
            raise BackupDrainTimeout

    def quiesce(self, deadline: float) -> None:
        assert self.jobs.admission.phase() is BackupPhase.DRAINING
        self.events.append("quiescent")

    def capture(self) -> None:
        assert self.jobs.admission.phase() is BackupPhase.READ_ONLY
        self.events.append("capture")

    def package(self, output: Path, *, recipient: str) -> None:
        assert recipient == _REQUEST.recipient
        assert self.jobs.admission.phase() is BackupPhase.OPEN
        assert "capture" in self.events
        self.events.append("package")
        output.write_bytes(b"ciphertext")

    def discard(self) -> None:
        self.events.append("discard")

    def release(self) -> None:
        assert self.jobs.admission.phase() is not BackupPhase.OPEN
        self.events.append("release")
        if self.release_failed:
            raise BackupRecoveryRequired

    def reopened(self) -> None:
        assert self.jobs.admission.phase() is BackupPhase.OPEN
        self.events.append("reopened")


@pytest.fixture
def jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BackupJobs:
    control, scratch = tmp_path / "control", tmp_path / "scratch"
    control.mkdir()
    scratch.mkdir()
    result = BackupJobs(control, scratch, None, drain_seconds=1)
    result.admission.initialize()
    monkeypatch.setattr(backup_jobs, "validate_recipient", lambda _: None)
    return result


def test_only_sealed_snapshot_is_published_after_reopening(jobs: BackupJobs) -> None:
    adapter = Adapter(jobs)
    job = jobs.reserve(_REQUEST)
    with pytest.raises(BackupJobBusy):
        jobs.reserve(_REQUEST)
    assert jobs.download(job.id) is None
    jobs.run(
        job,
        _REQUEST.recipient,
        lambda job_id, guard: adapter if job_id == job.id and not guard else pytest.fail(job_id),
    )
    assert adapter.events == ["starts", "quiescent", "capture", "release", "reopened", "package", "discard"]
    result = jobs.download(job.id)
    assert result is not None
    file: BinaryIO
    file, size = result
    with file:
        assert file.read() == b"ciphertext"
    assert size == 10
    assert not (jobs.scratch / f"snapshot-{job.id}").exists()
    with pytest.raises(BackupJobBusy):
        jobs.reserve(_REQUEST)
    jobs.delete_download(job.id)
    assert jobs.download(job.id) is None
    assert not list(jobs.scratch.iterdir())
    assert jobs.reserve(_REQUEST).id != job.id


def test_drain_timeout_aborts_and_releases_without_archive(jobs: BackupJobs) -> None:
    adapter = Adapter(jobs)
    adapter.drain_timeout = True
    job = jobs.reserve(_REQUEST)
    jobs.run(job, _REQUEST.recipient, lambda _, guard: adapter if not guard else pytest.fail())
    assert adapter.events == ["starts", "release", "reopened", "discard"]
    assert jobs.admission.phase() is BackupPhase.OPEN
    assert job.status == "failed"
    assert jobs.download(job.id) is None
    assert not list(jobs.scratch.iterdir())


def test_uncertain_release_retains_hold_and_scratch(jobs: BackupJobs) -> None:
    adapter = Adapter(jobs)
    adapter.release_failed = True
    job = jobs.reserve(_REQUEST)
    jobs.run(job, _REQUEST.recipient, lambda _, _guard: adapter)
    assert adapter.events == ["starts", "quiescent", "capture", "release"]
    assert jobs.admission.phase() is BackupPhase.READ_ONLY
    assert job.status == "failed"
    assert jobs.download(job.id) is None
    jobs.reconcile_job()
    assert "discard" not in adapter.events
    with pytest.raises(BackupJobBusy):
        jobs.reserve(_REQUEST)


@pytest.mark.parametrize("request_fields", [{"trigger": "scheduled"}, {"destination": "mount"}])
def test_only_manual_archived_backups_can_override(request_fields: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="manual backup to the archive volume"):
        BackupJobRequest.model_validate({**request_fields, "override_space_estimate": True})


@pytest.mark.parametrize("trigger", ["manual", "scheduled"])
def test_default_runs_still_reject_large_estimate(jobs: BackupJobs, monkeypatch, trigger: str) -> None:
    adapter = Adapter(jobs)
    free = MIN_OVERRIDE_FREE_BYTES + 100
    monkeypatch.setattr(
        adapter,
        "capacity",
        lambda: ([DatasetSize(name="projects", bytes=free, entries=1)], free, jobs.scratch.stat().st_dev),
    )
    job = jobs.reserve(BackupJobRequest.model_validate({"trigger": trigger}))
    jobs.run(job, _REQUEST.recipient, lambda _, guard: adapter if not guard else pytest.fail())
    assert job.status == "failed"
    assert "not enough space" in job.message
    assert adapter.events == ["discard"]


@pytest.mark.parametrize("stage", ["success", "before_drain", "after_drain", "capture", "package"])
def test_manual_override_keeps_low_space_guard_and_cleans_staging(
    jobs: BackupJobs, monkeypatch, stage: str
) -> None:
    jobs.persistent_store = True
    previous = jobs.scratch / f"denkzeug-{'a' * 32}.tar.gz.age"
    previous.write_bytes(b"saved backup")
    adapter = Adapter(jobs)
    devices = jobs.scratch.stat().st_dev
    free = MIN_OVERRIDE_FREE_BYTES
    nominal_free = free + 64 * 1024**2
    capacities = iter(
        [free if stage == "before_drain" else nominal_free, free if stage == "after_drain" else nominal_free]
    )
    monkeypatch.setattr(
        adapter,
        "capacity",
        lambda: ([DatasetSize(name="projects", bytes=2 * 1024**3, entries=1)], next(capacities), devices),
    )
    monkeypatch.setattr("nautionette_backend.backup_storage._available", lambda _: nominal_free)

    def fail(*_args: object, **_kwargs: object) -> None:
        adapter.events.append(stage)
        raise BackupStorageError("Backup stopped to keep at least 1 GiB free.")

    if stage in {"capture", "package"}:
        monkeypatch.setattr(adapter, stage, fail)
    job = jobs.reserve(BackupJobRequest(override_space_estimate=True))
    assert jobs.overview().job == job
    jobs.run(job, _REQUEST.recipient, lambda _, guard: adapter if guard else pytest.fail())
    assert jobs.admission.phase() is BackupPhase.OPEN
    assert adapter.events[-1] == "discard"
    assert previous.read_bytes() == b"saved backup"
    assert (job.status == "ready") == (stage == "success")
    assert (jobs.download(job.id) is not None) == (stage == "success")
    if stage != "success":
        assert "1 GiB free" in job.message
        assert jobs.list_backups()[0].id == "a" * 32
        assert len(jobs.list_backups()) == 1
    if stage in {"before_drain", "after_drain", "capture"}:
        assert "package" not in adapter.events
    if stage != "before_drain":
        assert "reopened" in adapter.events


def test_backup_reservation_rejects_deployment_and_restore_recovery(jobs: BackupJobs) -> None:
    for name in (".broker-deployment", ".broker-live-capture.json"):
        marker = jobs.control / name
        marker.touch()
        with pytest.raises(BackupJobBusy):
            jobs.reserve(_REQUEST)
        marker.unlink()
    assert jobs.reserve(_REQUEST).status == "queued"


def test_restart_never_publishes_queued_job(jobs: BackupJobs) -> None:
    job = jobs.reserve(_REQUEST)
    jobs.reconcile_job()
    latest = jobs.overview().job
    assert latest is not None and latest.status == "failed"
    assert jobs.reserve(_REQUEST).id != job.id
