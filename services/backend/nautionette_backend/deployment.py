"""One validated deployment path for the app, promotion, and agent tools."""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import HTTPException
from nautionette.source import SourceError, parse_manifest
from nautionette.workflow_authority import resource_fields
from pydantic import BaseModel
from temporalio.service import RPCError, RPCStatusCode

from . import access, api_keys, backup_runtime
from .clients import authoring, temporal
from .events import bus
from .runs import restart_worker
from .workflow_control import workflow_lock


class WorkflowSource(BaseModel):
    code: str
    files: dict[str, str] | None = None
    message: str = ""


@backup_runtime.admitted
async def deploy(
    name: str, code: str, message: str = "", files: dict[str, str] | None = None
) -> dict[str, Any]:
    async with workflow_lock(name):
        return await _deploy(name, code, message, files)


async def _deploy(name: str, code: str, message: str, files: dict[str, str] | None = None) -> dict[str, Any]:
    access.require_execution()
    await require_guarded_schedules(name, code)
    access.register_resource("workflow", name)
    try:
        result = (
            await authoring.deploy(name, code, files)
            if files is not None
            else await authoring.deploy(name, code)
        )
    except httpx.HTTPStatusError as exc:
        try:
            detail = exc.response.json().get("detail", "Workflow deployment failed")
        except ValueError:
            detail = "Workflow deployment failed"
        raise HTTPException(status_code=exc.response.status_code, detail=detail) from exc
    api_keys.workflow_identity(name)
    bus.publish("workflow.published", {"workflow": name, "message": message})
    result["worker_restart"] = await restart_worker()
    result["ready"] = bool(result["worker_restart"].get("ok"))
    return result


async def require_guarded_schedules(name: str, code: str) -> None:
    """Do not introduce reference fields on a schedule an old worker could pick up."""
    try:
        candidate = parse_manifest(code)
    except (SourceError, SyntaxError, ValueError):
        candidate = {}  # The authoring validator returns its existing detailed errors.
    if not resource_fields(candidate.get("inputs")):
        return
    try:
        ids = await temporal.workflow_schedule_ids(name)
        for schedule_id in ids:
            try:
                guarded = await temporal.schedule_uses_guard(schedule_id)
            except RPCError as exc:
                if exc.status == RPCStatusCode.NOT_FOUND:
                    continue
                raise
            if not guarded:
                raise HTTPException(
                    409, "Re-save or remove older schedules before publishing resource fields."
                )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "Cannot verify schedule state before publishing resource fields.") from exc
