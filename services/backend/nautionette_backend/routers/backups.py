"""Human-admin access to encrypted instance backups, policy, and safe in-UI restore."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from .. import auth, backup_controller
from ..auth_store import fail, throttle
from ..background import run_blocking, spawn
from ..backup_admission import BackupRecoveryRequired
from ..backup_archive import MIN_OVERRIDE_FREE_BYTES, validate_recipient
from ..backup_capture_client import BackupProgress, RestorePreview, RestoreState
from ..backup_jobs import (
    BackupConfig,
    BackupConfigUpdate,
    BackupID,
    BackupJob,
    BackupJobBusy,
    BackupJobRequest,
    BackupOverview,
)
from ..backup_storage import BackupEstimate, BackupStorageError, Destination
from ..security import require_admin, require_recent, require_user, validate_public_origin

router = APIRouter(prefix="/api/settings/backups", dependencies=[Depends(require_admin)])
phase_router = APIRouter(dependencies=[Depends(require_user)])
bootstrap_restore_router = APIRouter(prefix="/api/auth/bootstrap/restore", tags=["Accounts"])
_PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
_MAX_UPLOAD_BYTES = 100 * 1024 * 1024 * 1024  # 100 GiB safety ceiling
_MAX_CHUNK_BYTES = 32 * 1024 * 1024  # 32 MiB max single chunk
_UPLOAD_ID = re.compile(r"^[a-f0-9]{32}$")
_UPLOAD_TTL_SECONDS = 6 * 3600


class RestoreVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    backup_id: BackupID | None = None
    upload_id: BackupID | None = None
    secret_key: str = Field(min_length=10, max_length=4096)


class RestoreStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verify_token: BackupID | None = None
    backup_id: BackupID | None = None
    upload_id: BackupID | None = None
    secret_key: str | None = Field(default=None, min_length=10, max_length=4096)
    confirmation: str = Field(pattern=r"^RESTORE$")
    pause_schedules: bool = True
    skip_safety_snapshot: bool = False


class UploadSessionResponse(BaseModel):
    upload_id: BackupID
    chunk_size: int


class UploadChunkResponse(BaseModel):
    upload_id: BackupID
    received_bytes: int


class BootstrapRestoreStatusResponse(BaseModel):
    restore: RestoreState = Field(default_factory=RestoreState)
    progress: BackupProgress | None = None


class BootstrapRestoreVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upload_id: BackupID
    secret_key: str = Field(min_length=10, max_length=4096)


class BootstrapRestoreStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verify_token: BackupID
    confirmation: str = Field(pattern=r"^RESTORE$")
    pause_schedules: bool = True
    skip_safety_snapshot: bool = False


def _require_jobs() -> backup_controller.BackupJobs:
    jobs = backup_controller.jobs
    if jobs is None:
        raise HTTPException(503, "In-app backups are unavailable.")
    return jobs


def _setup_token(
    request: Request,
    x_setup_token: str | None = Header(default=None, alias="X-Setup-Token"),
    *,
    rate_limit: int = 30,
    rate_bucket: str = "action",
) -> str:
    """Validate origin and single-use setup code for pre-bootstrap restore operations."""
    validate_public_origin(request)
    peer = request.client.host if request.client else "unknown"
    # Upload chunks and progress polls must not exhaust the verify/apply budget.
    throttle(f"bootstrap.restore:{rate_bucket}:ip:{peer}", rate_limit)
    token = (x_setup_token or "").strip()
    if not token or len(token) > 512:
        fail(400, "invalid_link", "Enter a valid setup code from your server logs.")
    auth.verify_setup_token(token)
    return token


def _create_upload_session(jobs: backup_controller.BackupJobs) -> UploadSessionResponse:
    _prune_stale_uploads(jobs.scratch)
    upload_id = uuid4().hex
    target = _upload_path(jobs.scratch, upload_id)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    os.close(fd)
    return UploadSessionResponse(upload_id=upload_id, chunk_size=16 * 1024 * 1024)


async def _append_upload_chunk(
    jobs: backup_controller.BackupJobs,
    upload_id: BackupID,
    request: Request,
    offset: int,
) -> UploadChunkResponse:
    target = _upload_path(jobs.scratch, upload_id)
    if not target.is_file():
        raise HTTPException(404, "Upload session not found or expired.")

    def _check_offset() -> int:
        return target.stat().st_size

    current_size = await run_blocking(_check_offset)
    if offset != current_size:
        raise HTTPException(
            409,
            f"Upload offset mismatch (expected {current_size}, got {offset}).",
        )

    chunk_written = 0
    fd = os.open(target, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        with os.fdopen(fd, "wb") as stream:
            async for piece in request.stream():
                if not piece:
                    continue
                chunk_written += len(piece)
                if chunk_written > _MAX_CHUNK_BYTES:
                    raise HTTPException(413, "Upload chunk exceeds 32 MiB limit.")
                if current_size + chunk_written > _MAX_UPLOAD_BYTES:
                    raise HTTPException(413, "Uploaded backup archive exceeds maximum supported size.")
                stream.write(piece)
            stream.flush()
    except BaseException:
        # Truncate back to exact pre-chunk offset so a retried chunk is idempotent!
        try:
            os.truncate(target, current_size)
        except OSError:
            pass
        raise

    return UploadChunkResponse(upload_id=upload_id, received_bytes=current_size + chunk_written)


def _upload_path(directory: Path, upload_id: str) -> Path:
    if not _UPLOAD_ID.fullmatch(upload_id):
        raise HTTPException(422, "Invalid upload session ID.")
    return directory / f".restore-upload-{upload_id}.tar.gz.age"


def _prune_stale_uploads(directory: Path) -> None:
    cutoff = time.time() - _UPLOAD_TTL_SECONDS
    try:
        for entry in directory.iterdir():
            if entry.name.startswith(".restore-upload-") and entry.name.endswith(".tar.gz.age"):
                try:
                    if entry.stat().st_mtime < cutoff:
                        entry.unlink(missing_ok=True)
                except OSError:
                    continue
    except OSError:
        pass


async def _stream_upload_to_private_file(upload: UploadFile, directory: Path) -> Path:
    name = f".restore-upload-{uuid4().hex}.tar.gz.age"
    target = directory / name
    written = 0
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            while chunk := await upload.read(1024 * 1024):
                written += len(chunk)
                if written > _MAX_UPLOAD_BYTES:
                    raise HTTPException(413, "Uploaded backup archive exceeds maximum supported size.")
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    if written == 0:
        target.unlink(missing_ok=True)
        raise HTTPException(422, "Uploaded backup file is empty.")
    return target


@phase_router.get("/api/system/backup-phase")
def backup_phase(response: Response) -> dict[str, str]:
    response.headers.update(_PRIVATE)
    return {"phase": backup_controller.phase()}


@router.get("")
async def overview(response: Response) -> BackupOverview:
    response.headers.update(_PRIVATE)
    jobs = backup_controller.jobs
    if jobs is None:
        return BackupOverview()

    def _collect() -> BackupOverview:
        service_ok = True
        restore_state: RestoreState | None = None
        progress: BackupProgress | None = None
        if backup_controller.has_capture_transport():
            try:
                client = backup_controller.capture_client()
                if hasattr(client, "status"):
                    restore_state, progress = client.status()
                else:
                    restore_state = client.restore_status()
            except BackupStorageError:
                service_ok = False
        return jobs.overview(restore=restore_state, progress=progress, service_ok=service_ok)

    return await run_blocking(_collect)


@router.put("/config", dependencies=[Depends(require_recent)])
async def update_config(request: BackupConfigUpdate, response: Response) -> BackupConfig:
    response.headers.update(_PRIVATE)
    jobs = _require_jobs()
    try:
        return await run_blocking(jobs.update_config, request)
    except BackupJobBusy as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except OSError:
        raise HTTPException(503, "Backup settings could not be saved.") from None


@router.get("/estimate")
async def estimate(response: Response, destination: Destination = "download") -> BackupEstimate:
    response.headers.update(_PRIVATE)
    jobs = _require_jobs()
    try:
        client = backup_controller.capture_client()
        result = await run_blocking(jobs.estimate, client, destination)
        if destination == "download" and client.guard_space_supported:
            result.manual_override_min_free_bytes = MIN_OVERRIDE_FREE_BYTES
        return result
    except BackupStorageError as exc:
        raise HTTPException(409, str(exc)) from None
    except OSError:
        raise HTTPException(503, "Backup capacity could not be measured.") from None


@router.post("/jobs", status_code=202, dependencies=[Depends(require_recent)])
async def queue_job(request: BackupJobRequest, response: Response) -> BackupJob:
    response.headers.update(_PRIVATE)
    jobs = _require_jobs()
    try:
        recipient = request.recipient
        if recipient is None:
            recipient = jobs.get_config().recipient.strip()
        if not recipient:
            raise HTTPException(422, "Set up a recovery key before creating a backup.")
        await run_blocking(validate_recipient, recipient)
    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(422, "Enter a valid native age public key.") from None
    except OSError:
        raise HTTPException(503, "Backup encryption is unavailable.") from None
    try:
        # Keep reservation and task ownership in the same event-loop turn:
        # cancellation cannot strand a reserved job between these operations.
        factory = backup_controller.adapter_factory()
        job = jobs.reserve(request)
        spawn(run_blocking(jobs.run, job, recipient, factory), name=f"backup-{job.id}")
    except (BackupJobBusy, BackupStorageError) as exc:
        raise HTTPException(409, str(exc)) from None
    except (OSError, BackupRecoveryRequired):
        raise HTTPException(503, "Backup admission could not be verified.") from None
    return job.model_copy()


def _stream(file: BinaryIO) -> Iterator[bytes]:
    with file:
        while chunk := file.read(1024 * 1024):
            yield chunk


@router.get("/jobs/{job_id}/download", response_class=StreamingResponse)
def download(job_id: BackupID) -> StreamingResponse:
    jobs = backup_controller.jobs
    item = jobs.download(job_id) if jobs is not None else None
    if item is None:
        raise HTTPException(404, "This encrypted backup is no longer available.", headers=_PRIVATE)
    file, size = item
    return StreamingResponse(
        _stream(file),
        media_type="application/octet-stream",
        background=BackgroundTask(file.close),
        headers={
            **_PRIVATE,
            "Content-Length": str(size),
            "Content-Disposition": f'attachment; filename="denkzeug-{job_id}.tar.gz.age"',
        },
    )


@router.delete("/jobs/{job_id}/download", status_code=204)
def delete_download(job_id: BackupID) -> Response:
    jobs = backup_controller.jobs
    if jobs is not None:
        try:
            jobs.delete_download(job_id)
        except BackupJobBusy as exc:
            raise HTTPException(409, str(exc)) from None
    return Response(status_code=204, headers=_PRIVATE)


@router.delete("/archives/{backup_id}", status_code=204, dependencies=[Depends(require_recent)])
def delete_archive(backup_id: BackupID) -> Response:
    jobs = _require_jobs()
    try:
        jobs.delete_backup(backup_id)
    except BackupJobBusy as exc:
        raise HTTPException(409, str(exc)) from None
    return Response(status_code=204, headers=_PRIVATE)


# ------------------------------------------------ chunked restore file uploads


@router.post("/restore/uploads", status_code=201, dependencies=[Depends(require_recent)])
def init_restore_upload(response: Response) -> UploadSessionResponse:
    """Create a chunked upload session directly on `backup-archives` (bypasses /tmp spooling)."""
    response.headers.update(_PRIVATE)
    return _create_upload_session(_require_jobs())


@router.put("/restore/uploads/{upload_id}")
async def append_restore_upload_chunk(
    upload_id: BackupID,
    request: Request,
    response: Response,
    offset: int = Query(..., ge=0),
) -> UploadChunkResponse:
    """Append a raw binary chunk at exact `offset` (proxy-safe for 20 GB+ uploads)."""
    response.headers.update(_PRIVATE)
    return await _append_upload_chunk(_require_jobs(), upload_id, request, offset)


@router.delete("/restore/uploads/{upload_id}", status_code=204)
def discard_restore_upload(upload_id: BackupID) -> Response:
    jobs = _require_jobs()
    _upload_path(jobs.scratch, upload_id).unlink(missing_ok=True)
    return Response(status_code=204, headers=_PRIVATE)


# ---------------------------------------------- async & legacy restore verbs


@router.post("/restore/verify-async", status_code=202, dependencies=[Depends(require_recent)])
async def verify_restore_async(request: RestoreVerifyRequest, response: Response) -> RestoreState:
    """Start non-blocking background decrypt & checksum verification (safe for 20 GB+ archives)."""
    response.headers.update(_PRIVATE)
    jobs = _require_jobs()
    if bool(request.backup_id) == bool(request.upload_id):
        raise HTTPException(422, "Specify either backup_id or upload_id.")
    upload_name: str | None = None
    if request.backup_id:
        if not jobs._path(request.backup_id).is_file():
            raise HTTPException(404, "Saved backup archive was not found.")
    elif request.upload_id:
        path = _upload_path(jobs.scratch, request.upload_id)
        if not path.is_file() or path.stat().st_size == 0:
            raise HTTPException(404, "Uploaded backup archive was not found.")
        upload_name = path.name
    try:
        client = backup_controller.capture_client()
        return await run_blocking(
            lambda: client.start_verify_restore(
                secret_key=request.secret_key,
                archive_id=request.backup_id,
                upload_name=upload_name,
            )
        )
    except BackupStorageError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post("/restore/verify", dependencies=[Depends(require_recent)])
async def verify_restore(request: RestoreVerifyRequest, response: Response) -> RestorePreview:
    response.headers.update(_PRIVATE)
    jobs = _require_jobs()
    if not request.backup_id or not jobs._path(request.backup_id).is_file():
        raise HTTPException(404, "Saved backup archive was not found.")
    try:
        client = backup_controller.capture_client()
        return await run_blocking(
            lambda: client.verify_restore(
                secret_key=request.secret_key,
                archive_id=request.backup_id,
            )
        )
    except BackupStorageError as exc:
        raise HTTPException(422, str(exc)) from None


@router.post("/restore/apply", status_code=202, dependencies=[Depends(require_recent)])
async def apply_restore(request: RestoreStartRequest, response: Response) -> RestoreState:
    response.headers.update(_PRIVATE)
    jobs = _require_jobs()
    client = backup_controller.capture_client()
    if request.verify_token:
        try:
            return await run_blocking(
                lambda: client.start_restore(
                    verify_token=request.verify_token,
                    pause_schedules=request.pause_schedules,
                    skip_safety_snapshot=request.skip_safety_snapshot,
                )
            )
        except BackupStorageError as exc:
            raise HTTPException(409, str(exc)) from None

    if not request.secret_key:
        raise HTTPException(422, "Provide either verify_token or secret_key.")
    upload_name: str | None = None
    if request.backup_id:
        if not jobs._path(request.backup_id).is_file():
            raise HTTPException(404, "Saved backup archive was not found.")
    elif request.upload_id:
        path = _upload_path(jobs.scratch, request.upload_id)
        if not path.is_file():
            raise HTTPException(404, "Uploaded backup archive was not found.")
        upload_name = path.name
    else:
        raise HTTPException(422, "Specify verify_token, backup_id, or upload_id.")

    try:
        return await run_blocking(
            lambda: client.start_restore(
                secret_key=request.secret_key,
                archive_id=request.backup_id,
                upload_name=upload_name,
                pause_schedules=request.pause_schedules,
                skip_safety_snapshot=request.skip_safety_snapshot,
            )
        )
    except BackupStorageError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/restore/upload/verify", dependencies=[Depends(require_recent)])
async def verify_uploaded_restore(
    response: Response,
    file: UploadFile = File(...),
    secret_key: str = Form(..., min_length=10, max_length=4096),
) -> RestorePreview:
    response.headers.update(_PRIVATE)
    jobs = _require_jobs()
    staged = await _stream_upload_to_private_file(file, jobs.scratch)
    try:
        client = backup_controller.capture_client()
        return await run_blocking(
            lambda: client.verify_restore(
                secret_key=secret_key,
                upload_name=staged.name,
            )
        )
    except BackupStorageError as exc:
        raise HTTPException(422, str(exc)) from None
    finally:
        staged.unlink(missing_ok=True)


@router.post("/restore/upload/apply", status_code=202, dependencies=[Depends(require_recent)])
async def apply_uploaded_restore(
    response: Response,
    file: UploadFile = File(...),
    secret_key: str = Form(..., min_length=10, max_length=4096),
    confirmation: str = Form(..., pattern=r"^RESTORE$"),
    pause_schedules: bool = Form(True),
) -> RestoreState:
    response.headers.update(_PRIVATE)
    _ = confirmation  # validated by Form pattern
    jobs = _require_jobs()
    staged = await _stream_upload_to_private_file(file, jobs.scratch)
    try:
        client = backup_controller.capture_client()
        return await run_blocking(
            lambda: client.start_restore(
                secret_key=secret_key,
                upload_name=staged.name,
                pause_schedules=pause_schedules,
            )
        )
    except BackupStorageError as exc:
        staged.unlink(missing_ok=True)
        raise HTTPException(409, str(exc)) from None
    except BaseException:
        staged.unlink(missing_ok=True)
        raise


# ------------------------------------ pre-bootstrap restore (setup-code gated)


@bootstrap_restore_router.post("/uploads", status_code=201)
def bootstrap_init_restore_upload(
    request: Request,
    response: Response,
    x_setup_token: str | None = Header(default=None, alias="X-Setup-Token"),
) -> UploadSessionResponse:
    """Create a chunked upload session on an uninitialized instance using the setup code."""
    response.headers.update(_PRIVATE)
    _setup_token(request, x_setup_token, rate_limit=60)
    return _create_upload_session(_require_jobs())


@bootstrap_restore_router.put("/uploads/{upload_id}")
async def bootstrap_append_restore_upload_chunk(
    upload_id: BackupID,
    request: Request,
    response: Response,
    offset: int = Query(..., ge=0),
    x_setup_token: str | None = Header(default=None, alias="X-Setup-Token"),
) -> UploadChunkResponse:
    """Append a raw binary chunk for pre-bootstrap restore (higher limit for multi-GB archives)."""
    response.headers.update(_PRIVATE)
    _setup_token(request, x_setup_token, rate_limit=2000, rate_bucket="chunk")
    return await _append_upload_chunk(_require_jobs(), upload_id, request, offset)


@bootstrap_restore_router.delete("/uploads/{upload_id}", status_code=204)
def bootstrap_discard_restore_upload(
    upload_id: BackupID,
    request: Request,
    x_setup_token: str | None = Header(default=None, alias="X-Setup-Token"),
) -> Response:
    _setup_token(request, x_setup_token, rate_limit=60)
    jobs = _require_jobs()
    _upload_path(jobs.scratch, upload_id).unlink(missing_ok=True)
    return Response(status_code=204, headers=_PRIVATE)


@bootstrap_restore_router.post("/verify-async", status_code=202)
async def bootstrap_verify_restore_async(
    body: BootstrapRestoreVerifyRequest,
    request: Request,
    response: Response,
    x_setup_token: str | None = Header(default=None, alias="X-Setup-Token"),
) -> RestoreState:
    """Start background decrypt & checksum verification using the setup code."""
    response.headers.update(_PRIVATE)
    _setup_token(request, x_setup_token, rate_limit=30)
    jobs = _require_jobs()
    path = _upload_path(jobs.scratch, body.upload_id)
    if not path.is_file() or path.stat().st_size == 0:
        raise HTTPException(404, "Uploaded backup archive was not found.")
    try:
        client = backup_controller.capture_client()
        return await run_blocking(
            lambda: client.start_verify_restore(
                secret_key=body.secret_key,
                upload_name=path.name,
            )
        )
    except BackupStorageError as exc:
        raise HTTPException(422, str(exc)) from None


@bootstrap_restore_router.get("/status")
async def bootstrap_restore_status(
    request: Request,
    response: Response,
    x_setup_token: str | None = Header(default=None, alias="X-Setup-Token"),
) -> BootstrapRestoreStatusResponse:
    """Poll restore verification or apply progress while the instance is still uninitialized."""
    response.headers.update(_PRIVATE)
    _setup_token(request, x_setup_token, rate_limit=600, rate_bucket="status")
    _require_jobs()
    try:
        client = backup_controller.capture_client()

        def _collect() -> BootstrapRestoreStatusResponse:
            if hasattr(client, "status"):
                restore_state, progress = client.status()
            else:
                restore_state, progress = client.restore_status(), None
            return BootstrapRestoreStatusResponse(restore=restore_state, progress=progress)

        return await run_blocking(_collect)
    except BackupStorageError as exc:
        raise HTTPException(503, str(exc)) from None


@bootstrap_restore_router.post("/apply", status_code=202)
async def bootstrap_apply_restore(
    body: BootstrapRestoreStartRequest,
    request: Request,
    response: Response,
    x_setup_token: str | None = Header(default=None, alias="X-Setup-Token"),
) -> RestoreState:
    """Apply a verified restore archive to an uninitialized instance without creating a temp admin."""
    response.headers.update(_PRIVATE)
    token = _setup_token(request, x_setup_token, rate_limit=20)
    _require_jobs()
    client = backup_controller.capture_client()
    try:
        state = await run_blocking(
            lambda: client.start_restore(
                verify_token=body.verify_token,
                pause_schedules=body.pause_schedules,
                skip_safety_snapshot=body.skip_safety_snapshot,
            )
        )
    except BackupStorageError as exc:
        raise HTTPException(409, str(exc)) from None
    # Consume the setup code only after docker-broker accepts the restore job so a
    # rejected preflight (for example low disk space) can still be retried.
    auth.consume_setup_token(token)
    return state
