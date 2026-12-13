"""Human-admin bridge to the opt-in host backup controller, never a Docker client."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from ..security import require_admin, require_recent

router = APIRouter(prefix="/api/settings/backups", dependencies=[Depends(require_admin)])
SOCKET = Path("/run/denkzeug-backups/control.sock")
MAX_RESPONSE = 256 * 1024
Action = Literal["create", "verify", "restore"]
Status = Literal["queued", "running", "succeeded", "failed", "awaiting_resume"]
BackupID = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    interval_hours: int = Field(default=0, ge=0, le=720)
    keep: int = Field(default=7, ge=1, le=90)


class JobRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Action
    backup_id: BackupID | None = None
    confirmation: Literal["RESTORE"] | None = None


class Job(BaseModel):
    id: BackupID
    action: Action
    status: Status
    backup_id: BackupID | None
    message: str


class Backup(BaseModel):
    id: BackupID
    created_at: str
    bytes: int
    release: str


class DatasetSize(BaseModel):
    name: str
    bytes: int


class Capacity(BaseModel):
    datasets: list[DatasetSize]
    estimated_bytes: int
    required_bytes: int
    available_bytes: int


class Estimate(BaseModel):
    status: Literal["idle", "running", "ready", "failed"]
    capacity: Capacity | None = None
    message: str = ""


class Overview(BaseModel):
    available: bool = False
    supports_estimates: bool = False
    destination: str | None = None
    policy: Policy = Field(default_factory=Policy)
    backups: list[Backup] = Field(default_factory=list)
    job: Job | None = None
    last_verified_at: str | None = None


def exchange(operation: str, payload: BaseModel | None = None) -> object:
    request = {"operation": operation, "payload": payload.model_dump() if payload is not None else {}}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(3)
        connection.connect(str(SOCKET))
        connection.sendall(json.dumps(request).encode() + b"\n")
        with connection.makefile("rb") as stream:
            line = stream.readline(MAX_RESPONSE + 1)
    if len(line) > MAX_RESPONSE or not line.endswith(b"\n"):
        raise ValueError("Invalid controller response")
    response = json.loads(line)
    if not isinstance(response, dict):
        raise ValueError("Invalid controller response")
    if response.get("error"):
        raise HTTPException(
            409, "The backup controller rejected this request. Refresh its status and try again."
        )
    return response["result"]


@router.get("")
def overview() -> Overview:
    """Show filesystem backups, controller availability and the latest job."""
    try:
        return Overview.model_validate(exchange("overview"))
    except (OSError, ValueError, KeyError, TypeError):
        return Overview()


@router.get("/estimate")
def get_estimate() -> Estimate:
    return read_estimate("estimate")


@router.post("/estimate", status_code=202)
def start_estimate() -> Estimate:
    return read_estimate("measure")


def read_estimate(operation: Literal["estimate", "measure"]) -> Estimate:
    try:
        return Estimate.model_validate(exchange(operation))
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, "The host backup controller is unavailable.") from None


@router.put("/policy", dependencies=[Depends(require_recent)])
def update_policy(policy: Policy) -> Policy:
    """Set the host controller's interval and count-based automatic retention."""
    try:
        return Policy.model_validate(exchange("policy", policy))
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, "The host backup controller is unavailable.") from None


@router.post("/jobs", status_code=202, dependencies=[Depends(require_recent)])
def queue_job(job: JobRequest) -> Job:
    """Queue a capture, checksum verification or explicitly confirmed offline restore."""
    if (job.action == "create") != (job.backup_id is None) or (
        (job.action == "restore") != (job.confirmation == "RESTORE")
    ):
        raise HTTPException(
            422, "Select a backup for verification or restore and explicitly confirm restores."
        )
    try:
        return Job.model_validate(exchange("job", job))
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, "The host backup controller is unavailable.") from None
