"""Temporal: start runs, read history, attach schedules."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, NotRequired, TypedDict

from nautionette.telemetry import temporal_interceptors
from nautionette.workflow_authority import OWNER_MEMO, SCHEDULED_BY, guarded_queue
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.api.namespace.v1 import NamespaceConfig
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest, UpdateNamespaceRequest
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleSpec,
    ScheduleState,
    ScheduleUpdate,
)
from temporalio.service import RPCError, RPCStatusCode

from ..config import settings
from ..run_payloads import RecordedValue, recorded_value
from ..schedules import schedule_summary, schedule_workflow_name

# Ownership survives lost replies/backend restarts. Never resume an operator's pause.
DISABLED_SCHEDULE_NOTE = "Disabled by Denkzeug workflow settings.\n"

# The events that explain a run. The rest is Temporal's own bookkeeping.
_HISTORY_EVENTS = {
    "workflow_execution_started_event_attributes": "workflow.started",
    "workflow_execution_completed_event_attributes": "workflow.completed",
    "workflow_execution_failed_event_attributes": "workflow.failed",
    "workflow_execution_timed_out_event_attributes": "workflow.timed_out",
    "workflow_execution_terminated_event_attributes": "workflow.terminated",
    "workflow_execution_canceled_event_attributes": "workflow.canceled",
    "workflow_execution_continued_as_new_event_attributes": "workflow.continued_as_new",
    "workflow_execution_signaled_event_attributes": "signal.received",
    "workflow_task_failed_event_attributes": "workflow.task_failed",
    "activity_task_scheduled_event_attributes": "activity.scheduled",
    "activity_task_started_event_attributes": "activity.started",
    "activity_task_canceled_event_attributes": "activity.canceled",
    "activity_task_completed_event_attributes": "activity.completed",
    "activity_task_failed_event_attributes": "activity.failed",
    "activity_task_timed_out_event_attributes": "activity.timed_out",
    "timer_started_event_attributes": "timer.started",
    "timer_fired_event_attributes": "timer.fired",
    "timer_canceled_event_attributes": "timer.canceled",
    "start_child_workflow_execution_initiated_event_attributes": "child.scheduled",
    "start_child_workflow_execution_failed_event_attributes": "child.failed",
    "child_workflow_execution_started_event_attributes": "child.started",
    "child_workflow_execution_completed_event_attributes": "child.completed",
    "child_workflow_execution_failed_event_attributes": "child.failed",
    "child_workflow_execution_canceled_event_attributes": "child.canceled",
    "child_workflow_execution_timed_out_event_attributes": "child.timed_out",
    "child_workflow_execution_terminated_event_attributes": "child.terminated",
}

# Whoever reads a history pays for every character of it.
_MAX_VALUE_CHARS = 2_000
log = logging.getLogger(__name__)


def _clip(value: Any) -> Any:
    text = value if isinstance(value, str) else json.dumps(value, default=str)
    if len(text) <= _MAX_VALUE_CHARS:
        return value
    return f"{text[:_MAX_VALUE_CHARS]}… (truncated from {len(text)} characters)"


class TemporalFailureInfo(TypedDict):
    message: str
    type: NotRequired[str]
    stack: NotRequired[str]
    cause: NotRequired[TemporalFailureInfo]


class PendingActivityInfo(TypedDict):
    activity_id: str
    state: str
    attempt: int
    started_at: str | None
    error: TemporalFailureInfo | None


class TemporalExecutionSummary(TypedDict):
    workflow_id: str
    run_id: str
    workflow_type: str
    status: str
    start_time: str | None
    close_time: str | None


class TemporalExecutionDescription(TemporalExecutionSummary):
    trigger: str
    pending_activities: list[PendingActivityInfo]
    result: NotRequired[Any]


class ScheduledExecutionInfo(TypedDict):
    status: str
    workflow_id: str
    run_id: str
    workflow_type: str
    start_time: float


class ExecutionStart(TypedDict):
    input: dict[str, Any]
    workflow: str
    task_queue: str
    schedule_id: object
    owner_user_id: object
    first_run_id: str
    parent_workflow_id: str
    parent_run_id: str


class WorkflowStartResult(TypedDict):
    workflow_id: str
    run_id: str | None


def _failure(failure: Any) -> TemporalFailureInfo:
    """Temporal nests the real cause; flatten enough of it to act on."""
    out: TemporalFailureInfo = {"message": failure.message}
    if failure.WhichOneof("failure_info") == "application_failure_info":
        if kind := failure.application_failure_info.type:
            out["type"] = kind
    if failure.stack_trace:
        out["stack"] = failure.stack_trace[-1_200:]
    if failure.HasField("cause"):
        out["cause"] = _failure(failure.cause)
    return out


class TemporalGateway:
    def __init__(self) -> None:
        self._client: Client | None = None
        self._lock = asyncio.Lock()
        self.last_error: str | None = None

    async def client(self) -> Client:
        async with self._lock:
            if self._client is None:
                self._client = await Client.connect(
                    settings.temporal_address,
                    namespace=settings.temporal_namespace,
                    interceptors=temporal_interceptors(),
                )
                self.last_error = None
            return self._client

    async def healthy(self) -> bool:
        try:
            client = await self.client()
            await client.service_client.check_health()
            return True
        except Exception as exc:  # noqa: BLE001 - health must never raise
            self.last_error = str(exc)
            self._client = None
            return False

    async def ensure_retention(self) -> None:
        """Auto-setup only sets retention on creation; reconcile existing namespaces too."""
        client = await self.client()
        desired = timedelta(days=settings.temporal_history_retention_days)
        current = await client.workflow_service.describe_namespace(
            DescribeNamespaceRequest(namespace=settings.temporal_namespace)
        )
        if current.config.workflow_execution_retention_ttl.ToTimedelta() == desired:
            return
        # UpdateNamespace is a patch, not a replacement. Echoing the read config
        # re-registers search-attribute aliases and fails with "already allocated".
        config = NamespaceConfig()
        config.workflow_execution_retention_ttl.FromTimedelta(desired)
        await client.workflow_service.update_namespace(
            UpdateNamespaceRequest(namespace=settings.temporal_namespace, config=config)
        )
        log.info(
            "Temporal namespace %s history retention set to %d days",
            settings.temporal_namespace,
            settings.temporal_history_retention_days,
        )

    async def start(
        self,
        workflow: str,
        workflow_id: str,
        payload: dict[str, Any],
        timeout_minutes: int = 30,
        *,
        owner_user_id: str | None = None,
    ) -> WorkflowStartResult:
        client = await self.client()
        handle = await client.start_workflow(
            workflow,
            payload,
            id=workflow_id,
            task_queue=(
                guarded_queue(settings.temporal_task_queue) if owner_user_id else settings.temporal_task_queue
            ),
            execution_timeout=timedelta(minutes=timeout_minutes),
            memo={OWNER_MEMO: owner_user_id} if owner_user_id else None,
        )
        return {"workflow_id": handle.id, "run_id": handle.result_run_id}

    async def result(self, workflow_id: str, timeout: float = 5.0) -> Any:
        client = await self.client()
        handle = client.get_workflow_handle(workflow_id)
        return await asyncio.wait_for(handle.result(), timeout=timeout)

    async def describe(self, workflow_id: str) -> TemporalExecutionDescription:
        client = await self.client()
        handle = client.get_workflow_handle(workflow_id)
        info = await handle.describe()
        return {
            "workflow_id": info.id,
            "run_id": info.run_id,
            "workflow_type": info.workflow_type,
            "trigger": "schedule"
            if (getattr(info, "search_attributes", None) or {}).get("TemporalScheduledById")
            else "unknown",
            "status": info.status.name if info.status else "UNKNOWN",
            "start_time": info.start_time.isoformat() if info.start_time else None,
            "close_time": info.close_time.isoformat() if info.close_time else None,
            "pending_activities": [
                {
                    "activity_id": activity.activity_id,
                    "state": PendingActivityState.Name(activity.state)
                    .removeprefix("PENDING_ACTIVITY_STATE_")
                    .lower(),
                    "attempt": activity.attempt,
                    "started_at": activity.last_started_time.ToJsonString()
                    if activity.HasField("last_started_time")
                    else None,
                    "error": _failure(activity.last_failure) if activity.HasField("last_failure") else None,
                }
                for activity in info.raw_description.pending_activities
            ],
        }

    async def recent(self, limit: int = 50) -> list[TemporalExecutionSummary]:
        client = await self.client()
        out: list[TemporalExecutionSummary] = []
        async for execution in client.list_workflows(page_size=min(limit, 100)):
            out.append(
                {
                    "workflow_id": execution.id,
                    "run_id": execution.run_id,
                    "workflow_type": execution.workflow_type,
                    "status": execution.status.name if execution.status else "UNKNOWN",
                    "start_time": execution.start_time.isoformat() if execution.start_time else None,
                    "close_time": execution.close_time.isoformat() if execution.close_time else None,
                }
            )
            if len(out) >= limit:
                break
        return out

    async def scheduled_executions(
        self, *, started_since: float | None = None
    ) -> AsyncIterator[ScheduledExecutionInfo]:
        """Scan recent starts for live updates, or all retained runs for recovery.

        Both include closed runs. Visibility is eventually consistent; the full
        scan also recovers runs after downtime or after their schedule is deleted.
        """
        client = await self.client()
        queue = settings.temporal_task_queue.replace("'", "''")
        query = f"TaskQueue IN ('{queue}', '{guarded_queue(queue)}') AND {SCHEDULED_BY} IS NOT NULL"
        if started_since is not None:
            since = datetime.fromtimestamp(started_since, tz=UTC).isoformat()
            query += f" AND StartTime >= '{since}'"
        async for execution in client.list_workflows(query=query, page_size=100):
            yield {
                "workflow_id": execution.id,
                "run_id": execution.run_id,
                "workflow_type": execution.workflow_type,
                "status": execution.status.name if execution.status else "UNKNOWN",
                "start_time": execution.start_time.timestamp(),
            }

    async def execution_start(self, workflow_id: str, run_id: str) -> ExecutionStart:
        """Read immutable start metadata, not visibility or a later schedule edit."""
        client = await self.client()
        handle = client.get_workflow_handle(workflow_id, run_id=run_id)
        async for event in handle.fetch_history_events():
            if event.HasField("workflow_execution_started_event_attributes"):
                body = event.workflow_execution_started_event_attributes
                values = await client.data_converter.decode(list(body.input.payloads))
                if values and (len(values) != 1 or not isinstance(values[0], dict)):
                    raise ValueError("Expected one workflow input object")
                attributes = body.search_attributes.indexed_fields
                memo = body.memo.fields
                schedule = (
                    (await client.data_converter.decode([attributes[SCHEDULED_BY]]))[0]
                    if SCHEDULED_BY in attributes
                    else None
                )
                if isinstance(schedule, list) and len(schedule) == 1:
                    schedule = schedule[0]
                owner = (
                    (await client.data_converter.decode([memo[OWNER_MEMO]]))[0]
                    if OWNER_MEMO in memo
                    else None
                )
                return {
                    "input": values[0] if values else {},
                    "workflow": body.workflow_type.name,
                    "task_queue": body.task_queue.name,
                    "schedule_id": schedule,
                    "owner_user_id": owner,
                    "first_run_id": body.first_execution_run_id,
                    "parent_workflow_id": body.parent_workflow_execution.workflow_id,
                    "parent_run_id": body.parent_workflow_execution.run_id,
                }
        raise ValueError("Workflow start event is unavailable")

    async def history(
        self, workflow_id: str, limit: int = 200, run_id: str | None = None, *, inspection: bool = False
    ) -> list[dict[str, Any]]:
        """One run's timeline: what each step was given, and what came back."""
        client = await self.client()
        handle = client.get_workflow_handle(workflow_id, run_id=run_id)

        async def decode(payloads: Any) -> Any:
            if payloads is None or not getattr(payloads, "payloads", None):
                return None
            try:
                values = await client.data_converter.decode(list(payloads.payloads))
            except Exception:  # noqa: BLE001 - one opaque payload must not hide the rest
                return "<undecodable>"
            return _clip(values[0] if len(values) == 1 else values)

        activities: dict[int, str] = {}
        snapshot_event_id = None
        out: list[dict[str, Any]] = []
        async for event in handle.fetch_history_events():
            field = event.WhichOneof("attributes") or ""
            label = _HISTORY_EVENTS.get(field)
            if not label:
                continue
            body = getattr(event, field)
            if field == "activity_task_scheduled_event_attributes":
                activities[event.event_id] = body.activity_type.name
                if (
                    body.activity_type.name == "denkzeug_workspace_snapshot"
                    and body.activity_id == "dz-workspace-v1"
                ):
                    snapshot_event_id = event.event_id
            entry: dict[str, Any] = {
                "id": event.event_id,
                "at": event.event_time.ToJsonString(),
                "event": label,
            }
            for key in (
                "scheduled_event_id",
                "initiated_event_id",
                "started_event_id",
                "workflow_task_completed_event_id",
                "activity_id",
                "timer_id",
                "attempt",
                "signal_name",
                "new_execution_run_id",
            ):
                if value := getattr(body, key, None):
                    entry[key] = value
            if workflow_type := getattr(body, "workflow_type", None):
                entry["workflow_type"] = workflow_type.name
            if execution := getattr(body, "workflow_execution", None):
                entry["workflow_id"] = execution.workflow_id
                entry["run_id"] = execution.run_id
            elif child_id := getattr(body, "workflow_id", None):
                entry["workflow_id"] = child_id
            if task_queue := getattr(body, "task_queue", None):
                entry["task_queue"] = task_queue.name
            if timeout := getattr(body, "start_to_fire_timeout", None):
                entry["duration_seconds"] = timeout.ToTimedelta().total_seconds()
            # Every later activity event points back at the one that scheduled it.
            if activity := activities.get(getattr(body, "scheduled_event_id", 0) or event.event_id):
                entry["activity"] = activity
            if inspection:
                if label == "timer.started" and event.HasField("user_metadata"):
                    try:
                        (summary,) = await client.data_converter.decode([event.user_metadata.summary])
                    except Exception:  # noqa: BLE001 - timer summary is optional
                        summary = None
                    if isinstance(summary, str) and summary.startswith("dz:") and len(summary) <= 110:
                        entry["workspace_timer"] = summary
                # Extract only bounded labels and a report status. Full payloads are loaded on demand.
                if field == "activity_task_scheduled_event_attributes":
                    value = await self._decode_object(client, body.input)
                    if value:
                        entry["input"] = {
                            key: value[key]
                            for key in ("tool", "method")
                            if isinstance(value.get(key), str)
                            and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", value[key])
                        }
                        if value.get("validate_only") is True and entry.get("activity") == "agent_call":
                            entry["validation_only"] = True
                elif label == "activity.completed" and entry.get("activity") == "denkzeug_workspace_snapshot":
                    value = await self._decode_object(client, body.result)
                    if (
                        value
                        and entry.get("scheduled_event_id") == snapshot_event_id
                        and "definition" in value
                    ):
                        entry["workspace"] = {key: value.get(key) for key in ("definition", "revision")}
                    if value and value.get("observation") is True and isinstance(value.get("output"), dict):
                        selected = value["output"].get("selected")
                        if isinstance(selected, str) and re.fullmatch(r"[a-z0-9_-]{1,48}", selected):
                            entry["workspace_branch"] = selected
                elif label == "activity.completed" and entry.get("activity") == "agent_call":
                    value = await self._decode_object(client, body.result)
                    if isinstance(value, dict) and isinstance(report := value.get("output"), dict):
                        outcome = report.get("outcome")
                        if isinstance(outcome, str) and outcome in {"blocked", "failed"}:
                            entry["reported_outcome"] = outcome
            else:
                for key in ("input", "result", "details"):
                    if (value := await decode(getattr(body, key, None))) is not None:
                        entry[key] = value
            if reason := getattr(body, "reason", ""):
                entry["reason"] = reason
            if not inspection and "failure" in body.DESCRIPTOR.fields_by_name and body.HasField("failure"):
                entry["error"] = _failure(body.failure)
            out.append(entry)
            if len(out) >= limit:
                break
        return out

    @staticmethod
    async def _decode_object(client: Client, payloads: Any) -> dict[str, Any] | None:
        if len(payloads.payloads) != 1:
            return None
        try:
            (value,) = await client.data_converter.decode(list(payloads.payloads))
        except Exception:  # noqa: BLE001 - missing optional metadata is not a history failure
            return None
        return value if isinstance(value, dict) else None

    @staticmethod
    async def _inspect_value(client: Client, payloads: Any) -> RecordedValue | None:
        if not getattr(payloads, "payloads", None):
            return None
        try:
            values = await client.data_converter.decode(list(payloads.payloads))
        except Exception:  # noqa: BLE001 - unknown codecs are explicitly reported
            return {"state": "undecodable"}
        return recorded_value(values[0] if len(values) == 1 else values)

    async def inspect_step(
        self, workflow_id: str, run_id: str, step_id: str
    ) -> dict[str, RecordedValue] | None:
        """Decode only a selected step's recorded payloads for one Temporal execution."""
        client = await self.client()
        handle = client.get_workflow_handle(workflow_id, run_id=run_id)
        step_event_id = int(step_id.removeprefix("event-")) if step_id.startswith("event-") else None
        found = False
        data: dict[str, RecordedValue] = {}
        terminal = {
            "workflow.completed",
            "workflow.failed",
            "workflow.timed_out",
            "workflow.terminated",
            "workflow.canceled",
            "workflow.continued_as_new",
        }
        root_events = {"activity.scheduled", "child.scheduled", "timer.started", "signal.received"}
        pending_failure = None
        is_observation = False
        async for event in handle.fetch_history_events():
            field = event.WhichOneof("attributes") or ""
            label = _HISTORY_EVENTS.get(field)
            if label is None:
                continue
            body = getattr(event, field)
            if step_id == "workflow":
                matches = label == "workflow.started"
            elif step_id == "outcome":
                matches = label in terminal
            elif event.event_id == step_event_id:
                matches = label in root_events
            else:
                reference = (
                    getattr(body, "scheduled_event_id", 0)
                    or getattr(body, "initiated_event_id", 0)
                    or getattr(body, "started_event_id", 0)
                )
                matches = (
                    found
                    and label.split(".")[0] in {"activity", "child", "timer"}
                    and reference == step_event_id
                )
            if not matches:
                continue
            found = True
            if label == "activity.completed" and event.event_id != step_event_id:
                observation = await self._decode_object(client, body.result) if is_observation else None
                if observation and observation.get("observation") is True:
                    data = {
                        "input": recorded_value(observation.get("input")),
                        "result": recorded_value(observation.get("output")),
                    }
                    break
            if label == "activity.scheduled":
                is_observation = (
                    body.activity_type.name == "denkzeug_workspace_snapshot"
                    and body.activity_id.startswith("dz:")
                )
            for key in ("input", "result", "details"):
                value = await self._inspect_value(client, getattr(body, key, None))
                if value is not None:
                    data[key] = value
            fields = body.DESCRIPTOR.fields_by_name
            if "failure" in fields and body.HasField("failure"):
                data["error"] = recorded_value(_failure(body.failure))
            elif reason := getattr(body, "reason", ""):
                data["error"] = recorded_value({"message": reason})
            if label == "activity.started" and body.HasField("last_failure"):
                pending_failure = recorded_value(_failure(body.last_failure))
            if (
                step_id in {"workflow", "outcome"}
                or label == "signal.received"
                or (event.event_id != step_event_id and not label.endswith(".started"))
            ):
                break
        if pending_failure is not None:
            data["previous_failure"] = pending_failure
        return data if found else None

    async def cancel(self, workflow_id: str) -> None:
        client = await self.client()
        await client.get_workflow_handle(workflow_id).cancel()

    async def terminate(self, workflow_id: str, reason: str = "terminated from the app") -> None:
        """Stop a run without asking it to agree.

        Cancellation is delivered to the workflow, so a run whose file has been
        deleted or whose worker cannot load it will never act on one.
        """
        client = await self.client()
        await client.get_workflow_handle(workflow_id).terminate(reason)

    # --------------------------------------------------------------- schedules

    def _schedule_id(self, workflow: str) -> str:
        return f"schedule-{workflow}"

    async def workflow_schedule_ids(self, workflow: str) -> list[str]:
        legacy = self._schedule_id(workflow)
        # Probe the legacy ID directly too, even if it is not in the list yet.
        return [
            legacy,
            *sorted(
                item["id"]
                for item in await self.schedules()
                if item["workflow"] == workflow and item["id"] != legacy
            ),
        ]

    async def set_schedule(
        self,
        workflow: str,
        spec: ScheduleSpec,
        payload: dict[str, Any],
        paused: bool = False,
        timeout_minutes: int = 30,
        *,
        schedule_id: str | None = None,
        update_only: bool = False,
        owner_user_id: str | None = None,
    ) -> dict[str, Any]:
        client = await self.client()
        legacy = schedule_id is None or schedule_id == self._schedule_id(workflow)
        upsert = schedule_id is None
        schedule_id = schedule_id or self._schedule_id(workflow)
        schedule = Schedule(
            action=ScheduleActionStartWorkflow(
                workflow,
                payload,
                id=f"wfr_{workflow}-scheduled" if legacy else f"wfr_{schedule_id}",
                task_queue=guarded_queue(settings.temporal_task_queue)
                if owner_user_id
                else settings.temporal_task_queue,
                execution_timeout=timedelta(minutes=timeout_minutes),
                memo={OWNER_MEMO: owner_user_id} if owner_user_id else None,
            ),
            spec=spec,
            state=ScheduleState(paused=paused),
        )
        if update_only:
            # Keep the existing action ID, pause, note and overlap policy when editing.
            def update(current: Any) -> ScheduleUpdate:
                existing = current.description.schedule
                action = existing.action
                new_action = schedule.action
                if not isinstance(action, ScheduleActionStartWorkflow) or not isinstance(
                    new_action, ScheduleActionStartWorkflow
                ):
                    return ScheduleUpdate(schedule=replace(existing, spec=spec, action=new_action))
                return ScheduleUpdate(
                    schedule=replace(
                        existing,
                        spec=spec,
                        action=replace(
                            action,
                            args=new_action.args,
                            task_queue=new_action.task_queue,
                            memo={**(action.memo or {}), **(new_action.memo or {})},
                            execution_timeout=new_action.execution_timeout,
                        ),
                    )
                )

            await client.get_schedule_handle(schedule_id).update(update)
        else:
            try:
                await client.create_schedule(schedule_id, schedule)
            except ScheduleAlreadyRunningError:
                if not upsert:
                    raise
                await client.get_schedule_handle(schedule_id).update(
                    lambda _: ScheduleUpdate(schedule=schedule)
                )
        description = await client.get_schedule_handle(schedule_id).describe()
        return {
            "schedule_id": schedule_id,
            "input": payload,
            **schedule_summary(
                description.schedule.spec,
                paused=description.schedule.state.paused,
                next_action_times=description.info.next_action_times,
            ),
        }

    async def set_workflow_disabled(self, workflow: str, disabled: bool) -> None:
        for schedule_id in await self.workflow_schedule_ids(workflow):
            await self.set_schedule_disabled(schedule_id, disabled)

    async def set_schedule_disabled(self, schedule_id: str, disabled: bool) -> None:
        """Pause future starts, or release only a pause owned by this control.

        Update just the state using Temporal's optimistic update callback. Keep
        recurrence, inputs, policies, timeouts and any previous note unchanged.
        An already-started execution is deliberately not cancelled.
        """
        client = await self.client()

        def update(current: Any) -> ScheduleUpdate | None:
            schedule = current.description.schedule
            state = schedule.state
            owned = (state.note or "").startswith(DISABLED_SCHEDULE_NOTE)
            if disabled:
                if state.paused:
                    return None
                note = state.note if owned else DISABLED_SCHEDULE_NOTE + (state.note or "")
                state = replace(state, paused=True, note=note)
            elif owned:
                state = replace(state, paused=False, note=state.note[len(DISABLED_SCHEDULE_NOTE) :])
            else:
                return None
            return ScheduleUpdate(schedule=replace(schedule, state=state))

        try:
            await client.get_schedule_handle(schedule_id).update(update)
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise

    async def ensure_schedule_timeout(
        self, workflow: str, timeout_minutes: int, *, schedule_id: str | None = None
    ) -> None:
        """Migrate existing actions without resetting recurrence, inputs or pause state."""
        client = await self.client()
        timeout = timedelta(minutes=timeout_minutes)

        def update(current: Any) -> ScheduleUpdate | None:
            schedule = current.description.schedule
            action = schedule.action
            if not isinstance(action, ScheduleActionStartWorkflow) or action.execution_timeout == timeout:
                return None
            return ScheduleUpdate(
                schedule=replace(schedule, action=replace(action, execution_timeout=timeout))
            )

        await client.get_schedule_handle(schedule_id or self._schedule_id(workflow)).update(update)

    async def schedule_uses_guard(self, schedule_id: str) -> bool:
        client = await self.client()
        description = await client.get_schedule_handle(schedule_id).describe()
        action = description.schedule.action
        return (
            isinstance(action, ScheduleActionStartWorkflow)
            and action.task_queue == guarded_queue(settings.temporal_task_queue)
            and OWNER_MEMO in (action.memo or {})
        )

    async def schedule(self, workflow: str, *, schedule_id: str | None = None) -> dict[str, Any]:
        client = await self.client()
        schedule_id = schedule_id or self._schedule_id(workflow)
        description = await client.get_schedule_handle(schedule_id).describe()
        action = description.schedule.action
        args = getattr(action, "args", None)
        decoded = await description.data_converter.decode(args) if args is not None else []
        payload = decoded[0] if decoded and isinstance(decoded[0], dict) else {}
        return {
            "id": schedule_id,
            "workflow": workflow,
            "input": payload,
            **schedule_summary(
                description.schedule.spec,
                paused=description.schedule.state.paused,
                next_action_times=description.info.next_action_times,
            ),
        }

    async def delete_schedule(self, workflow: str, *, schedule_id: str | None = None) -> None:
        """No schedule is already clean; outages and other errors must still surface."""
        client = await self.client()
        try:
            await client.get_schedule_handle(schedule_id or self._schedule_id(workflow)).delete()
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise

    async def schedules(self) -> list[dict[str, Any]]:
        client = await self.client()
        out: list[dict[str, Any]] = []
        async for item in await client.list_schedules():
            workflow = schedule_workflow_name(item.id)
            if workflow is None:
                continue
            listed = getattr(item, "schedule", None)
            spec = getattr(listed, "spec", None)
            state = getattr(listed, "state", None)
            info = getattr(item, "info", None)
            out.append(
                {
                    "id": item.id,
                    "workflow": workflow,
                    **schedule_summary(
                        spec,
                        paused=bool(state is not None and getattr(state, "paused", False)),
                        next_action_times=getattr(info, "next_action_times", ()),
                    ),
                }
            )
        return out


_CRON_FIELD_SPANS = {
    "minute": (0, 59),
    "hour": (0, 23),
    "day_of_month": (1, 31),
    "month": (1, 12),
    "day_of_week": (0, 6),
}


def _cron_field(ranges: Any, field: str) -> str:
    """Render one calendar field back as a cron field.

    Temporal rewrites a cron expression into structured calendars, so reading a
    schedule back never returns the string that created it.
    """
    low, high = _CRON_FIELD_SPANS[field]
    if not ranges:
        return "*"
    parts: list[str] = []
    for entry in ranges:
        start = getattr(entry, "start", 0)
        end = getattr(entry, "end", start)
        step = getattr(entry, "step", 1) or 1
        covers_field = start <= low and end >= high
        if covers_field and step == 1:
            return "*"
        if covers_field:
            parts.append(f"*/{step}")
        elif step != 1:
            parts.append(f"{start}-{end}/{step}")
        elif end != start:
            parts.append(f"{start}-{end}")
        else:
            parts.append(str(start))
    return ",".join(parts) or "*"


def _cron_of(spec: Any) -> str | None:
    if spec is None:
        return None
    expressions = getattr(spec, "cron_expressions", None)
    if expressions:
        return str(expressions[0])
    calendars = getattr(spec, "calendars", None)
    if not calendars:
        return None
    calendar = calendars[0]
    return " ".join(
        _cron_field(getattr(calendar, field, None), field)
        for field in ("minute", "hour", "day_of_month", "month", "day_of_week")
    )


temporal = TemporalGateway()
