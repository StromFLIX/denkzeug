"""Workflows, the drafts waiting for approval, and their schedules."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from nautionette.ids import new_schedule_id
from nautionette.manifest import NAME_RE
from nautionette.source import parse_manifest, unified_diff
from nautionette.workflow_bundle import bundle_revision
from nautionette.workspace_definition import (
    Bindings,
    LiteralBinding,
    read_workspace,
    replace_overrides,
    validate_bindings,
)
from pydantic import Field
from temporalio.service import RPCError, RPCStatusCode

from .. import access, backup_runtime, local_apps, self_healing, system_workflows
from ..clients import authoring, temporal
from ..db import db
from ..deployment import WorkflowSource, _deploy, deploy, require_guarded_schedules
from ..events import bus
from ..runs import restart_worker
from ..schedules import ScheduleRequest, schedule_workflow_name, temporal_spec
from ..schemas import (
    DraftDetailResponse,
    DraftDiscardResponse,
    DraftPublishResponse,
    DraftsListResponse,
    OkResponse,
    ScheduleListResponse,
    ScheduleSaveResponse,
    WorkflowDeleteResponse,
    WorkflowDeployResponse,
    WorkflowDetailResponse,
    WorkflowInputOptionsResponse,
    WorkflowSettingsPatch,
    WorkflowSettingsResponse,
    WorkflowsListResponse,
    WorkflowSummary,
    WorkflowValidateRequest,
    WorkflowValidateResponse,
)
from ..security import require_user
from ..workflow_control import workflow_lock
from ..workflow_graph import definition_graph
from ..workflow_inputs import input_options, validate_inputs

router = APIRouter(dependencies=[Depends(require_user)])

CHAT_MODES = {"same", "new"}


def _private_settings(name: str) -> dict[str, Any]:
    fields = dict(db.workflow_settings(name))
    if fields.get("chat_id"):
        row = db.one("SELECT owner_user_id FROM chats WHERE id=?", (fields["chat_id"],))
        if row is None or row["owner_user_id"] != access.human_id():
            fields["chat_id"] = None
    return fields


async def _schedules() -> list[dict[str, Any]]:
    try:
        return await temporal.schedules()
    except Exception:  # noqa: BLE001 - schedules are extra, not essential
        return []


def _legacy_schedule(name: str, schedules: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((item for item in schedules if item["id"] == f"schedule-{name}"), None)


def _reject_system_mutation(name: str) -> None:
    if system_workflows.is_system(name):
        raise HTTPException(403, "System workflows are managed by Denkzeug.")


@router.get("/api/workflows")
async def list_workflows(include_system: bool | None = None) -> WorkflowsListResponse:
    workflows = access.visible("workflow", await authoring.list_workflows(), "name")
    by_workflow = defaultdict(list)
    who = access.principal()
    if who is not None and who.role == "admin":
        for item in await _schedules():
            by_workflow[item["workflow"]].append(item)
    for workflow in workflows:
        name = workflow["name"]
        workflow["schedules"] = by_workflow[name]
        workflow["schedule"] = _legacy_schedule(name, workflow["schedules"])
        workflow["settings"] = _private_settings(name)
    show_system = system_workflows.show_enabled() if include_system is None else include_system
    if show_system and who is not None and who.role == "admin":
        workflows.extend(await system_workflows.list_workflows())
    return WorkflowsListResponse(workflows=[WorkflowSummary.model_validate(item) for item in workflows])


@router.get("/api/workflows/{name}")
async def get_workflow(
    name: str,
    compact: Annotated[
        bool,
        Query(description="Keep source, manifest and settings. Set false for the graph and recent runs."),
    ] = False,
) -> WorkflowDetailResponse:
    """Read one workflow's source and manifest. MCP omits the graph and recent runs by default."""
    if system_workflows.is_system(name):
        return WorkflowDetailResponse.model_validate(
            await system_workflows.get_workflow(name, compact=compact)
        )
    workflow = await authoring.get_workflow(name)
    if not compact:
        code = workflow.get("code", "")
        workflow["graph"] = definition_graph(code, name)
        try:
            declaration = read_workspace(
                code, (workflow.get("manifest") or {}).get("inputs", {}).get("properties", {})
            )
        except (ValueError, TypeError, SyntaxError):
            declaration = None
        if declaration:
            definition, bindings = declaration
            workflow["workspace"] = {
                **definition.model_dump(exclude_none=True),
                "revision": bundle_revision(code, workflow.get("files")),
                "overrides": bindings.values,
            }
        owner = access.human_id()
        workflow["runs"] = db.list_runs(name, limit=25, owner_user_id=owner) if owner is not None else []
        if owner and workflow["runs"]:
            latest = workflow["runs"][0]
            latest.update(local_apps.workflow_view(latest["workflow_id"], owner))
    workflow["settings"] = _private_settings(name)
    who = access.principal()
    workflow["schedules"] = []
    workflow["schedule"] = None
    workflow["schedule_status"] = "hidden"
    if who is not None and who.role == "admin":
        try:
            schedules = await _workflow_schedules(name)
            workflow["schedules"] = schedules
            workflow["schedule"] = _legacy_schedule(name, schedules)
            workflow["schedule_status"] = "available"
        except Exception:  # noqa: BLE001 - leave the workflow usable if Temporal is down
            workflow["schedule_status"] = "unavailable"
    return WorkflowDetailResponse.model_validate(workflow)


class WorkspaceEdit(Bindings):
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    publish: bool = False


@router.post("/api/workflows/{name}/workspace", include_in_schema=False)
@backup_runtime.admitted
async def edit_workspace(name: str, payload: WorkspaceEdit) -> dict[str, Any]:
    _reject_system_mutation(name)
    who = access.principal()
    if who is None or who.role != "admin" or who.service:
        raise HTTPException(403, "Administrator required")
    if not re.fullmatch(NAME_RE, name):
        raise HTTPException(404, "Workflow not found")
    access.require_resource("workflow", name)
    async with workflow_lock(name):
        current = await authoring.get_workflow(name)
        code = current["code"]
        files = current.get("files")
        if bundle_revision(code, files) != payload.revision:
            raise HTTPException(409, "Definition changed. Reload before editing.")
        try:
            inputs = parse_manifest(code)["inputs"].get("properties", {})
            declaration = read_workspace(code, inputs)
            if declaration is None:
                raise HTTPException(404, "This workflow has not exposed any workspace fields")
            definition, _ = declaration
            bindings = Bindings(values=payload.values)
            validate_bindings(definition, bindings, inputs)
            for step in definition.steps:
                for key, binding in bindings.values.get(step.id, {}).items():
                    if step.fields[key].type == "agent" and isinstance(binding, LiteralBinding):
                        from ..agent_profiles import get_agent, is_system_agent

                        if not isinstance(binding.value, str) or is_system_agent(binding.value):
                            raise ValueError(f"{step.id}.{key}: choose an available saved agent")
                        get_agent(binding.value)
            proposed = replace_overrides(code, bindings)
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, str(exc)) from exc
        if not payload.publish:
            return {
                "diff": unified_diff(code, proposed, f"{name}.py"),
                "revision": bundle_revision(proposed, files),
            }
        if proposed == code:
            return {"ready": True, "unchanged": True, "revision": bundle_revision(code, files)}
        return await _deploy(name, proposed, "Update workflow step settings")


@router.get(
    "/api/workflows/{name}/input-options",
    response_model=WorkflowInputOptionsResponse,
    response_model_exclude_unset=True,
)
async def workflow_input_options(
    name: str,
    field: str = Query(max_length=256),
    q: str = Query(default="", max_length=120),
    selected: str = Query(default="", max_length=128),
    offset: int = Query(default=0, ge=0, le=10000),
    limit: int = Query(default=20, ge=1, le=50),
) -> WorkflowInputOptionsResponse:
    if system_workflows.is_system(name):
        return WorkflowInputOptionsResponse.model_validate(
            system_workflows.input_options(name, field, q, selected, offset, limit)
        )
    access.require_resource("workflow", name)
    workflow = await authoring.get_workflow(name)
    return WorkflowInputOptionsResponse.model_validate(
        input_options((workflow.get("manifest") or {}).get("inputs", {}), field, q, selected, offset, limit)
    )


@router.patch("/api/workflows/{name}/settings")
@backup_runtime.admitted
async def patch_workflow_settings(
    name: str, payload: WorkflowSettingsPatch = Body(...)
) -> WorkflowSettingsResponse:
    _reject_system_mutation(name)
    fields: dict[str, Any] = {}
    if "chat_list_name" in payload.model_fields_set:
        fields["chat_list_name"] = payload.chat_list_name or ""
    if "disabled" in payload.model_fields_set and payload.disabled is not None:
        fields["disabled"] = bool(payload.disabled)
    if "chat_mode" in payload.model_fields_set:
        if payload.chat_mode not in CHAT_MODES:
            raise HTTPException(status_code=400, detail="chat_mode must be 'same' or 'new'")
        fields["chat_mode"] = payload.chat_mode
    if "self_healing" in payload.model_fields_set and payload.self_healing is not None:
        current_sh = dict(db.workflow_settings(name)["self_healing"])
        validated_sh = await self_healing.validate_patch(payload.self_healing, current_sh)
        if validated_sh:
            fields["self_healing"] = validated_sh
    async with workflow_lock(name):
        # Save intent first. Manual/webhook starts fail closed immediately; the
        # periodic reconciler repairs a lost Temporal reply or backend restart.
        db.set_workflow_settings(name, fields)
        updated = _private_settings(name)
        bus.publish("workflow.settings", {"workflow": name, **fields})
        if "disabled" in fields:
            try:
                await temporal.set_workflow_disabled(name, updated["disabled"])
            except Exception as exc:
                raise HTTPException(
                    503,
                    detail={
                        "message": "Settings saved, but schedule synchronization is pending. "
                        "Temporal may still start scheduled work until synchronization succeeds. "
                        "Retry when Temporal is ready; background recovery will also retry.",
                        "settings": updated,
                        "schedule_sync_pending": True,
                    },
                ) from exc
        return WorkflowSettingsResponse.model_validate(updated)


@router.post(
    "/api/workflows/{name}/deploy",
    response_model=WorkflowDeployResponse,
    response_model_exclude_unset=True,
)
async def deploy_workflow(name: str, payload: WorkflowSource) -> WorkflowDeployResponse:
    """Validate and deploy a complete Python workflow, then reload workers. No approval required."""
    _reject_system_mutation(name)
    return WorkflowDeployResponse.model_validate(
        await deploy(name, payload.code, payload.message, payload.files)
    )


@router.delete(
    "/api/workflows/{name}",
    response_model=WorkflowDeleteResponse,
    response_model_exclude_unset=True,
)
async def delete_workflow(name: str) -> WorkflowDeleteResponse:
    _reject_system_mutation(name)
    async with workflow_lock(name):
        return WorkflowDeleteResponse.model_validate(await _delete_workflow(name))


@backup_runtime.admitted
async def _delete_workflow(name: str) -> dict[str, Any]:
    # Stop Temporal before removing the definition. If Temporal is unavailable,
    # leave the file/settings intact so deletion can be retried safely.
    try:
        for schedule_id in await temporal.workflow_schedule_ids(name):
            await temporal.delete_schedule(name, schedule_id=schedule_id)
    except Exception as exc:  # noqa: BLE001 - do not strand a live schedule by deleting its definition
        raise HTTPException(
            status_code=503,
            detail="Schedule cleanup failed; workflow was not deleted. Retry when Temporal is ready.",
        ) from exc
    result = await authoring.delete_workflow(name)
    db.forget_workflow(name)
    bus.publish("workflow.deleted", {"workflow": name})
    # The authoring service already requested a worker restart and reports it
    # in this result. A second background restart races the worker warming up.
    return result


@router.post(
    "/api/workflows/validate",
    response_model=WorkflowValidateResponse,
    response_model_exclude_unset=True,
)
async def validate_workflow(payload: WorkflowValidateRequest = Body(...)) -> WorkflowValidateResponse:
    report = (
        await authoring.validate(payload.name, payload.code, payload.files)
        if payload.files is not None
        else await authoring.validate(payload.name, payload.code)
    )
    return WorkflowValidateResponse.model_validate(report)


async def _workflow_schedules(name: str) -> list[dict[str, Any]]:
    schedules = []
    for schedule_id in await temporal.workflow_schedule_ids(name):
        try:
            schedules.append(await temporal.schedule(name, schedule_id=schedule_id))
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise
    return schedules


@router.get("/api/workflows/{name}/schedules")
async def list_workflow_schedules(name: str) -> ScheduleListResponse:
    """List saved schedules and their inputs, including any legacy default ID."""
    _reject_system_mutation(name)
    await authoring.get_workflow(name)
    try:
        return ScheduleListResponse(schedules=await _workflow_schedules(name))
    except Exception as exc:
        raise HTTPException(503, "Schedules are unavailable. Retry when Temporal is ready.") from exc


@router.post(
    "/api/workflows/{name}/schedule",
    deprecated=True,
    response_model=ScheduleSaveResponse,
    response_model_exclude_unset=True,
)
async def schedule_workflow(name: str, payload: ScheduleRequest) -> ScheduleSaveResponse:
    """Set the legacy default schedule. Use the schedules collection to add more."""
    return ScheduleSaveResponse.model_validate(await _save_schedule(name, payload))


@router.post(
    "/api/workflows/{name}/schedules",
    response_model=ScheduleSaveResponse,
    response_model_exclude_unset=True,
)
async def create_workflow_schedule(name: str, payload: ScheduleRequest) -> ScheduleSaveResponse:
    """Add an independent schedule to a workflow."""
    result = await _save_schedule(name, payload, schedule_id=new_schedule_id(name))
    return ScheduleSaveResponse.model_validate({**result, "id": result["schedule_id"]})


def _check_schedule_id(name: str, schedule_id: str) -> None:
    if schedule_workflow_name(schedule_id) != name:
        raise HTTPException(404, "Schedule not found")


@router.put(
    "/api/workflows/{name}/schedules/{schedule_id}",
    response_model=ScheduleSaveResponse,
    response_model_exclude_unset=True,
)
async def update_workflow_schedule(
    name: str, schedule_id: str, payload: ScheduleRequest
) -> ScheduleSaveResponse:
    """Change one schedule's recurrence and saved inputs."""
    _check_schedule_id(name, schedule_id)
    result = await _save_schedule(name, payload, schedule_id=schedule_id, update_only=True)
    return ScheduleSaveResponse.model_validate({**result, "id": result["schedule_id"]})


@backup_runtime.admitted
async def _save_schedule(
    name: str, payload: ScheduleRequest, *, schedule_id: str | None = None, update_only: bool = False
) -> dict[str, Any]:
    _reject_system_mutation(name)
    async with workflow_lock(name):
        workflow = await authoring.get_workflow(name)
        manifest = workflow.get("manifest") or {}
        who = access.principal()
        if who is None or who.service or who.role != "admin":
            raise HTTPException(403, "A signed-in administrator is required to save a schedule.")
        validate_inputs(name, manifest.get("inputs"), payload.input, who=who)
        if db.workflow_settings(name)["disabled"]:
            raise HTTPException(409, f"{name} is disabled; enable it before changing its schedules")
        try:
            result = await temporal.set_schedule(
                name,
                temporal_spec(payload),
                payload.input,
                timeout_minutes=manifest.get("timeout_minutes", 30),
                schedule_id=schedule_id,
                update_only=update_only,
                owner_user_id=who.user_id,
            )
        except RPCError as exc:
            if update_only and exc.status == RPCStatusCode.NOT_FOUND:
                raise HTTPException(404, "Schedule not found") from exc
            raise
    bus.publish(
        "workflow.scheduled",
        {"workflow": name, "frequency": payload.frequency, "timezone": payload.timezone},
    )
    return result


@router.delete("/api/workflows/{name}/schedule", deprecated=True)
async def unschedule_workflow(name: str) -> OkResponse:
    """Remove the legacy default schedule only."""
    return await _remove_schedule(name)


@router.delete("/api/workflows/{name}/schedules/{schedule_id}")
async def delete_workflow_schedule(name: str, schedule_id: str) -> OkResponse:
    """Delete only the named schedule, without deleting the workflow or its runs."""
    _check_schedule_id(name, schedule_id)
    return await _remove_schedule(name, schedule_id=schedule_id)


@backup_runtime.admitted
async def _remove_schedule(name: str, *, schedule_id: str | None = None) -> OkResponse:
    _reject_system_mutation(name)
    async with workflow_lock(name):
        await temporal.delete_schedule(name, schedule_id=schedule_id)
    bus.publish("workflow.unscheduled", {"workflow": name})
    return OkResponse()


# --------------------------------------------------------------------- drafts


@router.get("/api/drafts")
async def list_drafts() -> DraftsListResponse:
    return DraftsListResponse(drafts=await authoring.list_drafts())


@router.get("/api/drafts/{name}")
async def get_draft(name: str) -> DraftDetailResponse:
    draft = await authoring.get_draft(name)
    draft["graph"] = definition_graph(draft.get("code", ""), name)
    draft["previous_graph"] = None
    if not draft.get("is_new", False):
        published = next((item for item in await authoring.list_workflows() if item["name"] == name), None)
        if published:
            previous = await authoring.get_workflow(name)
            draft["previous_graph"] = definition_graph(previous.get("code", ""), name)
    return DraftDetailResponse.model_validate(draft)


@router.post("/api/drafts/{name}/approve")
@backup_runtime.admitted
async def approve_draft(name: str) -> DraftPublishResponse:
    _reject_system_mutation(name)
    async with workflow_lock(name):
        draft = await authoring.get_draft(name)
        await require_guarded_schedules(name, draft.get("code", ""))
        published = await authoring.publish(name)
    bus.publish("workflow.published", {"workflow": name})
    published["worker_restart"] = await restart_worker()
    return DraftPublishResponse.model_validate(published)


@router.delete("/api/drafts/{name}")
@backup_runtime.admitted
async def discard_draft(name: str) -> DraftDiscardResponse:
    result = await authoring.discard(name)
    bus.publish("workflow.draft_discarded", {"workflow": name})
    return DraftDiscardResponse.model_validate(result)
