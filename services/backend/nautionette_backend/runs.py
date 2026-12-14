"""Starting a run, following it, and delivering what it produced.

A run that finishes lands in a chat, so its output can be talked to rather than
sat in a table nobody opens.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from functools import partial
from typing import Any

from fastapi import HTTPException
from nautionette.ids import new_workflow_run_id
from nautionette.telemetry import scoped_context
from nautionette.workflow_authority import ADMISSION_DENIED, resource_fields
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.service import RPCError, RPCStatusCode

from . import access, backup_runtime, provenance, run_delivery, self_healing, system_workflows, workflow_chats
from .background import run_blocking, spawn
from .backup_write_fence import UNAVAILABLE, wait_to_write, write
from .clients import authoring, broker, temporal
from .clients.temporal_server import ScheduledExecutionInfo, TemporalExecutionDescription
from .db import db
from .events import bus
from .runtime import runtime
from .schedules import schedule_workflow_name
from .workflow_admission import active_owner
from .workflow_control import workflow_lock

# Temporal ends a run at its own execution timeout, so watching only has to
# outlast the longest a manifest may ask for (24 hours) before giving up.
WATCH_CEILING_SECONDS = 25 * 60 * 60
POLL_FLOOR_SECONDS = 5.0
POLL_CEILING_SECONDS = 60.0
RECONCILE_SECONDS = 60.0
SCHEDULE_DISCOVERY_SECONDS = 5.0
SCHEDULE_DISCOVERY_LOOKBACK_SECONDS = 300.0
log = logging.getLogger(__name__)
_watchers: dict[str, asyncio.Task[Any]] = {}


def follow(name: str, workflow_id: str) -> None:
    """Manual starts, discovery and restart recovery share one watcher."""
    previous = _watchers.get(workflow_id)
    if previous is not None and not previous.done():
        return
    task = spawn(watch(name, workflow_id), name=f"watch-{workflow_id}")
    _watchers[workflow_id] = task

    def finished(done: asyncio.Task[Any]) -> None:
        if _watchers.get(workflow_id) is done:
            _watchers.pop(workflow_id, None)

    task.add_done_callback(finished)


@backup_runtime.workflow_callback
async def discover_scheduled_runs(*, started_since: float | None = None) -> None:
    async for execution in temporal.scheduled_executions(started_since=started_since):
        try:
            await _discover_scheduled_run(execution)
        except Exception:  # noqa: BLE001 - retry this run next pass; do not block the others
            log.exception("Could not recover scheduled run %s", execution["workflow_id"])


async def _discover_scheduled_run(execution: ScheduledExecutionInfo) -> None:
    name, workflow_id = execution["workflow_type"], execution["workflow_id"]
    # The fast scan, full recovery, and worker attribution can see the same start.
    async with workflow_lock(name):
        row = db.one("SELECT status FROM runs WHERE workflow_id=?", (workflow_id,))
        if row is None:
            start = await temporal.execution_start(workflow_id, execution["run_id"])
            owner = active_owner(start["owner_user_id"])
            row = db.record_run(
                name,
                workflow_id,
                execution["run_id"],
                "schedule",
                start["input"],
                created_at=execution["start_time"],
                owner_user_id=owner.user_id if owner else None,
            )
            bus.publish("run.started", {"workflow": name, "workflow_id": workflow_id, "trigger": "schedule"})
        if row["status"] != "running":
            return
        if (
            execution["status"] == "RUNNING"
            and not system_workflows.is_system(name)
            and not workflow_chats.parent(workflow_id)
        ):
            title = name
            with contextlib.suppress(Exception):
                title = (await authoring.get_workflow(name)).get("title") or name
            workflow_chats.ensure(workflow_id, title=title)
        follow(name, workflow_id)


async def poll_scheduled_runs() -> None:
    # An overlapping time window tolerates eventual consistency without keeping
    # a cursor or rescanning the entire retention window every five seconds.
    while True:
        try:
            if not backup_runtime.blocked(continuation=True):
                with write():
                    await discover_scheduled_runs(
                        started_since=time.time() - SCHEDULE_DISCOVERY_LOOKBACK_SECONDS
                    )
        except UNAVAILABLE:
            pass
        except Exception:  # noqa: BLE001 - the next poll or full recovery will retry
            log.exception("Recent scheduled-run discovery failed")
        await asyncio.sleep(SCHEDULE_DISCOVERY_SECONDS)


async def prepare_call_chat(origin: dict[str, Any]) -> str | None:
    """An activity can enter before the scheduled-execution visibility scan."""
    workflow_id, name = origin["workflow_id"], origin["workflow"]
    if system_workflows.is_system(name):
        return None
    if parent := workflow_chats.parent(workflow_id):
        return parent
    async with workflow_lock(name):
        row = stored_run(workflow_id)
        if row is None and origin["trigger"] == "schedule":
            start = await temporal.execution_start(workflow_id, origin["run_id"])
            owner = active_owner(start["owner_user_id"])
            row = db.record_run(
                name,
                workflow_id,
                origin["run_id"],
                "schedule",
                start["input"],
                owner_user_id=owner.user_id if owner else None,
            )
            bus.publish("run.started", {"workflow": name, "workflow_id": workflow_id, "trigger": "schedule"})
        if row is None or row["status"] != "running":
            return None
        title = name
        with contextlib.suppress(Exception):
            title = (await authoring.get_workflow(name)).get("title") or name
        follow(name, workflow_id)
        return workflow_chats.ensure(workflow_id, title=title)


@backup_runtime.admitted
async def reconcile_schedule_timeouts() -> None:
    schedules = await temporal.schedules()
    if not schedules:
        return
    # Only a successful authoritative inventory proves a workflow was deleted.
    # Never remove schedules based on a transient get_workflow failure.
    deployed = {item["name"] for item in await authoring.list_workflows()}
    for schedule in schedules:
        schedule_id = schedule["id"]
        name = schedule_workflow_name(schedule_id)
        if name is None:
            continue  # Do not touch schedules outside the app's naming convention.
        try:
            async with workflow_lock(name):
                if name not in deployed:
                    await temporal.delete_schedule(name, schedule_id=schedule_id)
                    bus.publish("workflow.unscheduled", {"workflow": name, "reason": "workflow deleted"})
                    continue
                # State synchronization does not depend on importing/validating
                # workflow source: a broken definition must still be stoppable.
                await temporal.set_schedule_disabled(schedule_id, db.workflow_settings(name)["disabled"])
                workflow = await authoring.get_workflow(name)
                timeout = (workflow.get("manifest") or {}).get("timeout_minutes", 30)
                await temporal.ensure_schedule_timeout(name, timeout, schedule_id=schedule_id)
        except Exception:  # noqa: BLE001 - unavailable services can retry on the next pass
            log.exception("Could not reconcile schedule for %s", name)


async def reconcile_schedules() -> None:
    """Temporal fires schedules itself, even while this backend is offline."""
    while True:
        for operation in (
            reconcile_schedule_timeouts,
            temporal.ensure_retention,
            discover_scheduled_runs,
        ):
            try:
                if backup_runtime.blocked():
                    break
                with write():
                    await operation()
            except UNAVAILABLE:
                break
            except Exception:  # noqa: BLE001 - startup/outages must not kill the recovery loop
                log.exception("Schedule reconciliation failed: %s", operation.__name__)
        await asyncio.sleep(RECONCILE_SECONDS)


@backup_runtime.admitted
async def restart_worker() -> dict[str, Any]:
    try:
        result = await broker.restart_worker()
        bus.publish("worker.restarted", result)
        return {"ok": True, **result}
    except Exception as exc:  # noqa: BLE001 - a failed restart must be visible, not fatal
        bus.publish("worker.restart_failed", {"error": str(exc)[:200]})
        return {"ok": False, "error": str(exc)[:200]}


@backup_runtime.admitted
async def start(
    name: str,
    payload: dict[str, Any],
    trigger: str,
    *,
    owner_user_id: str | None = None,
    retry_of: str | None = None,
) -> dict[str, Any]:
    if system_workflows.is_system(name):
        return await system_workflows.start(name, payload, trigger)
    async with workflow_lock(name):
        return await _start(name, payload, trigger, owner_user_id=owner_user_id, retry_of=retry_of)


async def _start(
    name: str,
    payload: dict[str, Any],
    trigger: str,
    *,
    owner_user_id: str | None = None,
    retry_of: str | None = None,
) -> dict[str, Any]:
    access.require_execution()
    if db.workflow_settings(name)["disabled"]:
        raise HTTPException(status_code=409, detail=f"{name} is disabled")
    workflow = await authoring.get_workflow(name)
    manifest = workflow.get("manifest") or {}
    from .workflow_inputs import validate_inputs

    schema = manifest.get("inputs")
    who = access.principal()
    if retry_of and resource_fields(schema):
        # A background retry may never borrow the healer's or service's identity.
        who = active_owner(owner_user_id)
        if who is None or not access.allowed("workflow", name, who):
            raise HTTPException(403, "The original run owner no longer has workflow access.")
    validate_inputs(name, schema, payload, who=who)
    guarded_owner_id = who.user_id if resource_fields(schema) and who else None
    workflow_id = new_workflow_run_id(name)
    started = await temporal.start(
        name,
        workflow_id,
        payload,
        timeout_minutes=manifest.get("timeout_minutes", 30),
        owner_user_id=guarded_owner_id,
    )
    row = db.record_run(
        name,
        started["workflow_id"],
        started.get("run_id"),
        trigger,
        payload,
        owner_user_id=guarded_owner_id or owner_user_id,
    )
    bus.publish("run.started", {"workflow": name, "workflow_id": workflow_id, "trigger": trigger})
    chat_id = None
    if row["status"] == "running":
        follow(name, workflow_id)
        try:
            chat_id = workflow_chats.ensure(
                workflow_id, title=workflow.get("title") or name, retry_of=retry_of
            )
        except Exception:  # noqa: BLE001 - Temporal accepted the start; never ask the caller to retry it
            log.exception("Could not initialize workflow chat for %s", workflow_id)
    return {"workflow": name, **started, "trigger": trigger, **({"chat_id": chat_id} if chat_id else {})}


def render_result(result: Any) -> str:
    """Prose stays prose; anything shaped arrives as JSON you can read and quote."""
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if isinstance(result, dict) and len(result) == 1:
        only = next(iter(result.values()))
        if isinstance(only, str):
            return only
    return f"```json\n{json.dumps(result, indent=2, ensure_ascii=False)}\n```"


def input_authorization_failed(error: WorkflowFailureError) -> bool:
    cause = error.cause
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        if isinstance(cause, ApplicationError) and cause.type == ADMISSION_DENIED:
            return True
        seen.add(id(cause))
        cause = getattr(cause, "cause", None)
    return False


def failure_summary(error: WorkflowFailureError) -> str:
    """Keep an authored summary, or explain the cause chain without dumping payloads/stacks."""
    cause = error.cause
    messages: list[str] = []
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, ApplicationError):
            for detail in cause.details:
                if isinstance(detail, dict):
                    summary = detail.get("summary")
                    if isinstance(summary, str) and summary.strip():
                        return summary
        message = getattr(cause, "message", None) or str(cause)
        if message and message not in messages:
            messages.append(message)
        cause = getattr(cause, "cause", None)
    return "\n\nCaused by: ".join(messages)


def should_deliver(status: str, result: Any, *, workflow: str | None = None) -> bool:
    """Silence is explicit, successful-only, and never removes the run history."""
    if workflow and system_workflows.is_system(workflow):
        return False
    if status != "completed":
        return True
    if result is None or result == "":
        return False
    return not (isinstance(result, dict) and result.get("notify") is False)


async def deliver_to_chat(name: str, workflow_id: str, status: str, result: Any) -> None:
    # Check before creating a chat or touching its timestamp/context.
    if not should_deliver(status, result, workflow=name):
        return
    workflow_title = name
    # A deleted workflow still deserves to deliver its last result.
    with contextlib.suppress(Exception):
        workflow_title = (await authoring.get_workflow(name)).get("title") or name

    body = (
        result["summary"]
        if status == "completed"
        and isinstance(result, dict)
        and "ui" in result
        and isinstance(result.get("summary"), str)
        else render_result(result)
    )
    if status != "completed":
        if isinstance(result, dict) and result.get("failure_type") == ADMISSION_DENIED:
            body = str(result.get("summary") or "")
        body = (
            f"**Run {status.replace('_', ' ')}**\n\n"
            + (body or "Failure details could not be retrieved. Open this run's history for diagnostics.")
            + f"\n\nRun ID: `{workflow_id}`"
        )
    recorded = db.one("SELECT trigger, run_id FROM runs WHERE workflow_id = ?", (workflow_id,)) or {}
    chat_id = run_delivery.commit(
        name,
        workflow_id,
        body,
        {
            "run": {"workflow": name, "workflow_id": workflow_id, "status": status},
            "origin": provenance.workflow_origin(
                name,
                workflow_id,
                relation="result",
                trigger=recorded.get("trigger", "unknown"),
                run_id=recorded.get("run_id"),
                status=status,
            ),
        },
        title=workflow_title,
        agent_set=runtime("default_agent_set"),
        model=runtime("default_model"),
    )
    if chat_id:
        bus.publish("chat.answered", {"chat_id": chat_id, "ok": status == "completed"})


async def reconcile_deliveries() -> None:
    """Independent recovery: slow Temporal/schedule discovery cannot delay results."""
    while True:
        try:
            if not backup_runtime.blocked(continuation=True):
                with write():
                    await retry_deliveries()
        except UNAVAILABLE:
            pass
        except Exception:  # noqa: BLE001 - a DB outage must not kill recovery permanently
            log.warning("Workflow result outbox recovery will retry")
        await asyncio.sleep(5)


@backup_runtime.workflow_callback
async def retry_deliveries() -> None:
    """Drain the durable outbox independently of Temporal availability."""
    for row in run_delivery.pending():
        await try_delivery(
            row["workflow"],
            row["workflow_id"],
            row["status"],
            json.loads(row["result"]) if row["result"] is not None else None,
        )


async def try_delivery(name: str, workflow_id: str, status: str, result: Any) -> None:
    try:
        await deliver_to_chat(name, workflow_id, status, result)
    except Exception:  # noqa: BLE001 - preserve the pending obligation for background/restart recovery
        run_delivery.failed(workflow_id)
        log.warning("Workflow result delivery pending: %s", workflow_id)


@backup_runtime.workflow_callback
async def complete_run(name: str, workflow_id: str, status: str, result: Any) -> None:
    await run_blocking(
        partial(
            run_delivery.finish,
            workflow_id,
            status,
            result,
            notify=should_deliver(status, result, workflow=name),
        )
    )
    sealed = stored_run(workflow_id)
    if sealed is None:
        return
    # Admit repair before delivering the failed attempt so the chat doesn't flip
    # to a terminal failure while automatic recovery is already about to run.
    if not (isinstance(sealed["result"], dict) and sealed["result"].get("failure_type") == ADMISSION_DENIED):
        self_healing.maybe_trigger(name, workflow_id, sealed["status"])
    # Concurrent completion/termination observers share the first sealed result.
    await try_delivery(name, workflow_id, sealed["status"], sealed["result"])
    bus.publish(
        "run.finished", {"workflow": name, "workflow_id": workflow_id, "status": sealed["status"].upper()}
    )
    workflow_chats.status_changed(workflow_id)


async def watch(name: str, workflow_id: str) -> None:
    run_row = db.one("SELECT owner_user_id FROM runs WHERE workflow_id = ?", (workflow_id,)) or {}
    with scoped_context(run_id=workflow_id, user_id=run_row.get("owner_user_id")):
        await _watch_run(name, workflow_id)


async def _watch_run(name: str, workflow_id: str) -> None:
    """Follow a run so the UI sees an end state without polling Temporal."""
    deadline = time.monotonic() + WATCH_CEILING_SECONDS
    delay = POLL_FLOOR_SECONDS
    while time.monotonic() < deadline:
        await asyncio.sleep(delay)
        delay = min(delay * 1.5, POLL_CEILING_SECONDS)
        try:
            info = await temporal.describe(workflow_id)
        except Exception:  # noqa: BLE001, S112 - a describe that fails is just a slow answer
            continue
        if info["status"] in {"RUNNING", "UNKNOWN"}:
            continue
        result: Any = None
        if info["status"] in {"COMPLETED", "FAILED", "TIMED_OUT", "CANCELED", "TERMINATED"}:
            try:
                result = await temporal.result(workflow_id, timeout=10)
            except WorkflowFailureError as exc:
                # handle.result() raises for unsuccessful executions. Their authored
                # summaries and nested activity causes are output too, not a success.
                summary = failure_summary(exc)
                result = {"summary": summary} if summary else {}
                if input_authorization_failed(exc):
                    result["failure_type"] = ADMISSION_DENIED
                result = result or None
            except Exception:  # noqa: BLE001 - an unavailable result is not the workflow's failure
                log.warning("Could not retrieve output for closed run %s", workflow_id)
                continue  # Do not seal a missing result as a successful silent run.
        status = info["status"].lower()
        while True:
            await backup_runtime.wait_open(continuation=True)
            async with wait_to_write():
                if backup_runtime.blocked(continuation=True):
                    continue
                await complete_run(name, workflow_id, status, result)
                return


def resume_unfinished() -> None:
    """Pick up runs a restart interrupted, so a result is never simply lost."""
    for row in db.unfinished_runs():
        follow(row["workflow"], row["workflow_id"])


def stored_run(workflow_id: str) -> dict[str, Any] | None:
    row = db.one("SELECT * FROM runs WHERE workflow_id = ?", (workflow_id,))
    if row:
        row["input"] = json.loads(row["input"] or "{}")
        row["result"] = json.loads(row["result"]) if row["result"] else None
    return row


HISTORY_EXPIRED_NOTE = (
    "Detailed execution history has expired or was removed from Temporal. "
    "Saved run status, input, and output are still available."
)


async def describe_run(
    workflow_id: str,
) -> tuple[dict[str, Any] | None, TemporalExecutionDescription | None]:
    """Only a genuine NOT_FOUND means history is gone, never an upstream outage."""
    row = stored_run(workflow_id)
    try:
        info = await temporal.describe(workflow_id)
    except RPCError as exc:
        if exc.status != RPCStatusCode.NOT_FOUND:
            raise HTTPException(503, "Temporal is unavailable. Please retry.") from exc
        if row is None:
            raise HTTPException(404, f"no run with id {workflow_id}") from exc
        info = None
    return row, info


async def retained_history(
    workflow_id: str, info: Mapping[str, Any] | None, limit: int, *, inspection: bool = False
) -> tuple[list[dict[str, Any]], str]:
    if info is None:
        return [], "expired"
    try:
        events = await temporal.history(
            workflow_id, limit=limit, run_id=info.get("run_id"), inspection=inspection
        )
    except RPCError as exc:
        # Retention can remove an execution between describe and fetching its history.
        if exc.status == RPCStatusCode.NOT_FOUND:
            return [], "expired"
        raise HTTPException(503, "Temporal is unavailable. Please retry.") from exc
    return events, "available"


def _isotime(value: Any) -> str | None:
    return datetime.fromtimestamp(value, tz=UTC).isoformat(timespec="seconds") if value else None


def digest(row: Mapping[str, Any] | None, info: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """One run shaped for a prompt: names and times, not database columns."""
    row, info = row or {}, info or {}
    return {
        "workflow": row.get("workflow"),
        "workflow_id": row.get("workflow_id") or info.get("workflow_id"),
        "status": (info.get("status") or row.get("status") or "").lower(),
        "trigger": row.get("trigger"),
        "started": info.get("start_time") or _isotime(row.get("created_at")),
        "closed": info.get("close_time"),
    }
