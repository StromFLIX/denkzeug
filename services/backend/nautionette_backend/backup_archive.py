"""Package a sealed snapshot, never live application data.

The caller owns snapshot consistency, expiry and access control. The archive
uses standard age and GNU tar; offline verification does not need Denkzeug.
"""

import hashlib
import os
import re
import subprocess  # noqa: S404 -- fixed tools; no shell or user-controlled flags
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkstemp
from typing import BinaryIO

_AGE = "/usr/bin/age"
_TAR = "/usr/bin/tar"
_PIGZ = "/usr/bin/pigz"
MIN_OVERRIDE_FREE_BYTES = 1024**3


class BackupSpaceLow(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Backup stopped to keep at least 1 GiB free. Free up disk space and try again.")


def check_backup_space(path: Path, *, pending_bytes: int = 0) -> None:
    space = os.statvfs(path)
    if space.f_bavail * space.f_frsize < MIN_OVERRIDE_FREE_BYTES + pending_bytes:
        raise BackupSpaceLow


# Native X25519 is a 32-byte Bech32 payload with a six-character checksum.
# Excluding a second separator also rules out Bech32 plugin recipients.
_NATIVE_RECIPIENT = re.compile(r"age1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{58}")
_TOOL_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}


class BackupArchiveError(RuntimeError):
    pass


@contextmanager
def _new_private_file(destination: Path) -> Generator[BinaryIO]:
    """Publish only after success, without replacing a prior artifact."""
    descriptor, path = mkstemp(dir=destination.parent, prefix=".backup-partial-")
    temporary = Path(path)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            destination.hardlink_to(temporary)
            try:
                temporary.unlink()
                os.fsync(fd)
            except BaseException:
                destination.unlink(missing_ok=True)
                raise
        finally:
            os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


def validate_recipient(recipient: str) -> None:
    """Reject malformed native keys before closing admission."""
    if _NATIVE_RECIPIENT.fullmatch(recipient) is None:
        raise ValueError("A native age recipient is required")
    result = subprocess.run(  # noqa: S603 -- fixed args; validated native recipient
        [_AGE, "--encrypt", "--recipient", recipient],
        input=b"",
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=_TOOL_ENV,
        check=False,
    )
    if result.returncode != 0:
        raise ValueError("The age recipient is invalid")


def _tar_compress_flag() -> list[str]:
    """Use parallel pigz when available (still standard .tar.gz), falling back to gzip."""
    if os.path.isfile(_PIGZ) and os.access(_PIGZ, os.X_OK):
        return [f"--use-compress-program={_PIGZ}"]
    return ["--gzip"]


def package_snapshot(
    snapshot: Path,
    destination: Path,
    *,
    recipient: str,
    on_progress: Callable[[int], None] | None = None,
    guard_space: bool = False,
) -> str:
    """Publish a private .tar.gz.age file, streaming with no plaintext tar on disk.

    Returns the SHA-256 hex digest computed on the fly while writing ciphertext.
    The snapshot and destination parent must be private, trusted directories.
    Only native age X25519 recipients are accepted, not plugins or SSH keys.
    """
    snapshot = snapshot.resolve(strict=True)
    if not snapshot.is_dir():
        raise NotADirectoryError(snapshot)
    if destination.resolve().is_relative_to(snapshot):
        raise ValueError("Archive destination must not be inside the snapshot")
    if _NATIVE_RECIPIENT.fullmatch(recipient) is None:
        raise ValueError("A native age recipient is required")

    if guard_space:
        check_backup_space(destination.parent)
    digest = hashlib.sha256()
    written = 0
    last_report = time.monotonic()
    with (
        _new_private_file(destination) as output,
        subprocess.Popen(  # noqa: S603 -- fixed args; path passed as option value
            [
                _TAR,
                "--create",
                *_tar_compress_flag(),
                "--xattrs",
                "--xattrs-include=*",
                "--acls",
                "--numeric-owner",
                "--sparse",
                "--file=-",
                f"--directory={snapshot}",
                ".",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_TOOL_ENV,
        ) as tar,
    ):
        assert tar.stdout is not None
        try:
            with (
                tar.stdout,
                subprocess.Popen(  # noqa: S603 -- fixed args; validated native recipient
                    [_AGE, "--encrypt", "--recipient", recipient],
                    stdin=tar.stdout,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=_TOOL_ENV,
                ) as age,
            ):
                assert age.stdout is not None
                with age.stdout:
                    while chunk := age.stdout.read(1024 * 1024):
                        if guard_space:
                            check_backup_space(destination.parent, pending_bytes=len(chunk))
                        digest.update(chunk)
                        output.write(chunk)
                        written += len(chunk)
                        if on_progress is not None:
                            now = time.monotonic()
                            if now - last_report >= 1.0:
                                on_progress(written)
                                last_report = now
                if on_progress is not None:
                    on_progress(written)
                age_rc = age.wait()
        except BaseException:
            tar.kill()
            raise
        if tar.wait() != 0 or age_rc != 0:
            raise BackupArchiveError("Snapshot packaging or age encryption failed")
        if guard_space:
            output.flush()
            check_backup_space(destination.parent)
    return digest.hexdigest()


def decrypt_archive(archive: Path, destination: Path, *, identity_file: Path) -> None:
    """Verify age integrity before publishing a private plaintext tarball.

    This is an offline staging step, not a restore into live volumes. Use a
    trusted identity file and a private destination directory. Never extract
    directly into application storage; validate the snapshot first.
    """
    with archive.open("rb") as source, _new_private_file(destination) as output:
        decrypted = subprocess.run(  # noqa: S603 -- fixed args; identity passed as option value
            [_AGE, "--decrypt", "--identity", str(identity_file.resolve(strict=True))],
            stdin=source,
            stdout=output,
            stderr=subprocess.DEVNULL,
            env=_TOOL_ENV,
            check=False,
        )
        if decrypted.returncode:
            raise BackupArchiveError("Archive is damaged or the recovery identity does not match")
