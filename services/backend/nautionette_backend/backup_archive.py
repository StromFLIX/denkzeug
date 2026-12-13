"""Package a sealed snapshot, never live application data.

The caller owns snapshot consistency, expiry and access control. The archive
uses standard age and GNU tar; offline verification does not need Denkzeug.
"""

import os
import re
import subprocess  # noqa: S404 -- fixed tools; no shell or user-controlled flags
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkstemp
from typing import BinaryIO

_AGE = "/usr/bin/age"
_TAR = "/usr/bin/tar"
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


def package_snapshot(snapshot: Path, destination: Path, *, recipient: str) -> None:
    """Publish a private .tar.gz.age file, streaming with no plaintext tar on disk.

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

    with (
        _new_private_file(destination) as output,
        subprocess.Popen(  # noqa: S603 -- fixed args; path passed as option value
            [
                _TAR,
                "--create",
                "--gzip",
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
            with tar.stdout:
                encrypted = subprocess.run(  # noqa: S603 -- fixed args; validated native recipient
                    [_AGE, "--encrypt", "--recipient", recipient],
                    stdin=tar.stdout,
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    env=_TOOL_ENV,
                    check=False,
                )
        except BaseException:
            tar.kill()
            raise
        if tar.wait() != 0 or encrypted.returncode != 0:
            raise BackupArchiveError("Snapshot packaging or age encryption failed")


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
