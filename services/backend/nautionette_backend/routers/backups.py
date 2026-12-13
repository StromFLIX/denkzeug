"""Human-admin access to encrypted instance backups, not online restore."""

from __future__ import annotations

from collections.abc import Iterator
from typing import BinaryIO

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from .. import backup_controller
from ..background import run_blocking, spawn
from ..backup_admission import BackupRecoveryRequired
from ..backup_archive import validate_recipient
from ..backup_jobs import BackupID, BackupJob, BackupJobBusy, BackupJobRequest, BackupOverview
from ..backup_storage import BackupEstimate, BackupStorageError, Destination
from ..security import require_admin, require_recent, require_user

router = APIRouter(prefix="/api/settings/backups", dependencies=[Depends(require_admin)])
phase_router = APIRouter(dependencies=[Depends(require_user)])
_PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


@phase_router.get("/api/system/backup-phase")
def backup_phase(response: Response) -> dict[str, str]:
    response.headers.update(_PRIVATE)
    return {"phase": backup_controller.phase()}


@router.get("")
def overview(response: Response) -> BackupOverview:
    response.headers.update(_PRIVATE)
    jobs = backup_controller.jobs
    return jobs.overview() if jobs is not None else BackupOverview()


@router.get("/estimate")
async def estimate(response: Response, destination: Destination = "download") -> BackupEstimate:
    response.headers.update(_PRIVATE)
    jobs = backup_controller.jobs
    if jobs is None:
        raise HTTPException(503, "In-app backups are unavailable.")
    try:
        return await run_blocking(jobs.estimate, backup_controller.capture_client(), destination)
    except BackupStorageError as exc:
        raise HTTPException(409, str(exc)) from None
    except OSError:
        raise HTTPException(503, "Backup capacity could not be measured.") from None


@router.post("/jobs", status_code=202, dependencies=[Depends(require_recent)])
async def queue_job(request: BackupJobRequest, response: Response) -> BackupJob:
    response.headers.update(_PRIVATE)
    jobs = backup_controller.jobs
    if jobs is None:
        raise HTTPException(503, "In-app backups are unavailable.")
    try:
        await run_blocking(validate_recipient, request.recipient)
    except ValueError:
        raise HTTPException(422, "Enter a valid native age public key.") from None
    except OSError:
        raise HTTPException(503, "Backup encryption is unavailable.") from None
    try:
        # Keep reservation and task ownership in the same event-loop turn:
        # cancellation cannot strand a reserved job between these operations.
        job = jobs.reserve(request)
        spawn(
            run_blocking(jobs.run, job, request.recipient, backup_controller.adapter_factory()),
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
