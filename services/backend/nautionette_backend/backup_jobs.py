"""Durable state, saved archive store, scheduling policy, and publication for instance backups.

This module does not declare stores quiescent: the deployment's capture adapter
must verify that property independently before returning a sealed snapshot.
"""

from __future__ import annotations

import fcntl
import hashlib
import logging
import os
import stat
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, BinaryIO, Literal, Protocol
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .backup_admission import BackupAdmission, BackupDrainTimeout, BackupPhase, BackupRecoveryRequired
from .backup_archive import MIN_OVERRIDE_FREE_BYTES, validate_recipient
from .backup_capture_client import BackupProgress, RestoreState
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
TriggerKind = Literal["manual", "scheduled"]
ScheduleFrequency = Literal["daily", "weekly"]
_RUNNING = {"queued", "draining", "capturing", "packaging"}
_DOWNLOAD_SECONDS = 24 * 3600
_CONFIG_FILENAME = "config.json"
_ARCHIVE_PREFIX = "denkzeug-"
_ARCHIVE_SUFFIX = ".tar.gz.age"


class BackupJobBusy(RuntimeError):
    pass


class BackupConfig(BaseModel):
    """Persistent backup policy stored on the private control volume (never holds private keys)."""

    model_config = ConfigDict(extra="ignore")
    recipient: str = ""
    schedule_enabled: bool = False
    schedule_frequency: ScheduleFrequency = "daily"
    schedule_hour: int = Field(default=3, ge=0, le=23)
    schedule_minute: int = Field(default=0, ge=0, le=59)
    schedule_weekday: int = Field(default=0, ge=0, le=6)  # 0=Monday .. 6=Sunday
    schedule_timezone: str = "UTC"
    retention_count: int = Field(default=7, ge=1, le=90)
    last_scheduled_at: float | None = None


class BackupConfigUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipient: str | None = Field(default=None, pattern=r"^age1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{58}$")
    schedule_enabled: bool | None = None
    schedule_frequency: ScheduleFrequency | None = None
    schedule_hour: int | None = Field(default=None, ge=0, le=23)
    schedule_minute: int | None = Field(default=None, ge=0, le=59)
    schedule_weekday: int | None = Field(default=None, ge=0, le=6)
    schedule_timezone: str | None = Field(default=None, min_length=1, max_length=64)
    retention_count: int | None = Field(default=None, ge=1, le=90)


class SavedBackup(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: BackupID
    created_at: float
    bytes: int = Field(ge=0)
    sha256: str = ""
    recipient: str = ""
    release: str = ""
    trigger: TriggerKind = "manual"
    dataset_bytes: int | None = Field(default=None, ge=0)
    dataset_count: int | None = Field(default=None, ge=0)


class BackupJobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    destination: Destination = "download"
    recipient: str | None = Field(default=None, pattern=r"^age1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{58}$")
    trigger: TriggerKind = "manual"
    override_space_estimate: bool = False

    @model_validator(mode="after")
    def validate_override(self) -> BackupJobRequest:
        if self.override_space_estimate and (self.trigger != "manual" or self.destination != "download"):
            raise ValueError(
                "The space estimate can only be overridden for a manual backup to the archive volume"
            )
        return self


class BackupJob(BaseModel):
    id: BackupID
    destination: Destination
    status: JobStatus
    created_at: float
    expires_at: float | None = None
    bytes: int | None = None
    message: str = ""
    trigger: TriggerKind = "manual"
    override_space_estimate: bool = False
    release: str = ""
    sha256: str = ""
    stage_started_at: float | None = None


class BackupStorageSummary(BaseModel):
    used_bytes: int = 0
    free_bytes: int = 0
    backup_count: int = 0


class BackupOverview(BaseModel):
    available: bool = False
    phase: PhaseStatus = "open"
    mounted_destination: bool = False
    job: BackupJob | None = None
    config: BackupConfig = Field(default_factory=BackupConfig)
    backups: list[SavedBackup] = Field(default_factory=list)
    storage: BackupStorageSummary = Field(default_factory=BackupStorageSummary)
    next_scheduled_at: float | None = None
    restore: RestoreState | None = None
    progress: BackupProgress | None = None


class DatasetInventory(Protocol):
    def capacity(self) -> tuple[list[DatasetSize], int, int]: ...


class CaptureAdapter(DatasetInventory, Protocol):
    def fence_starts(self, deadline: float) -> None:
        """Fence independent start controllers before waiting for local work."""

    def quiesce(self, deadline: float) -> None:
        """Drain independent workers before local mutation admission closes."""

    def capture(self) -> None:
        """Seal a verified snapshot in the capture service's private storage."""

    def package(self, destination: Path, *, recipient: str) -> object:
        """Publish only a complete encrypted archive."""

    def discard(self) -> None:
        """Release the private staged snapshot."""

    def release(self) -> None:
        """Reconcile external participants. Raise on uncertainty, never start new work here."""

    def reopened(self) -> None:
        """Release local execution admission only after the durable phase is open."""


def _atomic_write_json(path: Path, payload: str) -> None:
    temp: Path | None = None
    try:
        with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}-", delete=False) as file:
            temp = Path(file.name)
            file.write(payload.encode("utf-8"))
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


def _save_job(path: Path, job: BackupJob) -> None:
    _atomic_write_json(path, job.model_dump_json())


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def compute_next_run(config: BackupConfig, *, now: float | None = None) -> float | None:
    """Compute the next scheduled UTC epoch timestamp for the saved schedule."""
    if not config.schedule_enabled or not config.recipient:
        return None
    try:
        tz = ZoneInfo(config.schedule_timezone)
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("UTC")
    current = datetime.fromtimestamp(now if now is not None else time.time(), tz=tz)
    candidate = current.replace(
        hour=config.schedule_hour,
        minute=config.schedule_minute,
        second=0,
        microsecond=0,
    )
    if config.schedule_frequency == "daily":
        if candidate <= current:
            candidate += timedelta(days=1)
        return candidate.astimezone(UTC).timestamp()

    # weekly: schedule_weekday 0=Monday .. 6=Sunday
    days_ahead = (config.schedule_weekday - current.weekday()) % 7
    candidate = candidate + timedelta(days=days_ahead)
    if candidate <= current:
        candidate += timedelta(days=7)
    return candidate.astimezone(UTC).timestamp()


def schedule_is_due(config: BackupConfig, *, now: float | None = None) -> bool:
    """Return True when the configured automatic backup slot has passed and hasn't run yet."""
    if not config.schedule_enabled or not config.recipient:
        return False
    ts = now if now is not None else time.time()
    try:
        tz = ZoneInfo(config.schedule_timezone)
    except ZoneInfoNotFoundError:
        tz = ZoneInfo("UTC")
    current = datetime.fromtimestamp(ts, tz=tz)
    slot = current.replace(
        hour=config.schedule_hour,
        minute=config.schedule_minute,
        second=0,
        microsecond=0,
    )
    if config.schedule_frequency == "daily":
        if slot > current:
            slot -= timedelta(days=1)
    else:
        days_since = (current.weekday() - config.schedule_weekday) % 7
        slot = slot - timedelta(days=days_since)
        if slot > current:
            slot -= timedelta(days=7)
    slot_ts = slot.astimezone(UTC).timestamp()
    # Only trigger within a 2-hour window after the scheduled slot so enabling a schedule
    # hours later doesn't unexpectedly kick off an immediate downtime window mid-day.
    if ts - slot_ts > 2 * 3600:
        return False
    last = config.last_scheduled_at or 0.0
    return last < slot_ts


class BackupJobs:
    def __init__(
        self,
        control: Path,
        scratch: Path,
        mount: Path | None,
        *,
        drain_seconds: int = 900,
        mount_identity: str = "",
        persistent_store: bool = False,
    ) -> None:
        self.control = control.resolve()
        self.scratch = scratch.resolve()
        self.mount = mount.resolve() if mount is not None else None
        self.mount_identity = mount_identity
        self.drain_seconds = drain_seconds
        self.persistent_store = persistent_store
        self.admission = BackupAdmission(self.control)
        self._job_path = self.control / "job.json"
        self._config_path = self.control / _CONFIG_FILENAME
        self._lock_path = self.control / "jobs.lock"

    @contextmanager
    def _lock(self) -> Generator[None]:
        fd = os.open(self._lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BackupJobBusy("Another backup operation is already running") from None
            yield
        finally:
            os.close(fd)

    # ------------------------------------------------------------------ config

    def get_config(self) -> BackupConfig:
        try:
            raw = self._config_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return BackupConfig()
        try:
            return BackupConfig.model_validate_json(raw)
        except ValueError:
            return BackupConfig()

    def update_config(self, patch: BackupConfigUpdate) -> BackupConfig:
        with self._lock():
            current = self.get_config()
            updates = patch.model_dump(exclude_none=True)
            if "schedule_timezone" in updates:
                tz_name = updates["schedule_timezone"]
                try:
                    ZoneInfo(tz_name)
                except ZoneInfoNotFoundError as exc:
                    raise ValueError(f"Unknown IANA timezone: {tz_name}") from exc
            if "recipient" in updates:
                validate_recipient(updates["recipient"])
            merged = current.model_copy(update=updates)
            if merged.schedule_enabled and not merged.recipient:
                raise ValueError("Configure a recovery key before enabling automatic backups.")
            _atomic_write_json(self._config_path, merged.model_dump_json())
            return merged

    def mark_scheduled_run(self, timestamp: float) -> None:
        try:
            with self._lock():
                current = self.get_config()
                updated = current.model_copy(update={"last_scheduled_at": timestamp})
                _atomic_write_json(self._config_path, updated.model_dump_json())
        except BackupJobBusy:
            pass

    # ----------------------------------------------------------- archive store

    def _path(self, job_id: str) -> Path:
        return self.scratch / f"{_ARCHIVE_PREFIX}{job_id}{_ARCHIVE_SUFFIX}"

    def _meta_path(self, job_id: str) -> Path:
        return self.scratch / f"{_ARCHIVE_PREFIX}{job_id}.json"

    def list_backups(self) -> list[SavedBackup]:
        items: list[SavedBackup] = []
        try:
            entries = list(self.scratch.iterdir())
        except OSError:
            return []
        for entry in entries:
            name = entry.name
            if not (name.startswith(_ARCHIVE_PREFIX) and name.endswith(_ARCHIVE_SUFFIX)):
                continue
            backup_id = name[len(_ARCHIVE_PREFIX) : -len(_ARCHIVE_SUFFIX)]
            if len(backup_id) != 32 or any(c not in "0123456789abcdef" for c in backup_id):
                continue
            try:
                info = entry.lstat()
            except OSError:
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            meta_file = self._meta_path(backup_id)
            meta: SavedBackup | None = None
            if meta_file.is_file():
                try:
                    meta = SavedBackup.model_validate_json(meta_file.read_text(encoding="utf-8"))
                except (ValueError, OSError):
                    meta = None
            if meta is None:
                meta = SavedBackup(
                    id=backup_id,
                    created_at=info.st_mtime,
                    bytes=info.st_size,
                )
            else:
                meta = meta.model_copy(update={"bytes": info.st_size})
            items.append(meta)
        items.sort(key=lambda b: b.created_at, reverse=True)
        return items

    def _storage_summary(self, backups: list[SavedBackup]) -> BackupStorageSummary:
        used = sum(b.bytes for b in backups)
        try:
            st = os.statvfs(self.scratch)
            free = st.f_bavail * st.f_frsize
        except OSError:
            free = 0
        return BackupStorageSummary(used_bytes=used, free_bytes=free, backup_count=len(backups))

    def _prune_retention(self, keep_count: int) -> None:
        if not self.persistent_store or keep_count < 1:
            return
        backups = self.list_backups()
        for stale in backups[keep_count:]:
            self._path(stale.id).unlink(missing_ok=True)
            self._meta_path(stale.id).unlink(missing_ok=True)

    def delete_backup(self, backup_id: str) -> bool:
        with self._lock():
            job = self._job()
            if job is not None and job.id == backup_id and job.status in _RUNNING:
                raise BackupJobBusy("Cannot delete a backup while it is still running.")
            archive = self._path(backup_id)
            meta = self._meta_path(backup_id)
            existed = archive.exists() or meta.exists()
            archive.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
            if job is not None and job.id == backup_id and job.status == "ready":
                job.expires_at = None
                self._update(job, "expired", message="The encrypted backup was deleted.")
            return existed

    # ------------------------------------------------------------ job lifecycle

    def _job(self) -> BackupJob | None:
        try:
            return BackupJob.model_validate_json(self._job_path.read_text())
        except FileNotFoundError:
            return None

    def _update(self, job: BackupJob, status: JobStatus, *, message: str = "") -> None:
        job.status = status
        job.message = message
        job.stage_started_at = time.time()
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

    def overview(
        self,
        *,
        restore: RestoreState | None = None,
        progress: BackupProgress | None = None,
        service_ok: bool = True,
    ) -> BackupOverview:
        phase = self.phase()
        mounted = False
        if self.mount is not None:
            try:
                with mounted_directory(self.mount, self.mount_identity):
                    mounted = True
            except BackupStorageError:
                pass
        job = self._job()
        if (
            not self.persistent_store
            and job is not None
            and job.expires_at is not None
            and job.expires_at <= time.time()
        ):
            job.status = "expired"
        config = self.get_config()
        backups = self.list_backups()
        return BackupOverview(
            available=service_ok and phase != "recovery-required",
            phase=phase,
            mounted_destination=mounted,
            job=job,
            config=config,
            backups=backups,
            storage=self._storage_summary(backups),
            next_scheduled_at=compute_next_run(config),
            restore=restore,
            progress=progress,
        )

    def estimate(self, adapter: DatasetInventory, destination: Destination) -> BackupEstimate:
        with self._target(destination) as target:
            return estimate_storage(*adapter.capacity(), target, direct_publish=self.persistent_store)

    def resolve_recipient(self, requested: str | None) -> str:
        recipient = (requested or "").strip() or self.get_config().recipient.strip()
        if not recipient:
            raise ValueError("Set up a recovery key before creating a backup.")
        validate_recipient(recipient)
        return recipient

    def reserve(self, request: BackupJobRequest) -> BackupJob:
        with self._lock():
            if (self.control / ".broker-deployment").exists():
                raise BackupJobBusy("A deployment is in progress or needs reconciliation")
            if (self.control / ".broker-live-capture.json").exists():
                raise BackupJobBusy("An interrupted backup or restore requires recovery")
            if self.admission.phase() is not BackupPhase.OPEN:
                raise BackupJobBusy("A backup hold is still active")
            previous = self._job()
            if previous is not None and previous.status in _RUNNING:
                raise BackupJobBusy("A backup is already running")
            if (
                not self.persistent_store
                and previous is not None
                and previous.expires_at is not None
                and previous.expires_at > time.time()
            ):
                raise BackupJobBusy(
                    "An encrypted download is still available. Delete it before making another backup."
                )
            with self._target(request.destination):
                pass
            now = time.time()
            job = BackupJob(
                id=uuid4().hex,
                destination=request.destination,
                status="queued",
                created_at=now,
                trigger=request.trigger,
                override_space_estimate=request.override_space_estimate,
                stage_started_at=now,
            )
            _save_job(self._job_path, job)
            if not self.persistent_store and previous is not None and previous.destination == "download":
                self._path(previous.id).unlink(missing_ok=True)
            return job

    @staticmethod
    def _check_capacity(capacity: BackupEstimate, *, override: bool, after_drain: bool = False) -> None:
        if override:
            if (
                min(capacity.scratch.available_bytes, capacity.target.available_bytes)
                <= MIN_OVERRIDE_FREE_BYTES
            ):
                raise BackupStorageError(
                    "A manual backup needs more than 1 GiB free on each backup filesystem."
                )
        elif not capacity.fits:
            message = (
                "Free space changed during the drain"
                if after_drain
                else "There is not enough space for this backup"
            )
            raise BackupStorageError(message)

    def run(
        self, job: BackupJob, recipient: str, adapter_factory: Callable[[str, bool], CaptureAdapter]
    ) -> None:
        with self._lock():
            adapter: CaptureAdapter | None = None
            try:
                persisted = self._job()
                if persisted is None or persisted.id != job.id or persisted.status != "queued":
                    return
                if (self.control / ".broker-deployment").exists():
                    raise BackupStorageError("A deployment is in progress or needs reconciliation.")
                override = (
                    persisted.override_space_estimate
                    and persisted.trigger == "manual"
                    and persisted.destination == "download"
                )
                validate_recipient(recipient)
                adapter = adapter_factory(job.id, override)
                with self._target(job.destination) as target:
                    capacity = estimate_storage(
                        *adapter.capacity(), target, direct_publish=self.persistent_store
                    )
                    self._check_capacity(capacity, override=override)
                    self._update(job, "draining")
                    try:
                        with self.admission.snapshot(
                            drain_timeout_seconds=self.drain_seconds,
                            before_drain=adapter.fence_starts,
                            before_read_only=adapter.quiesce,
                            before_reopen=adapter.release,
                        ):
                            self._update(job, "capturing")
                            self._check_capacity(
                                estimate_storage(
                                    *adapter.capacity(), target, direct_publish=self.persistent_store
                                ),
                                override=override,
                                after_drain=True,
                            )
                            adapter.capture()
                    finally:
                        if self.admission.phase() is BackupPhase.OPEN:
                            adapter.reopened()
                    self._update(job, "packaging")
                    require_target_space(
                        target, MIN_OVERRIDE_FREE_BYTES if override else capacity.target.required_bytes
                    )
                    archive = target / self._path(job.id).name
                    package_meta = adapter.package(archive, recipient=recipient)
                    job.bytes = archive.stat().st_size
                    sha256 = getattr(package_meta, "sha256", "") or _sha256_file(archive)
                    release = getattr(package_meta, "release", "") or ""
                    dataset_bytes = getattr(package_meta, "dataset_bytes", None)
                    dataset_count = getattr(package_meta, "dataset_count", None)
                    job.sha256 = sha256
                    job.release = release
                    if job.destination == "download":
                        if not self.persistent_store:
                            job.expires_at = time.time() + _DOWNLOAD_SECONDS
                        else:
                            saved = SavedBackup(
                                id=job.id,
                                created_at=job.created_at,
                                bytes=job.bytes,
                                sha256=sha256,
                                recipient=recipient,
                                release=release,
                                trigger=job.trigger,
                                dataset_bytes=dataset_bytes,
                                dataset_count=dataset_count,
                            )
                            _atomic_write_json(self._meta_path(job.id), saved.model_dump_json())
                            self._prune_retention(self.get_config().retention_count)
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
                self._update(job, "failed", message="Backup failed. No archive was published.")
            finally:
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
                if (
                    not self.persistent_store
                    and job.destination == "download"
                    and (
                        job.status == "failed"
                        or (job.expires_at is not None and job.expires_at <= time.time())
                    )
                ):
                    self._path(job.id).unlink(missing_ok=True)
                    if job.status == "ready":
                        job.expires_at = None
                        self._update(job, "expired")
        except BackupJobBusy:
            pass

    def delete_download(self, job_id: str) -> None:
        if self.persistent_store:
            self.delete_backup(job_id)
            return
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
        if self.persistent_store:
            try:
                fd = os.open(
                    self._path(job_id),
                    os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
                )
            except FileNotFoundError:
                return None
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                os.close(fd)
                return None
            return os.fdopen(fd, "rb"), info.st_size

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
