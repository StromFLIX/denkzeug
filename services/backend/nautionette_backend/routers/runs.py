"""Runs, and the triggers that start them."""

from __future__ import annotations

import base64
import json
import math
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from temporalio.service import RPCError, RPCStatusCode

from .. import (
    access,
    backup_runtime,
    local_apps,
    run_statistics,
    runs,
    self_healing,
    system_workflows,
    workflow_chats,
)
from ..clients import temporal
from ..db import db
from ..events import bus
from ..execution_graph import execution_graph
from ..run_payloads import RecordedValue
from ..schemas import (
    LocalAppInstanceResponse,
    OkResponse,
    RunActionResponse,
    RunDetailResponse,
    RunGraphResponse,
    RunHistoryResponse,
    RunListItem,
    RunsListResponse,
    TerminateRunRequest,
    WorkflowRunRequest,
)
from ..security import require_user
from ..workspace_graph import project_workspace
from .internal import internal_run

router = APIRouter()


@router.post("/api/workflows/{name}/run", dependencies=[Depends(require_user)])
async def run_workflow(
    name: str, request: Request, payload: WorkflowRunRequest = Body(default_factory=WorkflowRunRequest)
) -> RunActionResponse:
    result = await runs.start(name, payload.input or {}, trigger="manual")
    request.state.api_run_id = result.get("workflow_id")
    return RunActionResponse.model_validate(result)


@router.get("/api/runs", dependencies=[Depends(require_user)])
async def list_runs(
    workflow: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    cursor: Annotated[str, Query(max_length=256)] = "",
    status: Annotated[str, Query(max_length=32)] = "",
    trigger: Annotated[str, Query(max_length=32)] = "",
    q: Annotated[str, Query(max_length=120)] = "",
    compact: Annotated[
        bool,
        Query(description="Omit run inputs, results and duplicate Temporal rows. Set false for full rows."),
    ] = False,
    include_system: bool | None = None,
) -> RunsListResponse:
    """List runs; MCP defaults to summaries. Use get_run or read_run for a specific run."""
    owner = access.human_id()
    if owner is None:
        raise HTTPException(403, "User account required")
    before = None
    if cursor:
        try:
            value = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
            if (
                not isinstance(value, list)
                or len(value) != 2
                or not isinstance(value[0], (int, float))
                or not math.isfinite(value[0])
                or not isinstance(value[1], str)
                or len(value[1]) > 128
            ):
                raise ValueError
            before = (value[0], value[1])
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, "Invalid run cursor") from exc
    show_system = system_workflows.show_enabled() if include_system is None else include_system
    exclude = () if workflow or show_system else system_workflows.names()
    local = db.list_runs(
        workflow,
        limit + 1,
        owner_user_id=owner,
        before=before,
        status=status,
        trigger=trigger,
        search=q,
        exclude_workflows=exclude,
        include_payloads=not compact,
    )
    more = len(local) > limit
    local = local[:limit]
    next_cursor = ""
    if more and local:
        next_cursor = (
            base64.urlsafe_b64encode(json.dumps([local[-1]["created_at"], local[-1]["id"]]).encode())
            .decode()
            .rstrip("=")
        )
    if compact:
        # Persisted states are also used for filters. Do not overlay a different
        # status from Temporal after filtering, or fetch histories per table row.
        return RunsListResponse(
            runs=[
                RunListItem.model_validate(
                    {
                        **{key: value for key, value in row.items() if key != "id"},
                        "system": system_workflows.is_system(row["workflow"]),
                    }
                )
                for row in local
            ],
            next_cursor=next_cursor,
            temporal=[],
        )
    try:
        remote = await temporal.recent(50)
    except Exception:  # noqa: BLE001
        remote = []
    owned = {row["workflow_id"] for row in local}
    remote = [item for item in remote if item["workflow_id"] in owned]
    by_id = {item["workflow_id"]: item for item in remote}
    for run in local:
        run["system"] = system_workflows.is_system(run["workflow"])
        live = by_id.get(run["workflow_id"])
        if live:
            run["status"] = live["status"].lower()
            run["start_time"] = live["start_time"]
            run["close_time"] = live["close_time"]
    return RunsListResponse(
        runs=[RunListItem.model_validate(run) for run in local],
        temporal=remote,
        next_cursor=next_cursor,
    )


@router.get(
    "/api/runs/{workflow_id}",
    dependencies=[Depends(require_user)],
    response_model=RunDetailResponse,
    response_model_exclude_unset=True,
)
async def get_run(workflow_id: str) -> RunDetailResponse:
    row, info = await runs.describe_run(workflow_id)
    owner = access.human_id()
    view = local_apps.workflow_view(workflow_id, owner) if row and owner else {}
    is_system = bool(row and system_workflows.is_system(row["workflow"]))
    sh_view = self_healing.for_run(workflow_id, viewer_user_id=owner)
    chat_id = workflow_chats.parent(workflow_id) if row and row.get("owner_user_id") == owner else None
    if info is None:
        return RunDetailResponse.model_validate(
            {
                **view,
                "chat_id": chat_id,
                "run": row,
                "system": is_system,
                "temporal": None,
                "history_status": "expired",
                "note": runs.HISTORY_EXPIRED_NOTE,
                "statistics": run_statistics.statistics(workflow_id, row),
                **({"self_healing": sh_view} if sh_view else {}),
            }
        )
    if info["status"] == "COMPLETED" and (not row or row.get("result") is None):
        try:
            info["result"] = await temporal.result(workflow_id, timeout=10)
        except Exception:  # noqa: BLE001
            info["result"] = None
    delivery = db.one(
        "SELECT d.state,d.chat_id FROM run_deliveries d JOIN runs r ON r.id=d.run_id WHERE r.workflow_id=?",
        (workflow_id,),
    )
    if delivery and delivery["chat_id"]:
        chat = db.one("SELECT owner_user_id FROM chats WHERE id=?", (delivery["chat_id"],))
        if not chat or chat["owner_user_id"] != access.human_id():
            delivery["chat_id"] = None
    return RunDetailResponse.model_validate(
        {
            **view,
            "chat_id": chat_id,
            "run": row,
            "system": is_system,
            "temporal": info,
            "delivery": delivery,
            "statistics": run_statistics.statistics(workflow_id, row),
            **({"self_healing": sh_view} if sh_view else {}),
        }
    )


@router.get(
    "/api/runs/{workflow_id}/app",
    dependencies=[Depends(require_user)],
    response_model=LocalAppInstanceResponse,
    response_model_exclude_unset=True,
)
def get_run_app(workflow_id: str) -> LocalAppInstanceResponse:
    return LocalAppInstanceResponse.model_validate(local_apps.get_workflow_instance(workflow_id))


@router.get(
    "/api/runs/{workflow_id}/graph",
    dependencies=[Depends(require_user)],
    response_model=RunGraphResponse,
    response_model_exclude_unset=True,
)
async def get_run_graph(
    workflow_id: str,
    compact: Annotated[
        bool,
        Query(
            description="Keep graph structure and statuses without payloads. Set false for the full graph."
        ),
    ] = False,
    inspection: Annotated[bool, Query(include_in_schema=False)] = False,
) -> RunGraphResponse:
    """Read a run's graph. The workspace uses an envelope without recorded payloads."""
    row, info = await runs.describe_run(workflow_id)
    observed_at = datetime.now(UTC).isoformat()
    history, history_status = await runs.retained_history(
        workflow_id, info, limit=2001, inspection=inspection
    )
    if info is None:
        if row is None:
            raise HTTPException(404, f"Run {workflow_id!r} not found")
        saved = runs.digest(row)
        info = {
            "workflow_id": workflow_id,
            "run_id": row.get("run_id"),
            "workflow_type": row["workflow"],
            "status": saved["status"],
            "start_time": saved["started"],
            "close_time": None,
        }
    graph = execution_graph(info, history[:2000], truncated=len(history) > 2000)
    graph["history_status"] = history_status
    if inspection:
        project_workspace(history[:2000], graph)
        graph["observed_at"] = observed_at
        for node in graph["nodes"]:
            for field in ("input", "result", "details", "error", "reason"):
                node.pop(field, None)
    if history_status == "expired":
        graph["warnings"] = [runs.HISTORY_EXPIRED_NOTE]
        if row and not compact and not inspection:
            graph["nodes"][0].update(input=row["input"], result=row["result"])
    if compact:
        fields = {
            "id",
            "kind",
            "label",
            "status",
            "event_id",
            "started_at",
            "finished_at",
            "workflow_id",
            "error",
            "attempt",
        }
        graph["nodes"] = [{key: node[key] for key in fields if key in node} for node in graph["nodes"]]
    return RunGraphResponse.model_validate(graph)


@router.get(
    "/api/runs/{workflow_id}/steps/{step_id}", dependencies=[Depends(require_user)], include_in_schema=False
)
async def get_run_step(
    workflow_id: str,
    step_id: str,
    run_id: Annotated[str, Query(min_length=1, max_length=80)],
) -> dict[str, RecordedValue]:
    """Load one invocation's recorded values within the selected run segment."""
    suffix = step_id.removeprefix("event-")
    if step_id not in {"workflow", "outcome"} and not (
        step_id.startswith("event-") and 0 < len(suffix) <= 19 and suffix.isascii() and suffix.isdecimal()
    ):
        raise HTTPException(404, "Execution step not found")
    _, info = await runs.describe_run(workflow_id)
    if info is None:
        raise HTTPException(410, runs.HISTORY_EXPIRED_NOTE)
    if run_id != info.get("run_id"):
        raise HTTPException(409, "The active execution segment changed. Reopen the run to inspect its steps.")
    try:
        detail = await temporal.inspect_step(workflow_id, run_id, step_id)
    except RPCError as exc:
        if exc.status == RPCStatusCode.NOT_FOUND:
            raise HTTPException(410, runs.HISTORY_EXPIRED_NOTE) from exc
        raise HTTPException(503, "Temporal is unavailable. Please retry.") from exc
    if detail is None:
        raise HTTPException(404, "Execution step not found")
    return detail


@router.get("/api/runs/{workflow_id}/history", dependencies=[Depends(require_user)])
async def read_run(
    workflow_id: str,
    limit: int = Query(default=200, ge=1, le=2000),
    compact: Annotated[
        bool,
        Query(description="Keep status and failures. Set false for recorded inputs and outputs."),
    ] = False,
) -> RunHistoryResponse:
    """Inspect workflow history. Set compact=false for activity inputs and results."""
    return RunHistoryResponse.model_validate(await internal_run(workflow_id, limit, compact))


@router.post("/api/runs/{workflow_id}/cancel", dependencies=[Depends(require_user)])
@backup_runtime.admitted
async def cancel_run(workflow_id: str) -> OkResponse:
    await temporal.cancel(workflow_id)
    return OkResponse()


@router.post("/api/runs/{workflow_id}/terminate", dependencies=[Depends(require_user)])
@backup_runtime.admitted
async def terminate_run(
    workflow_id: str, payload: TerminateRunRequest = Body(default_factory=TerminateRunRequest)
) -> OkResponse:
    """For a run that cannot be asked nicely, because its worker cannot load it."""
    await temporal.terminate(workflow_id, payload.reason or "terminated from the app")
    row = runs.stored_run(workflow_id)
    if row:
        await runs.complete_run(
            row["workflow"],
            workflow_id,
            "terminated",
            {"summary": payload.reason or "Terminated from the app."},
        )
    bus.publish("run.terminated", {"workflow_id": workflow_id})
    return OkResponse()


async def _get_trigger_input(name: str, request: Request) -> dict[str, Any]:
    if len(request.scope.get("query_string", b"")) > 16384:
        raise HTTPException(413, "Workflow trigger query is too large")
    parameters = request.query_params
    if any(len(parameters.getlist(key)) != 1 for key in parameters):
        raise HTTPException(422, "Workflow trigger parameters must not be repeated")
    if "input" in parameters:
        if set(parameters) - {"token", "input"}:
            raise HTTPException(422, "Use either JSON input or individual query fields, not both")
        try:
            payload = json.loads(parameters["input"])
        except ValueError as error:
            raise HTTPException(422, "Workflow trigger input must be a JSON object") from error
        if not isinstance(payload, dict):
            raise HTTPException(422, "Workflow trigger input must be a JSON object")
        return payload
    # Compatibility with integrations that can only send individual URL fields.
    # Preserve string values; decode JSON for explicitly non-string schema types.
    payload = {key: value for key, value in parameters.items() if key != "token"}
    if payload:
        from ..clients import authoring

        definition = await authoring.get_workflow(name)
        properties = ((definition.get("manifest") or {}).get("inputs") or {}).get("properties", {})
        for key, value in list(payload.items()):
            expected = properties.get(key, {}).get("type")
            types = expected if isinstance(expected, list) else [expected]
            if "string" in types or not any(types):
                continue
            try:
                payload[key] = json.loads(value)
            except ValueError:
                pass  # The existing manifest validator returns the field error.
    return payload


@router.get("/api/triggers/{name}", dependencies=[Depends(require_user)])
@router.post("/api/triggers/{name}", dependencies=[Depends(require_user)])
async def trigger(name: str, request: Request, token: str | None = Query(default=None)) -> RunActionResponse:
    """Scoped integration triggers. GET requires an explicit API/workflow token, never just cookies."""
    if system_workflows.is_system(name):
        raise HTTPException(403, "System workflows cannot be triggered via webhooks.")
    access.require_execution()
    if request.method == "GET":
        payload = await _get_trigger_input(name, request)
        result = await runs.start(name, payload, trigger="webhook")
        request.state.api_run_id = result.get("workflow_id")
        return RunActionResponse.model_validate(result)
    try:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 1048576:
                raise HTTPException(413, "Workflow webhook payload is too large")
            body.extend(chunk)
        payload = json.loads(body) if body else {}
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(422, "Workflow webhook body must be valid JSON") from exc
    if not isinstance(payload, dict):
        payload = {"payload": payload}
    result = await runs.start(name, payload, trigger="webhook")
    request.state.api_run_id = result.get("workflow_id")
    return RunActionResponse.model_validate(result)
