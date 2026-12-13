"""Durable state and publication for an in-app backup job.

This module does not declare stores quiescent: the deployment's capture adapter
must verify that property independently before returning a sealed snapshot.
"""

import fcntl
import logging
import os
import stat
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, BinaryIO, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .backup_admission import BackupAdmission, BackupDrainTimeout, BackupPhase, BackupRecoveryRequired
from .backup_archive import validate_recipient
from .backup_storage import (
    BackupEstimate,
    BackupStorageError,
    DatasetSize,
    Destination,
    estimate_storage,
    mounted_directory,
    require_target_space,
)

logger = logging.getLogger(__name__)
BackupID = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
JobStatus = Literal["queued", "draining", "capturing", "packaging", "ready", "failed", "expired"]
PhaseStatus = Literal["open", "draining", "read-only", "recovery-required"]
_RUNNING = {"queued", "draining", "capturing", "packaging"}
_DOWNLOAD_SECONDS = 24 * 3600


class BackupJobBusy(RuntimeError):
    pass


class BackupJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    destination: Destination
    recipient: str = Field(pattern=r"^age1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{58}$")


class BackupJob(BaseModel):
    id: BackupID
    destination: Destination
    status: JobStatus
    created_at: float
    expires_at: float | None = None
    bytes: int | None = None
    message: str = ""


class BackupOverview(BaseModel):
    available: bool = False
    phase: PhaseStatus = "open"
    mounted_destination: bool = False
    job: BackupJob | None = None


class DatasetInventory(Protocol):
    def capacity(self) -> tuple[list[DatasetSize], int, int]: ...


class CaptureAdapter(DatasetInventory, Protocol):
    def fence_starts(self, deadline: float) -> None:
        """Fence independent start controllers before waiting for local work."""

    def quiesce(self, deadline: float) -> None:
        """Drain independent workers before local mutation admission closes."""

    def capture(self) -> None:
        """Seal a verified snapshot in the capture service's private storage."""

    def package(self, destination: Path, *, recipient: str) -> None:
        """Publish only a complete encrypted archive."""

    def discard(self) -> None:
        """Release the private staged snapshot."""

    def release(self) -> None:
        """Reconcile external participants. Raise on uncertainty, never start new work here."""

    def reopened(self) -> None:
        """Release local execution admission only after the durable phase is open."""


def _save_job(path: Path, job: BackupJob) -> None:
    temp: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=".job-", delete=False) as file:
            temp = Path(file.name)
            file.write(job.model_dump_json().encode())
            file.flush()
            os.fsync(file.fileno())
        temp.replace(path)
        fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


class BackupJobs:
    def __init__(
        self,
        control: Path,
        scratch: Path,
        mount: Path | None,
        *,
        drain_seconds: float,
        mount_identity: str = "",
    ) -> None:
        self.control = control
        self.scratch = scratch
        self.mount = mount
        self.mount_identity = mount_identity
        self.drain_seconds = drain_seconds
        self.admission = BackupAdmission(control)
        self._job_path = control / "job.json"

    @contextmanager
    def _lock(self) -> Generator[None]:
        fd = os.open(self.control / "jobs.lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BackupJobBusy("Another backup operation is active") from None
            yield
        finally:
            os.close(fd)

    def _job(self) -> BackupJob | None:
        try:
            return BackupJob.model_validate_json(self._job_path.read_bytes())
        except FileNotFoundError:
            return None

    def _update(self, job: BackupJob, status: JobStatus, *, message: str = "") -> None:
        job.status = status
        job.message = message
        _save_job(self._job_path, job)

    @contextmanager
    def _target(self, destination: Destination) -> Generator[Path]:
        if destination == "download":
            yield self.scratch
        elif self.mount is not None:
            with mounted_directory(self.mount, self.mount_identity) as target:
                yield target
        else:
            raise BackupStorageError("No mounted backup destination is configured")

    def phase(self) -> PhaseStatus:
        try:
            phase = self.admission.phase()
            if phase is BackupPhase.OPEN:
                return "open"
            job = self._job()
            if job is not None and job.status in _RUNNING:
                return phase.value
        except (BackupRecoveryRequired, OSError, ValueError):
            pass
        return "recovery-required"

    def overview(self) -> BackupOverview:
        phase = self.phase()
        mounted = False
        if self.mount is not None:
            try:
                with mounted_directory(self.mount, self.mount_identity):
                    mounted = True
            except BackupStorageError:
                pass
        job = self._job()
        if job is not None and job.expires_at is not None and job.expires_at <= time.time():
            job.status = "expired"
        return BackupOverview(
            available=phase != "recovery-required", phase=phase, mounted_destination=mounted, job=job
        )

    def _path(self, job_id: str) -> Path:
        return self.scratch / f"denkzeug-{job_id}.tar.gz.age"

    def estimate(self, adapter: DatasetInventory, destination: Destination) -> BackupEstimate:
        with self._target(destination) as target:
            return estimate_storage(*adapter.capacity(), target)

    def reserve(self, request: BackupJobRequest) -> BackupJob:
        with self._lock():
            if self.admission.phase() is not BackupPhase.OPEN:
                raise BackupJobBusy("A backup hold is still active")
            previous = self._job()
            if previous is not None and previous.status in _RUNNING:
                raise BackupJobBusy("A backup is already running")
            if previous is not None and previous.expires_at is not None and previous.expires_at > time.time():
                raise BackupJobBusy(
                    "An encrypted download is still available. Delete it before making another backup."
                )
            with self._target(request.destination):
                pass
            job = BackupJob(
                id=uuid4().hex, destination=request.destination, status="queued", created_at=time.time()
            )
            _save_job(self._job_path, job)
            if previous is not None and previous.destination == "download":
                self._path(previous.id).unlink(missing_ok=True)
            return job

    def run(self, job: BackupJob, recipient: str, adapter_factory: Callable[[str], CaptureAdapter]) -> None:
        with self._lock():
            adapter: CaptureAdapter | None = None
            try:
                persisted = self._job()
                if persisted is None or persisted.id != job.id or persisted.status != "queued":
                    return
                validate_recipient(recipient)
                adapter = adapter_factory(job.id)
                with self._target(job.destination) as target:
                    capacity = estimate_storage(*adapter.capacity(), target)
                    if not capacity.fits:
                        raise BackupStorageError("There is not enough space for this backup")
                    self._update(job, "draining")
                    try:
                        with self.admission.snapshot(
                            drain_timeout_seconds=self.drain_seconds,
                            before_drain=adapter.fence_starts,
                            before_read_only=adapter.quiesce,
                            before_reopen=adapter.release,
                        ):
                            self._update(job, "capturing")
                            if not estimate_storage(*adapter.capacity(), target).fits:
                                raise BackupStorageError("Free space changed during the drain")
                            adapter.capture()
                    finally:
                        if self.admission.phase() is BackupPhase.OPEN:
                            adapter.reopened()
                    self._update(job, "packaging")
                    require_target_space(target, capacity.target.required_bytes)
                    archive = target / self._path(job.id).name
                    adapter.package(archive, recipient=recipient)
                    job.bytes = archive.stat().st_size
                    if job.destination == "download":
                        job.expires_at = time.time() + _DOWNLOAD_SECONDS
                    self._update(job, "ready")
            except BackupDrainTimeout:
                self._update(job, "failed", message="Active work did not finish before the backup deadline.")
            except BackupStorageError as exc:
                self._update(job, "failed", message=str(exc))
            except BackupRecoveryRequired:
                logger.exception("Backup requires recovery", extra={"backup_id": job.id})
                self._update(
                    job, "failed", message="Backup stopped; the maintenance hold must be reconciled."
                )
            except Exception:  # noqa: BLE001 -- never expose upstream bodies or host paths
                logger.exception("Backup job failed", extra={"backup_id": job.id})
                self._update(job, "failed", message="Backup failed. No download was published.")
            finally:
                # A failed/crashed external copier may still own the directory.
                try:
                    reopened = self.admission.phase() is BackupPhase.OPEN
                except (BackupRecoveryRequired, OSError):
                    reopened = False
                if reopened and adapter is not None:
                    try:
                        adapter.discard()
                    except BackupStorageError:
                        logger.warning(
                            "Could not discard private backup staging", extra={"backup_id": job.id}
                        )

    def reconcile_job(self) -> None:
        """A backend restart cannot continue an in-flight coordinator or its secrets."""
        try:
            with self._lock():
                job = self._job()
                if job is None:
                    return
                if job.status in _RUNNING:
                    if self.admission.phase() is BackupPhase.OPEN:
                        message = "Backup was interrupted before publication."
                    else:
                        message = "Backup was interrupted; the maintenance hold must be reconciled."
                    self._update(job, "failed", message=message)
                if job.destination == "download" and (
                    job.status == "failed" or (job.expires_at is not None and job.expires_at <= time.time())
                ):
                    self._path(job.id).unlink(missing_ok=True)
                    if job.status == "ready":
                        job.expires_at = None
                        self._update(job, "expired")
        except BackupJobBusy:
            pass

    def delete_download(self, job_id: str) -> None:
        with self._lock():
            job = self._job()
            if (
                job is not None
                and job.id == job_id
                and job.destination == "download"
                and job.status == "ready"
            ):
                self._path(job_id).unlink(missing_ok=True)
                self._update(job, "expired", message="The encrypted download was deleted.")
                job.expires_at = None
                _save_job(self._job_path, job)

    def download(self, job_id: str) -> tuple[BinaryIO, int] | None:
        job = self._job()
        if (
            job is None
            or job.id != job_id
            or job.destination != "download"
            or job.status != "ready"
            or job.expires_at is None
            or job.expires_at <= time.time()
        ):
            return None
        try:
            fd = os.open(self._path(job_id), os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size != job.bytes:
            os.close(fd)
            return None
        return os.fdopen(fd, "rb"), info.st_size
