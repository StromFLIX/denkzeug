"""Process-shared admission for the backup coordinator and local writers.

This primitive only covers participants sharing the same control directory and
honoring the leases. It does not by itself make a deployment safe to snapshot.
"""

import fcntl
import os
import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from enum import StrEnum
from pathlib import Path
from tempfile import NamedTemporaryFile


class BackupPhase(StrEnum):
    OPEN = "open"
    DRAINING = "draining"
    READ_ONLY = "read-only"


class BackupAdmissionClosed(RuntimeError):
    def __init__(self, phase: BackupPhase) -> None:
        self.phase = phase
        super().__init__(f"Backup admission is {phase.value}")


class BackupFenceBusy(RuntimeError):
    pass


class BackupRecoveryRequired(RuntimeError):
    pass


class BackupDrainTimeout(TimeoutError):
    pass


def _lock_until(fd: int, deadline: float) -> None:
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            time.sleep(min(0.05, remaining))
    raise BackupDrainTimeout("Timed out waiting for active work to finish")


class BackupAdmission:
    """Local Linux volume shared by all participating services, never job input.

    Lock files are permanent; the phase file is atomically replaced. Neither may
    be removed or restored while services are running. Provision the control
    directory once with initialize() before traffic, not at service startup.
    A missing control volume or phase is not considered open. Work leases must span the
    actual lifetime of the work, not just the request that admits it. Mutation
    leases must span the commit or filesystem write, not just its enqueue.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory.absolute()

    @property
    def directory(self) -> Path:
        return self._directory

    @contextmanager
    def _fd(self, name: str) -> Generator[int]:
        fd = os.open(self._directory / name, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            yield fd
        finally:
            os.close(fd)

    @contextmanager
    def _gate(self, mode: int) -> Generator[None]:
        with self._fd("admission.lock") as fd:
            fcntl.flock(fd, mode)
            yield

    def _read(self) -> BackupPhase:
        try:
            return BackupPhase((self._directory / "phase").read_text(encoding="ascii"))
        except FileNotFoundError as exc:
            raise BackupRecoveryRequired("Backup control phase is missing") from exc
        except ValueError as exc:
            raise BackupRecoveryRequired("Backup control phase is invalid") from exc

    def _write(self, phase: BackupPhase) -> None:
        # Caller holds the exclusive admission gate. fsync both the contents and
        # the rename so a container restart cannot silently forget read-only mode.
        temporary: Path | None = None
        try:
            with NamedTemporaryFile(dir=self._directory, prefix=".phase-", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(phase.value.encode("ascii"))
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(self._directory / "phase")
            fd = os.open(self._directory, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def initialize(self) -> None:
        """Explicitly provision a fresh control directory before enabling writers."""
        with self._coordinator(), self._gate(fcntl.LOCK_EX):
            if (self._directory / "phase").exists():
                raise BackupRecoveryRequired("Backup control was already initialized")
            self._write(BackupPhase.OPEN)

    def phase(self) -> BackupPhase:
        with self._gate(fcntl.LOCK_SH):
            return self._read()

    @contextmanager
    def _lease(self, name: str, *, allow_draining: bool) -> Generator[None]:
        with self._fd(name) as fd:
            with self._gate(fcntl.LOCK_SH):
                phase = self._read()
                if phase is not BackupPhase.OPEN and not (allow_draining and phase is BackupPhase.DRAINING):
                    raise BackupAdmissionClosed(phase)
                # Acquiring the lease under the gate closes the check/start race.
                # The coordinator never holds the exclusive lease in these phases.
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            yield

    def work(self) -> AbstractContextManager[None]:
        """Admit a new unit of work; already admitted work may finish while draining."""
        return self._lease("work.lock", allow_draining=False)

    def mutation(self) -> AbstractContextManager[None]:
        """Admit a short write or commit; readers need no lease."""
        return self._lease("mutation.lock", allow_draining=True)

    @contextmanager
    def _coordinator(self) -> Generator[None]:
        with self._fd("coordinator.lock") as fd:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BackupFenceBusy("Another backup coordinator owns the fence") from None
            yield

    @contextmanager
    def snapshot(
        self,
        *,
        drain_timeout_seconds: float,
        before_drain: Callable[[float], None] | None = None,
        before_read_only: Callable[[float], None] | None = None,
        before_reopen: Callable[[], None] | None = None,
    ) -> Generator[None]:
        """Drain local work and hold the read-only window until the caller returns.

        Run in a dedicated coordinator thread/process, not an asyncio event loop.
        The snapshot must finish/abort within this scope; don't detach a copier.
        Package the sealed snapshot after leaving this scope.
        """
        if not 0 < drain_timeout_seconds < float("inf"):
            raise ValueError("Drain timeout must be positive and finite")
        with self._coordinator(), self._fd("work.lock") as work, self._fd("mutation.lock") as mutation:
            with self._gate(fcntl.LOCK_EX):
                if self._read() is not BackupPhase.OPEN:
                    raise BackupRecoveryRequired("An interrupted backup still owns the durable fence")
                self._write(BackupPhase.DRAINING)
            deadline = time.monotonic() + drain_timeout_seconds
            work_locked = mutation_locked = False
            recovery_required = False
            try:
                if before_drain is not None:
                    before_drain(deadline)
                _lock_until(work, deadline)
                work_locked = True
                if before_read_only is not None:
                    before_read_only(deadline)
                with self._gate(fcntl.LOCK_EX):
                    self._write(BackupPhase.READ_ONLY)
                _lock_until(mutation, deadline)
                mutation_locked = True
                yield
            except BackupRecoveryRequired:
                # The caller could not verify that external writers/copiers are
                # reconciled. Leave the durable phase in place for recovery.
                recovery_required = True
                raise
            finally:
                if not recovery_required:
                    if before_reopen is not None:
                        before_reopen()
                    # Never advertise OPEN while an exclusive lease is still held.
                    with self._gate(fcntl.LOCK_EX):
                        if mutation_locked:
                            fcntl.flock(mutation, fcntl.LOCK_UN)
                        if work_locked:
                            fcntl.flock(work, fcntl.LOCK_UN)
                        self._write(BackupPhase.OPEN)

    def recover(self, *, reconcile: Callable[[], None]) -> None:
        """Reconcile interrupted side effects under exclusive coordinator ownership.

        The callback must verify that no snapshotter still owns the data and that
        external participants are ready to resume. An exception leaves the hold
        intact. The admission gate remains readable during external recovery.
        """
        with self._coordinator():
            if self.phase() is BackupPhase.OPEN:
                return
            reconcile()
            with self._gate(fcntl.LOCK_EX):
                self._write(BackupPhase.OPEN)
