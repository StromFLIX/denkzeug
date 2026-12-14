"""Verify unattended input access using the exact Temporal start event."""

import logging

from fastapi import HTTPException
from nautionette.workflow_authority import guarded_queue, resource_fields
from temporalio.service import RPCError, RPCStatusCode

from . import access
from .clients import authoring, temporal
from .config import settings
from .db import db
from .schedules import schedule_workflow_name
from .security import Principal
from .workflow_inputs import validate_inputs

log = logging.getLogger(__name__)


def active_owner(user_id: object) -> Principal | None:
    if not isinstance(user_id, str) or not user_id:
        return None
    row = db.one("SELECT role FROM auth_users WHERE id=? AND status='active'", (user_id,))
    return Principal(user_id, row["role"]) if row else None


async def authorize(workflow_id: str, run_id: str, workflow: str, loaded_references: dict[str, str]) -> None:
    start = await temporal.execution_start(workflow_id, run_id)
    if start["workflow"] != workflow or start["task_queue"] not in {
        settings.temporal_task_queue,
        guarded_queue(settings.temporal_task_queue),
    }:
        raise HTTPException(403, "Invalid workflow execution identity.")
    schedule_id = start["schedule_id"]
    if schedule_id is not None and (
        not isinstance(schedule_id, str) or schedule_workflow_name(schedule_id) != workflow
    ):
        raise HTTPException(403, "Invalid schedule identity.")
    definition = await authoring.get_workflow(workflow)
    schema = (definition.get("manifest") or {}).get("inputs")
    # Old worker/new manifest (or the reverse) must not validate against a
    # different set of references from those the executing code declares.
    if resource_fields(schema) != loaded_references:
        raise HTTPException(409, "Workflow inputs changed. Wait for the worker to reload, then try again.")
    if db.workflow_settings(workflow)["disabled"]:
        raise HTTPException(403, "The workflow is disabled.")
    # Continue-as-new may replace memo/search attributes; recover the original
    # authority from immutable execution history. A child cannot pick an owner:
    # it inherits authority only from its actual parent on the guarded queue.
    ancestor = start
    seen: set[tuple[str, str]] = set()
    while True:
        seen.add((workflow_id, run_id))
        first_run = ancestor.get("first_run_id")
        if first_run and first_run != run_id:
            run_id = first_run
        elif ancestor.get("parent_run_id"):
            workflow_id, run_id = ancestor["parent_workflow_id"], ancestor["parent_run_id"]
        else:
            break
        if (workflow_id, run_id) in seen or len(seen) >= 32:
            raise HTTPException(403, "The original execution could not be verified.")
        ancestor = await temporal.execution_start(workflow_id, run_id)
    owner_id = ancestor["owner_user_id"]
    if not loaded_references and not owner_id and start["task_queue"] == settings.temporal_task_queue:
        # Legacy schedules had no owner and could only use ordinary inputs.
        return
    who = active_owner(owner_id)
    if who is None or not access.allowed("workflow", workflow, who):
        raise HTTPException(403, "The execution owner no longer has access to this workflow.")
    if loaded_references or schedule_id:
        validate_inputs(workflow, schema, start["input"], who=who)


async def verify(workflow_id: str, run_id: str, workflow: str, loaded_references: dict[str, str]) -> None:
    try:
        await authorize(workflow_id, run_id, workflow, loaded_references)
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            raise HTTPException(403, "The workflow execution could not be verified.") from exc
        log.warning("Temporal unavailable during input authorization: %s", exc.status.name)
        raise HTTPException(503, "Execution authorization is temporarily unavailable.") from exc
    except ValueError as exc:
        raise HTTPException(403, "The workflow start metadata is invalid.") from exc
