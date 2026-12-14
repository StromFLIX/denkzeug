"""What the other services are allowed to ask this one for."""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException
from nautionette.ids import new_id
from pydantic import BaseModel, Field

from .. import backup_runtime, provenance, run_statistics, runs, workflow_agents, workflow_chats
from ..agent import agent_job, call_agent
from ..agent.runner import AgentCallResult
from ..clients import temporal
from ..db import db
from ..deployment import WorkflowSource, deploy
from ..events import bus
from ..gateway_config import attempt
from ..runtime import remember_agent_result, runtime
from ..schemas import WorkflowDeleteResponse
from ..security import require_internal
from ..workflow_admission import verify
from .workflows import delete_workflow

router = APIRouter(dependencies=[Depends(require_internal)])
log = logging.getLogger(__name__)


class WorkflowInputAdmission(BaseModel):
    workflow_id: str = Field(min_length=1, max_length=255)
    run_id: str = Field(min_length=1, max_length=80)
    workflow: str = Field(min_length=1, max_length=100)
    references: dict[str, Literal["agent", "chat"]]


@router.post("/internal/runs/authorize-inputs", include_in_schema=False)
@backup_runtime.workflow_callback
async def authorize_workflow_inputs(payload: WorkflowInputAdmission) -> dict[str, bool]:
    await verify(payload.workflow_id, payload.run_id, payload.workflow, dict(payload.references))
    return {"ok": True}


@router.post("/internal/agent/call")
async def internal_agent_call(payload: dict[str, Any] = Body(...)) -> AgentCallResult:
    """Activity mode. The worker asks, the backend runs one container, one object comes back."""
    with backup_runtime.lease(continuation=bool(payload.get("source"))):
        return await _internal_agent_call(payload)


async def _internal_agent_call(payload: dict[str, Any]) -> AgentCallResult:
    model = runtime("default_model")
    if not model:
        raise HTTPException(
            409, "Set a default model in Settings → Agents & models before running this activity."
        )
    job = agent_job(
        prompt=payload.get("prompt", ""),
        mode="activity",
        system_prompt=payload.get("system_prompt"),
        history=payload.get("history") or [],
        output_schema=payload.get("output_schema"),
        agent_set=payload.get("agent_set") or runtime("default_agent_set"),
        model=model,
        tools=runtime("default_tools"),
        run_id=payload.get("run_id", ""),
        timeout_seconds=int(payload.get("timeout_seconds") or 900),
    )
    if payload.get("source"):
        job["origin"] = await provenance.workflow_call(payload["source"])
        job["run_id"] = job["origin"]["workflow_id"]
        await runs.prepare_call_chat(job["origin"])
        job["prompt"] = provenance.context(job["origin"]) + job["prompt"]
    bus.publish("agent.activity", {"run_id": job["run_id"], "agent_set": job["agent_set"]})
    call_id = new_id("call")
    accounting = run_statistics.AgentStatistics()

    def save(status: str = "running") -> None:
        try:
            run_statistics.record_call(
                job["run_id"],
                call_id,
                "agent",
                job["agent_set"],
                status,
                model=job["model"],
                statistics=accounting.snapshot(),
            )
        except Exception:  # noqa: BLE001 - statistics must never replay an agent's side effects
            log.warning("Could not record agent statistics for run %s", job["run_id"])

    def observe(event: dict[str, Any]) -> None:
        if accounting.observe(event):
            save()

    save()

    def show_card(state: str) -> None:
        if not job["run_id"]:
            return
        try:
            workflow_chats.card(
                job["run_id"],
                {
                    "id": call_id,
                    "kind": "agent",
                    "state": state,
                    "name": job["agent_set"],
                    "agent_id": None,
                    "chat_id": None,
                    "summary": "Runs without a separate agent chat.",
                },
            )
        except Exception:  # noqa: BLE001 - progress recording must not replay the activity
            log.warning("Could not record chat progress for run %s", job["run_id"])

    if payload.get("source"):
        show_card("Running")
    status = "interrupted"
    try:
        result = await call_agent(job, on_event=observe)
        status = "completed" if result.get("ok") else "failed"
        remember_agent_result(bool(result.get("ok")))
        return result
    finally:
        save(status)
        if payload.get("source"):
            show_card(status.capitalize())


class WorkflowCaller(BaseModel):
    workflow: str = Field(pattern=r"^[a-z][a-z0-9_]{0,127}$")
    workflow_id: str = Field(min_length=1, max_length=512)
    run_id: str = Field(min_length=1, max_length=128)
    activity_id: str = Field(min_length=1, max_length=128)


class ProfileAgentTask(BaseModel):
    source: WorkflowCaller | None = None
    agent_id: str = Field(min_length=1, max_length=64)
    prompt: str = Field(min_length=1, max_length=100000)
    validate_only: bool = False
    recall_turn_id: str | None = Field(default=None, pattern=r"^workflow-agent-[a-f0-9]{64}$")


@router.post("/internal/agent/tasks/{key}")
@backup_runtime.workflow_callback
async def start_profile_agent_task(key: str, payload: ProfileAgentTask) -> dict[str, Any]:
    """Idempotently admit a saved-profile task through the normal chat pipeline."""
    return await workflow_agents.start(
        key,
        payload.agent_id,
        payload.prompt,
        validate_only=payload.validate_only,
        source=payload.source.model_dump() if payload.source else None,
        recall_turn_id=payload.recall_turn_id,
    )


@router.get("/internal/agent/tasks/{key}")
async def profile_agent_task_status(key: str) -> dict[str, Any]:
    return workflow_agents.status(key)


@router.delete("/internal/agent/tasks/{key}")
@backup_runtime.workflow_callback
async def stop_profile_agent_task(key: str) -> dict[str, Any]:
    return await workflow_agents.stop(key)


class McpCallObservation(BaseModel):
    call_id: str = Field(min_length=1, max_length=512)
    tool: str = Field(min_length=1, max_length=512)
    status: Literal["running", "completed", "failed", "interrupted"]


@router.post("/internal/runs/{workflow_id}/mcp-calls")
@backup_runtime.workflow_callback
async def record_mcp_call(workflow_id: str, payload: McpCallObservation) -> dict[str, bool]:
    """Idempotent observations only; never persist tool arguments or results."""
    run_statistics.record_call(
        workflow_id,
        f"mcp:{payload.call_id}",
        "mcp",
        payload.tool,
        payload.status,
    )
    # The visible Statistics tab polls; broadcasting every start/end would
    # trigger a Temporal describe per tool in every connected run view.
    return {"ok": True}


@router.post("/internal/events")
async def internal_event(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    if payload.get("kind") == "workflow.progress" and payload.get("scope") == "workflow":
        with backup_runtime.lease(continuation=True):
            data = payload.get("payload")
            markdown = data.get("markdown") if isinstance(data, dict) else None
            source = payload.get("source")
            if not isinstance(markdown, str) or not markdown.strip() or len(markdown) > 16_000:
                raise HTTPException(422, "Workflow progress needs 1–16000 characters of markdown")
            if not isinstance(source, dict):
                raise HTTPException(422, "Workflow progress needs worker execution provenance")
            origin = await provenance.workflow_call(source)
            if await runs.prepare_call_chat(origin):
                workflow_chats.progress(origin["workflow_id"], origin["run_id"], markdown)
        return {"ok": True}
    bus.publish(
        payload.get("kind", "worker.event"),
        payload.get("payload") or {},
        scope=payload.get("scope", "worker"),
    )
    return {"ok": True}


@router.post("/internal/worker/restart")
async def internal_worker_restart() -> dict[str, Any]:
    return await runs.restart_worker()


@router.post("/internal/workflows/{name}/deploy")
async def internal_deploy_workflow(name: str, payload: WorkflowSource) -> dict[str, Any]:
    return await deploy(name, payload.code, payload.message, payload.files)


@router.post(
    "/internal/workflows/{name}/delete",
    response_model=WorkflowDeleteResponse,
    response_model_exclude_unset=True,
)
async def internal_delete_workflow(name: str) -> WorkflowDeleteResponse:
    """Use the same schedule/settings/worker cleanup as deletion from the app."""
    return await delete_workflow(name)


@router.post("/internal/workflows/{name}/run")
async def internal_run_workflow(name: str, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
    return await runs.start(name, payload.get("input") or {}, trigger="agent")


@router.get("/internal/runs")
async def internal_runs(workflow: str | None = None, limit: int = 20) -> dict[str, Any]:
    """The run history an authoring agent reads before it changes anything."""
    live = {item["workflow_id"]: item for item in await attempt(temporal.recent(50), [])}
    rows = db.list_runs(workflow, limit=max(1, min(limit, 100)))
    return {"runs": [runs.digest(row, live.get(row["workflow_id"])) for row in rows]}


@router.get("/internal/runs/{workflow_id}")
async def internal_run(workflow_id: str, limit: int = 200, compact: bool = False) -> dict[str, Any]:
    row, info = await runs.describe_run(workflow_id)
    events, history_status = await runs.retained_history(workflow_id, info, max(1, min(limit, 2000)))
    detail = {
        **runs.digest(row, info),
        "input": (row or {}).get("input") or {},
        "result": (row or {}).get("result"),
        "events": events,
        "history_status": history_status,
        "statistics": run_statistics.statistics(workflow_id, row),
    }
    if info and info.get("status") == "COMPLETED" and detail["result"] is None:
        detail["result"] = await attempt(temporal.result(workflow_id, timeout=5), None)
    if compact:
        result = detail.pop("result")
        detail.pop("input")
        detail["has_result"] = result is not None
        summary = result.get("summary") if isinstance(result, dict) else result
        if isinstance(summary, str):
            detail["result_summary"] = summary if len(summary) <= 500 else summary[:499] + "…"
        detail["events"] = [
            {key: value for key, value in event.items() if key not in {"input", "result"}} for event in events
        ]
    if history_status == "expired":
        detail["note"] = runs.HISTORY_EXPIRED_NOTE
    elif not events:
        # An empty timeline is not the same as an expired or unavailable run.
        detail["note"] = "Temporal has no history events for this run yet."
    return detail
