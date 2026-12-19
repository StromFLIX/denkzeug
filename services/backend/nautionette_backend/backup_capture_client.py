"""Private backup orchestration transport (Rust docker-broker HTTP or legacy Unix socket).

The backend never receives plaintext snapshots or direct Docker access — it calls
only fixed backup/restore verbs on `docker-broker` (authenticated with `X-Internal-Token`
over the internal `control` network) or, in legacy/unit-test mode, over a Unix socket.
"""

from __future__ import annotations

import json
import socket
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, BinaryIO, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from .backup_archive import _new_private_file
from .backup_storage import BackupStorageError, DatasetSize
from .config import settings

Operation = Literal[
    "ping",
    "inventory",
    "capture",
    "release",
    "package",
    "discard",
    "verify_restore",
    "start_restore",
    "restore_status",
]


class RestorePreview(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    created_at: str
    release: str
    environment: str
    bytes: int = Field(ge=0)
    datasets: list[str] = Field(default_factory=list)
    postgres_major: str = ""
    same_environment: bool = True
    same_release: bool = True
    verify_token: str = ""
    safety_snapshot_fits: bool = True
    staging_free_bytes: int | None = None
    safety_needed_bytes: int | None = None


class RestoreState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str | None = None
    backup_id: str | None = None
    release: str | None = None
    status: str = "idle"
    stage: str = ""
    message: str = ""
    error: str = ""
    started_at: float | None = None
    finished_at: float | None = None
    updated_at: float | None = None
    pause_schedules: bool | None = None
    preview: RestorePreview | None = None


class BackupProgress(BaseModel):
    model_config = ConfigDict(extra="ignore")
    operation: str = ""
    job_id: str | None = None
    stage: str = ""
    detail: str = ""
    current: int | None = None
    total: int | None = None
    dataset: str | None = None
    bytes_done: int | None = None
    bytes_total: int | None = None
    updated_at: float | None = None


class Reply(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ok: bool
    published_direct: bool = False
    guard_space_supported: bool = False
    datasets: list[DatasetSize] = Field(default_factory=list)
    available_bytes: int | None = Field(default=None, ge=0)
    staging_device: int | None = Field(default=None, ge=0)
    message: str = ""
    size: int | None = Field(default=None, ge=0)
    sha256: str = ""
    release: str = ""
    created_at: str = ""
    dataset_bytes: int | None = Field(default=None, ge=0)
    dataset_count: int | None = Field(default=None, ge=0)
    environment: str = ""
    project: str = ""
    restore_preview: RestorePreview | None = None
    restore: RestoreState | None = None
    progress: BackupProgress | None = None


_HTTP_ROUTES: dict[Operation, tuple[str, str]] = {
    "ping": ("GET", "/backup/status"),
    "restore_status": ("GET", "/backup/status"),
    "inventory": ("GET", "/backup/inventory"),
    "capture": ("POST", "/backup/capture"),
    "release": ("POST", "/backup/release"),
    "package": ("POST", "/backup/package"),
    "discard": ("POST", "/backup/discard"),
    "verify_restore": ("POST", "/backup/restore/verify"),
    "start_restore": ("POST", "/backup/restore/start"),
}


def _timeout_for(operation: Operation) -> float:
    if operation in {"ping", "inventory", "discard", "restore_status"}:
        return 180.0
    if operation == "release":
        return 600.0
    return 10800.0


class CaptureClient:
    def __init__(
        self,
        socket_path: Path | None = None,
        job_id: str | None = None,
        *,
        broker_url: str | None = None,
        internal_token: str | None = None,
        direct_publish: bool = False,
        guard_space: bool = False,
    ) -> None:
        if socket_path is None and not broker_url:
            raise ValueError("CaptureClient requires either socket_path or broker_url")
        self.socket_path = socket_path
        self.broker_url = broker_url.rstrip("/") if broker_url else None
        self.internal_token = internal_token if internal_token is not None else settings.internal_token
        self.job_id = job_id
        self.direct_publish = direct_publish
        self.guard_space = guard_space
        self.guard_space_supported = False

    def _http_request(
        self,
        operation: Operation,
        *,
        recipient: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> Reply:
        assert self.broker_url is not None
        method, path = _HTTP_ROUTES[operation]
        url = f"{self.broker_url}{path}"
        headers: dict[str, str] = {}
        if self.internal_token:
            headers["X-Internal-Token"] = self.internal_token
        payload: dict[str, Any] = {}
        if self.job_id is not None:
            payload["job_id"] = self.job_id
        if recipient is not None:
            payload["recipient"] = recipient
        if extra:
            payload.update(extra)

        timeout = httpx.Timeout(_timeout_for(operation), connect=15.0)
        try:
            with httpx.Client(timeout=timeout) as client:
                if method == "GET":
                    response = client.get(url, headers=headers)
                else:
                    response = client.post(url, headers=headers, json=payload)
        except httpx.HTTPError as exc:
            raise BackupStorageError("Could not reach the backup capture service.") from exc

        if response.status_code >= 400:
            detail = ""
            try:
                body = response.json()
                if isinstance(body, dict):
                    detail = str(body.get("message") or body.get("detail") or "")
            except ValueError:
                detail = ""
            raise BackupStorageError(detail or "The capture service rejected the request.")
        try:
            reply = Reply.model_validate_json(response.content)
        except ValueError as exc:
            raise BackupStorageError("Invalid response from the backup capture service.") from exc
        if not reply.ok:
            raise BackupStorageError(reply.message or "The capture service rejected the request.")
        return reply

    @contextmanager
    def _request(
        self,
        operation: Operation,
        *,
        recipient: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> Generator[tuple[Reply, BinaryIO | None]]:
        if self.broker_url is not None:
            yield self._http_request(operation, recipient=recipient, extra=extra), None
            return

        assert self.socket_path is not None
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(_timeout_for(operation))
                connection.connect(str(self.socket_path))
                payload: dict[str, Any] = {
                    "operation": operation,
                    "job_id": self.job_id,
                    "recipient": recipient,
                }
                if extra:
                    payload.update(extra)
                connection.sendall(json.dumps(payload).encode() + b"\n")
                with connection.makefile("rb") as stream:
                    header = stream.readline(512 * 1024 + 1)
                    if not header.endswith(b"\n") or len(header) > 512 * 1024:
                        raise ValueError("Invalid capture response")
                    reply = Reply.model_validate_json(header)
                    if not reply.ok:
                        raise BackupStorageError(reply.message or "The capture service rejected the request.")
                    yield reply, stream
        except BackupStorageError:
            raise
        except (OSError, ValueError) as exc:
            raise BackupStorageError("Could not reach the backup capture service.") from exc

    def ping(self) -> bool:
        try:
            with self._request("ping"):
                return True
        except BackupStorageError:
            return False

    def inventory(self) -> Reply:
        with self._request("inventory") as (reply, _):
            return reply

    def capacity(self) -> tuple[list[DatasetSize], int, int]:
        reply = self.inventory()
        self.guard_space_supported = bool(self.broker_url and reply.guard_space_supported)
        self._require_space_guard_support()
        if reply.available_bytes is None or reply.staging_device is None:
            raise BackupStorageError("Could not verify private capture storage capacity.")
        return reply.datasets, reply.available_bytes, reply.staging_device

    def capture(self) -> None:
        self._require_space_guard_support()
        with self._request("capture", extra={"guard_space": True} if self.guard_space else None):
            pass

    def release(self) -> None:
        with self._request("release"):
            pass

    def discard(self) -> None:
        with self._request("discard"):
            pass

    def _require_space_guard_support(self) -> None:
        if self.guard_space and not self.guard_space_supported:
            raise BackupStorageError("This backup service does not support guarded manual backups.")

    def package(self, destination: Path, *, recipient: str) -> Reply:
        self._require_space_guard_support()
        if self.direct_publish or self.broker_url is not None:
            # Socketless `backup-tools` helper writes directly to `backup-archives` with zero duplicate copy!
            extra: dict[str, Any] = {"direct": True}
            if self.guard_space:
                extra["guard_space"] = True
            with self._request("package", recipient=recipient, extra=extra) as (reply, _):
                if not reply.published_direct:
                    raise BackupStorageError("Backup service did not confirm direct archive publication.")
                if not destination.is_file() or (
                    reply.size is not None and destination.stat().st_size != reply.size
                ):
                    raise BackupStorageError("Published backup archive could not be verified on disk.")
                return reply
        with _new_private_file(destination) as output:
            return self._stream(output, recipient=recipient)

    def _stream(self, output: BinaryIO, *, recipient: str) -> Reply:
        # Legacy Unix-socket transport uses an explicit length and only replies after encryption
        # succeeds; a dropped stream cannot publish a truncated archive.
        with self._request("package", recipient=recipient) as (reply, stream):
            if stream is None:
                raise BackupStorageError("Encrypted stream transfer requires Unix socket transport.")
            length = stream.read(8)
            if len(length) != 8 or (remaining := int.from_bytes(length)) == 0:
                raise BackupStorageError("Invalid encrypted archive size from the capture service.")
            while remaining:
                chunk = stream.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise BackupStorageError("The encrypted archive transfer was interrupted.")
                output.write(chunk)
                remaining -= len(chunk)
            return reply

    def verify_restore(
        self,
        *,
        secret_key: str,
        archive_id: str | None = None,
        upload_name: str | None = None,
    ) -> RestorePreview:
        extra: dict[str, Any] = {"secret_key": secret_key}
        if archive_id:
            extra["archive_id"] = archive_id
        if upload_name:
            extra["upload_name"] = upload_name
        with self._request("verify_restore", extra=extra) as (reply, _):
            if reply.restore_preview is None:
                raise BackupStorageError("Backup service returned an empty verification result.")
            return reply.restore_preview

    def start_verify_restore(
        self,
        *,
        secret_key: str,
        archive_id: str | None = None,
        upload_name: str | None = None,
    ) -> RestoreState:
        extra: dict[str, Any] = {"secret_key": secret_key, "async": True}
        if archive_id:
            extra["archive_id"] = archive_id
        if upload_name:
            extra["upload_name"] = upload_name
        with self._request("verify_restore", extra=extra) as (reply, _):
            if reply.restore is None:
                raise BackupStorageError("Backup service did not start restore verification.")
            return reply.restore

    def start_restore(
        self,
        *,
        secret_key: str | None = None,
        verify_token: str | None = None,
        archive_id: str | None = None,
        upload_name: str | None = None,
        pause_schedules: bool = True,
        skip_safety_snapshot: bool = False,
    ) -> RestoreState:
        extra: dict[str, Any] = {
            "pause_schedules": pause_schedules,
            "skip_safety_snapshot": skip_safety_snapshot,
        }
        if verify_token:
            extra["verify_token"] = verify_token
        if secret_key:
            extra["secret_key"] = secret_key
        if archive_id:
            extra["archive_id"] = archive_id
        if upload_name:
            extra["upload_name"] = upload_name
        with self._request("start_restore", extra=extra) as (reply, _):
            if reply.restore is None:
                raise BackupStorageError("Backup service did not confirm restore start.")
            return reply.restore

    def status(self) -> tuple[RestoreState, BackupProgress | None]:
        with self._request("restore_status") as (reply, _):
            return reply.restore or RestoreState(), reply.progress

    def restore_status(self) -> RestoreState:
        restore, _ = self.status()
        return restore
