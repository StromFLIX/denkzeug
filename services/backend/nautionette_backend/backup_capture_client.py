"""Private Unix transport; the backend never receives plaintext or Docker access."""

import json
import socket
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Literal

from pydantic import BaseModel, ConfigDict, Field

from .backup_archive import _new_private_file
from .backup_storage import BackupStorageError, DatasetSize


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ok: bool
    datasets: list[DatasetSize] = Field(default_factory=list)
    available_bytes: int | None = Field(default=None, ge=0)
    staging_device: int | None = Field(default=None, ge=0)
    message: str = ""


class CaptureClient:
    def __init__(self, socket_path: Path, job_id: str | None) -> None:
        self.socket_path = socket_path
        self.job_id = job_id

    @contextmanager
    def _request(
        self,
        operation: Literal["inventory", "capture", "release", "package", "discard"],
        *,
        recipient: str | None = None,
    ) -> Generator[tuple[Reply, BinaryIO]]:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(180 if operation in {"inventory", "release", "discard"} else 10800)
                connection.connect(str(self.socket_path))
                payload = {"operation": operation, "job_id": self.job_id, "recipient": recipient}
                connection.sendall(json.dumps(payload).encode() + b"\n")
                with connection.makefile("rb") as stream:
                    header = stream.readline(512 * 1024 + 1)
                    if not header.endswith(b"\n") or len(header) > 512 * 1024:
                        raise ValueError("Invalid capture response")
                    reply = Reply.model_validate_json(header)
                    if not reply.ok:
                        raise BackupStorageError(reply.message or "The capture service rejected the request.")
                    yield reply, stream
        except (OSError, ValueError) as exc:
            raise BackupStorageError("Could not verify a response from the capture service.") from exc

    def inventory(self) -> Reply:
        with self._request("inventory") as (reply, _):
            return reply

    def capacity(self) -> tuple[list[DatasetSize], int, int]:
        reply = self.inventory()
        if reply.available_bytes is None or reply.staging_device is None:
            raise BackupStorageError("Could not verify private capture storage capacity.")
        return reply.datasets, reply.available_bytes, reply.staging_device

    def capture(self) -> None:
        with self._request("capture"):
            pass

    def release(self) -> None:
        with self._request("release"):
            pass

    def discard(self) -> None:
        with self._request("discard"):
            pass

    def package(self, destination: Path, *, recipient: str) -> None:
        with _new_private_file(destination) as output:
            self._stream(output, recipient=recipient)

    def _stream(self, output: BinaryIO, *, recipient: str) -> None:
        # The server uses an explicit length and only replies after encryption
        # succeeds; a dropped stream cannot publish a truncated archive.
        with self._request("package", recipient=recipient) as (_, stream):
            length = stream.read(8)
            if len(length) != 8 or (remaining := int.from_bytes(length)) == 0:
                raise BackupStorageError("Invalid encrypted archive size from the capture service.")
            while remaining:
                chunk = stream.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise BackupStorageError("The encrypted archive transfer was interrupted.")
                output.write(chunk)
                remaining -= len(chunk)
