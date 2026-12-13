from pathlib import Path
from typing import BinaryIO

import pytest
from nautionette_backend import backup_jobs
from nautionette_backend.backup_admission import BackupDrainTimeout, BackupPhase, BackupRecoveryRequired
from nautionette_backend.backup_jobs import BackupJobBusy, BackupJobRequest, BackupJobs
from nautionette_backend.backup_storage import DatasetSize

_REQUEST = BackupJobRequest(destination="download", recipient="age1" + "q" * 58)


class Adapter:
    def __init__(self, jobs: BackupJobs) -> None:
        self.jobs = jobs
        self.events: list[str] = []
        self.drain_timeout = False
        self.release_failed = False

    def datasets(self) -> list[DatasetSize]:
        return [DatasetSize(name="backend", bytes=1, entries=1)]

    def fence_starts(self, deadline: float) -> None:
        assert self.jobs.admission.phase() is BackupPhase.DRAINING
        self.events.append("starts")
        if self.drain_timeout:
            raise BackupDrainTimeout

    def quiesce(self, deadline: float) -> None:
        assert self.jobs.admission.phase() is BackupPhase.DRAINING
        self.events.append("quiescent")

    def capture(self, snapshot: Path) -> None:
        assert self.jobs.admission.phase() is BackupPhase.READ_ONLY
        self.events.append("capture")
        (snapshot / "manifest.json").write_text("{}")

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


def test_only_sealed_snapshot_is_published_after_reopening(
    jobs: BackupJobs, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = Adapter(jobs)

    def package(snapshot: Path, output: Path, *, recipient: str) -> None:
        assert recipient == _REQUEST.recipient
        assert jobs.admission.phase() is BackupPhase.OPEN
        assert (snapshot / "manifest.json").is_file()
        adapter.events.append("package")
        output.write_bytes(b"ciphertext")

    monkeypatch.setattr(backup_jobs, "package_snapshot", package)
    job = jobs.reserve(_REQUEST)
    with pytest.raises(BackupJobBusy):
        jobs.reserve(_REQUEST)
    assert jobs.download(job.id) is None
    jobs.run(job, _REQUEST.recipient, lambda job_id: adapter if job_id == job.id else pytest.fail(job_id))
    assert adapter.events == ["starts", "quiescent", "capture", "release", "reopened", "package"]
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
    jobs.run(job, _REQUEST.recipient, lambda _: adapter)
    assert adapter.events == ["starts", "release", "reopened"]
    assert jobs.admission.phase() is BackupPhase.OPEN
    assert job.status == "failed"
    assert jobs.download(job.id) is None
    assert not list(jobs.scratch.iterdir())


def test_uncertain_release_retains_hold_and_scratch(jobs: BackupJobs) -> None:
    adapter = Adapter(jobs)
    adapter.release_failed = True
    job = jobs.reserve(_REQUEST)
    jobs.run(job, _REQUEST.recipient, lambda _: adapter)
    assert adapter.events == ["starts", "quiescent", "capture", "release"]
    assert jobs.admission.phase() is BackupPhase.READ_ONLY
    assert job.status == "failed"
    assert jobs.download(job.id) is None
    jobs.reconcile_job()
    assert (jobs.scratch / f"snapshot-{job.id}").is_dir()
    with pytest.raises(BackupJobBusy):
        jobs.reserve(_REQUEST)


def test_restart_never_publishes_queued_job(jobs: BackupJobs) -> None:
    job = jobs.reserve(_REQUEST)
    jobs.reconcile_job()
    latest = jobs.overview().job
    assert latest is not None and latest.status == "failed"
    assert jobs.reserve(_REQUEST).id != job.id
