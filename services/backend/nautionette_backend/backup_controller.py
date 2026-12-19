"""Process wiring for the instance backup coordinator, scheduler, and post-restore hook."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import stat
import time
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any, Protocol

from . import backup_runtime, backup_temporal
from .background import run_blocking, spawn
from .backup_admission import BackupDrainTimeout, BackupRecoveryRequired
from .backup_capture_client import CaptureClient
from .backup_jobs import (
    BackupJobBusy,
    BackupJobRequest,
    BackupJobs,
    CaptureAdapter,
    PhaseStatus,
    schedule_is_due,
)
from .backup_storage import BackupStorageError, DatasetSize

log = logging.getLogger(__name__)


def _capture_endpoint() -> tuple[str | None, str | None]:
    """Return `(broker_url, socket_path)` for backup orchestration."""
    capture_url = os.environ.get("BACKUP_CAPTURE_URL", "").strip()
    if capture_url:
        return capture_url, None
    socket_path = os.environ.get("BACKUP_CAPTURE_SOCKET", "").strip()
    if socket_path:
        return None, socket_path
    return None, None


def _configured_jobs() -> BackupJobs | None:
    control = os.environ.get("BACKUP_CONTROL_DIR", "")
    scratch = os.environ.get("BACKUP_SCRATCH_DIR", "")
    broker_url, socket_path = _capture_endpoint()
    has_transport = bool(broker_url or socket_path)
    if not control and not scratch and not has_transport:
        return None
    if not control or not scratch or not has_transport:
        raise ValueError("Backup control, scratch and capture transport must be configured together")
    mount = os.environ.get("BACKUP_DESTINATION_DIR", "")
    identity = os.environ.get("BACKUP_DESTINATION_ID", "")
    if bool(mount) != bool(identity) or (
        identity and re.fullmatch(r"[a-zA-Z0-9_-]{16,100}", identity) is None
    ):
        raise ValueError("A mounted backup destination requires a distinct, provisioned destination ID")
    seconds = int(os.environ.get("BACKUP_DRAIN_SECONDS", "900"))
    if not 1 <= seconds <= 3600:
        raise ValueError("BACKUP_DRAIN_SECONDS must be between 1 and 3600")
    persistent = os.environ.get("BACKUP_PERSISTENT_STORE", "true").lower() in {"1", "true", "yes"}
    for directory in (Path(control), Path(scratch)):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Backup control and scratch must be private app-owned directories")
    control_path = Path(control)
    if not (control_path / "phase").exists():
        # Wait briefly if docker-broker is still provisioning control on first boot.
        for _ in range(10):
            if (control_path / "phase").exists():
                break
            time.sleep(0.25)
    return BackupJobs(
        Path(control),
        Path(scratch),
        Path(mount) if mount else None,
        drain_seconds=seconds,
        mount_identity=identity,
        persistent_store=persistent,
    )


jobs = _configured_jobs()


class SnapshotService(Protocol):
    def capacity(self) -> tuple[list[DatasetSize], int, int]: ...

    def capture(self) -> None:
        """Acquire and verify service/volume fences, then seal the recovery point."""

    def package(self, destination: Path, *, recipient: str) -> object: ...

    def discard(self) -> None: ...

    def release(self) -> None:
        """Idempotently reconcile external capture fences before Temporal release."""


class ExecutionAdapter:
    """Bridge the coordinator thread to execution state owned by the ASGI loop.

    The injected snapshot service is independently responsible for admitting no
    remaining writers. Temporal visibility and a quiet agent list alone are not
    an authoritative statement that the complete instance is safe to copy.
    """

    def __init__(self, job_id: str, loop: asyncio.AbstractEventLoop, service: SnapshotService) -> None:
        self.job_id = job_id
        self.loop = loop
        self.service = service
        self._started = False
        self._schedule_pause_attempted = False
        self._capture_attempted = False

    def capacity(self) -> tuple[list[DatasetSize], int, int]:
        return self.service.capacity()

    def _await(self, operation: Coroutine[Any, Any, None]) -> None:
        try:
            future = asyncio.run_coroutine_threadsafe(operation, self.loop)
        except RuntimeError:
            operation.close()
            raise
        # Deadlines are applied on the event loop and awaited to completion. A
        # thread-side timeout would race cancellation and the subsequent release.
        future.result()

    async def _fence(self, deadline: float) -> None:
        async with asyncio.timeout(max(0, deadline - time.monotonic())):
            backup_runtime.begin(self.job_id)
            self._started = True
            await backup_runtime.wait_roots()
            # A cancelled or lost Temporal reply does not prove no pause happened.
            self._schedule_pause_attempted = True
            await backup_temporal.pause(self.job_id)

    async def _drain(self, deadline: float) -> None:
        async with asyncio.timeout(max(0, deadline - time.monotonic())):
            await backup_temporal.drain(self.job_id)
            backup_runtime.seal(self.job_id)
            await backup_runtime.wait_for_agents()

    def fence_starts(self, deadline: float) -> None:
        try:
            self._await(self._fence(deadline))
        except TimeoutError as exc:
            raise BackupDrainTimeout from exc

    def quiesce(self, deadline: float) -> None:
        try:
            self._await(self._drain(deadline))
        except TimeoutError as exc:
            raise BackupDrainTimeout from exc

    def capture(self) -> None:
        self._capture_attempted = True
        self.service.capture()

    def package(self, destination: Path, *, recipient: str) -> object:
        return self.service.package(destination, recipient=recipient)

    def discard(self) -> None:
        if self._capture_attempted:
            self.service.discard()

    async def _release_schedules(self) -> None:
        async with asyncio.timeout(120):
            await backup_temporal.release(self.job_id)

    def release(self) -> None:
        try:
            if self._capture_attempted:
                self.service.release()
            if self._schedule_pause_attempted:
                self._await(self._release_schedules())
        except Exception as exc:  # noqa: BLE001 -- any unverified release retains the maintenance hold
            raise BackupRecoveryRequired("Could not verify release of the backup hold") from exc

    async def _reopen(self) -> None:
        from .conversations import resume_chat_queues

        backup_runtime.release(self.job_id)
        resume_chat_queues()

    def reopened(self) -> None:
        if self._started:
            self._await(self._reopen())


def capture_client(job_id: str | None = None, *, guard_space: bool = False) -> CaptureClient:
    broker_url, socket_path = _capture_endpoint()
    direct = bool(jobs is not None and jobs.persistent_store)
    if broker_url:
        return CaptureClient(
            job_id=job_id, broker_url=broker_url, direct_publish=True, guard_space=guard_space
        )
    if guard_space:
        raise BackupStorageError("This backup service does not support guarded manual backups.")
    if socket_path:
        return CaptureClient(Path(socket_path), job_id, direct_publish=direct)
    raise BackupStorageError("The capture service is unavailable.")


def has_capture_transport() -> bool:
    broker_url, socket_path = _capture_endpoint()
    return bool(broker_url or socket_path)


def adapter_factory() -> Callable[[str, bool], CaptureAdapter]:
    loop = asyncio.get_running_loop()

    def create(job_id: str, guard_space: bool) -> CaptureAdapter:
        client = capture_client(job_id, guard_space=True) if guard_space else capture_client(job_id)
        return ExecutionAdapter(job_id, loop, client)

    return create


def phase() -> PhaseStatus:
    return jobs.phase() if jobs is not None else "open"


async def _handle_post_restore_schedule_pause(controller: BackupJobs) -> None:
    """Pause managed Temporal schedules once after an in-UI restore requested schedule hold."""
    marker = controller.control / "post-restore-pause-schedules"
    if not marker.is_file():
        return
    try:
        restore_id = marker.read_text(encoding="ascii").strip() or "restore"
        await backup_temporal.pause(f"restore-{restore_id}")
        marker.unlink(missing_ok=True)
        log.info("Paused managed workflow schedules after restore %s", restore_id)
    except Exception:  # noqa: BLE001 -- Temporal may still be starting; retry on next tick
        log.warning("Post-restore schedule pause deferred; will retry shortly")


async def _maybe_run_scheduled(controller: BackupJobs) -> None:
    config = controller.get_config()
    if not schedule_is_due(config):
        return
    try:
        recipient = controller.resolve_recipient(None)
        req = BackupJobRequest(destination="download", recipient=recipient, trigger="scheduled")
        job = controller.reserve(req)
        controller.mark_scheduled_run(time.time())
        spawn(
            run_blocking(controller.run, job, recipient, adapter_factory()),
            name=f"backup-scheduled-{job.id}",
        )
        log.info("Started scheduled instance backup %s", job.id)
    except (BackupJobBusy, BackupStorageError, ValueError, OSError):
        pass


async def maintain() -> None:
    controller = jobs
    if controller is None:
        return
    while True:
        try:
            await _handle_post_restore_schedule_pause(controller)
            await run_blocking(controller.reconcile_job)
            await _maybe_run_scheduled(controller)
        except (OSError, ValueError, BackupRecoveryRequired):
            log.exception("Could not reconcile the instance backup")
        await asyncio.sleep(60)
