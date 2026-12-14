"""Human-admin access to encrypted instance backups, policy, and safe in-UI restore."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from .. import backup_controller
from ..background import run_blocking, spawn
from ..backup_admission import BackupRecoveryRequired
from ..backup_archive import validate_recipient
from ..backup_capture_client import RestorePreview, RestoreState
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
from ..security import require_admin, require_recent, require_user

router = APIRouter(prefix="/api/settings/backups", dependencies=[Depends(require_admin)])
phase_router = APIRouter(dependencies=[Depends(require_user)])
_PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
_MAX_UPLOAD_BYTES = 50 * 1024 * 1024 * 1024  # 50 GiB safety ceiling


class RestoreVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    backup_id: BackupID
    secret_key: str = Field(min_length=10, max_length=4096)


class RestoreStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    backup_id: BackupID
    secret_key: str = Field(min_length=10, max_length=4096)
    confirmation: str = Field(pattern=r"^RESTORE$")
    pause_schedules: bool = True


def _require_jobs() -> backup_controller.BackupJobs:
    jobs = backup_controller.jobs
    if jobs is None:
        raise HTTPException(503, "In-app backups are unavailable.")
    return jobs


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
        if os.environ.get("BACKUP_CAPTURE_SOCKET"):
            try:
                client = backup_controller.capture_client()
                restore_state = client.restore_status()
            except BackupStorageError:
                service_ok = False
        return jobs.overview(restore=restore_state, service_ok=service_ok)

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
        return await run_blocking(jobs.estimate, backup_controller.capture_client(), destination)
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
        job = jobs.reserve(request)
        spawn(
            run_blocking(jobs.run, job, recipient, backup_controller.adapter_factory()),
            name=f"backup-{job.id}",
        )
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


@router.post("/restore/verify", dependencies=[Depends(require_recent)])
async def verify_restore(request: RestoreVerifyRequest, response: Response) -> RestorePreview:
    response.headers.update(_PRIVATE)
    jobs = _require_jobs()
    if not jobs._path(request.backup_id).is_file():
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
    if not jobs._path(request.backup_id).is_file():
        raise HTTPException(404, "Saved backup archive was not found.")
    try:
        client = backup_controller.capture_client()
        return await run_blocking(
            lambda: client.start_restore(
                secret_key=request.secret_key,
                archive_id=request.backup_id,
                pause_schedules=request.pause_schedules,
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
