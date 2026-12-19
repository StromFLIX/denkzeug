"""Private backup storage, mount validation and disk budgeting."""

import os
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

Destination = Literal["download", "mount"]
_RESERVE = 64 * 1024 * 1024


class BackupStorageError(RuntimeError):
    pass


class DatasetSize(BaseModel):
    name: str
    bytes: int = Field(ge=0)
    entries: int = Field(ge=0)


class Headroom(BaseModel):
    required_bytes: int
    available_bytes: int


class BackupEstimate(BaseModel):
    datasets: list[DatasetSize]
    estimated_bytes: int
    scratch: Headroom
    target: Headroom
    shared_filesystem: bool
    fits: bool
    manual_override_min_free_bytes: int | None = None


def _available(path: Path) -> int:
    space = os.statvfs(path)
    return space.f_bavail * space.f_frsize


def _mount_id(fd: int) -> str:
    for row in Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines():
        if row.startswith("mnt_id:"):
            return row.split()[1]
    raise BackupStorageError("Could not verify the configured backup mount")


def _mount_matches(fd: int, path: Path) -> bool:
    identifier = _mount_id(fd)
    for row in Path("/proc/self/mountinfo").read_text().splitlines():
        fields = row.split()
        if fields[0] == identifier:
            # mountinfo escapes whitespace and backslashes. Deployment uses a
            # fixed container path with none of those characters.
            return fields[4] == str(path)
    return False


@contextmanager
def mounted_directory(path: Path, identity: str) -> Generator[Path]:
    """Pin the exact private mount, never reopen it by the configured path.

    Linux keeps this descriptor on the original mount even if it is detached
    or replaced between validation and publication. Backup packaging opens only
    the yielded descriptor-relative directory, never the mountpoint underneath.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError as exc:
        raise BackupStorageError("The configured backup directory is not accessible") from exc
    try:
        info = os.fstat(fd)
        if not _mount_matches(fd, path):
            raise BackupStorageError("The configured backup destination is not mounted")
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise BackupStorageError("The mounted backup directory must be private and owned by the app")
        # Docker can bind the underlying host directory if an external disk
        # was not mounted before container startup. An independently provisioned
        # marker on the destination filesystem prevents that silent fallback.
        try:
            marker_fd = os.open(
                ".denkzeug-backup-target", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
            )
            with os.fdopen(marker_fd, "rb") as marker:
                details = os.fstat(marker.fileno())
                if (
                    not stat.S_ISREG(details.st_mode)
                    or details.st_uid != os.geteuid()
                    or stat.S_IMODE(details.st_mode) & 0o077
                    or marker.read(128) != identity.encode("ascii") + b"\n"
                ):
                    raise BackupStorageError("The mounted backup directory has the wrong identity marker")
        except OSError as exc:
            raise BackupStorageError("The mounted backup directory identity could not be verified") from exc
        yield Path(f"/proc/self/fd/{fd}")
    finally:
        os.close(fd)


def require_target_space(target: Path, required: int) -> None:
    if _available(target) < required:
        raise BackupStorageError("There is not enough space to publish the encrypted backup")


def estimate_storage(
    datasets: list[DatasetSize],
    scratch_free: int,
    scratch_device: int,
    target: Path,
    *,
    direct_publish: bool = False,
) -> BackupEstimate:
    # Allow for filesystem blocks, metadata, tar/PAX framing, plus gzip and age
    # expansion. Estimates are advisory; all copy/packaging errors are fatal.
    # When `direct_publish=True` (Compose backup service), `tar | pigz | age`
    # writes directly into `backup-archives` so there is no second encrypted copy
    # inside `backup-staging` (cuts peak disk from ~3x to ~2x worst-case, ~1.5x compressed).
    size = sum(row.bytes for row in datasets)
    entries = sum(row.entries for row in datasets)
    scratch_required = size + entries * 8192 + _RESERVE
    target_required = size + size // 20 + entries * 8192 + _RESERVE
    if not direct_publish:
        scratch_required += target_required
    same = scratch_device == target.stat().st_dev
    target_free = _available(target)
    fits = (
        min(scratch_free, target_free) >= scratch_required + target_required
        if same
        else scratch_free >= scratch_required and target_free >= target_required
    )
    return BackupEstimate(
        datasets=datasets,
        estimated_bytes=size,
        scratch=Headroom(required_bytes=scratch_required, available_bytes=scratch_free),
        target=Headroom(required_bytes=target_required, available_bytes=target_free),
        shared_filesystem=same,
        fits=fits,
    )
