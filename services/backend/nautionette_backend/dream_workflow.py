"""First-party Temporal scheduling on a queue separate from uploaded workflows."""

from __future__ import annotations

import asyncio
import logging
import time as clock
import uuid
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from typing import Any

from temporalio import activity
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleCalendarSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleRange,
    ScheduleSpec,
    ScheduleUpdate,
)
from temporalio.exceptions import ApplicationError
from temporalio.service import RPCError, RPCStatusCode
from temporalio.worker import Worker

from . import backup_runtime, dreams
from .backup_write_fence import UNAVAILABLE, write
from .clients import temporal
from .config import settings
from .db import db
from .dream_temporal import ACTIVITY, MANUAL_PREFIX, SCHEDULE_PREFIX, WORKFLOW, NightlyDream
from .events import bus

log = logging.getLogger(__name__)


def task_queue() -> str:
    return f"{settings.temporal_task_queue}.system"


def _track_activity_run(agent_id: str, manual: bool) -> str | None:
    if not activity.in_activity():
        return None
    info = activity.info()
    wf_id = info.workflow_id
    run_id = info.workflow_run_id
    if not wf_id or not run_id:
        return None
    owner = dreams.owner_id(agent_id)
    if owner:
        try:
            row = db.record_run(
                WORKFLOW,
                wf_id,
                run_id,
                "manual" if manual else "schedule",
                {"agent_id": agent_id},
                owner_user_id=owner,
            )
            if row["status"] == "running":
                from . import runs

                runs.follow(WORKFLOW, wf_id)
        except Exception:  # noqa: BLE001 - tracking must never block reflection
            log.warning("Could not record dream system run %s", wf_id)
    return wf_id


@activity.defn(name=ACTIVITY)
@backup_runtime.workflow_callback
async def reflect_agent(
    agent_id: str, schedule_revision: int, scheduled_at: str, manual: bool = False
) -> str:
    try:
        with write():
            wf_id = _track_activity_run(agent_id, manual)
            return await dreams.reflect(
                agent_id,
                schedule_revision,
                datetime.fromisoformat(scheduled_at),
                manual=manual,
                run_id=wf_id,
            )
    except UNAVAILABLE:
        raise ApplicationError("Writes are paused for backup", type="backup_write_unavailable") from None
    except dreams.DreamError as exc:
        # DreamError carries only a privacy-safe diagnostic summary (never prompts,
        # transcripts, provider payloads, or database parameters).
        raise ApplicationError(exc.summary, type=exc.code, non_retryable=not exc.retryable) from None
    except Exception:
        # Temporal retains activity failures. Never serialize a provider response,
        # prompt, private source, or database error with parameters into history.
        raise ApplicationError("Could not update the agent dream", type="unexpected_error") from None


@backup_runtime.admitted
async def start_manual(agent_id: str) -> dict[str, Any]:
    """Start an on-demand dreaming run for an agent owned by the current user."""
    row = dreams.require_enabled_for_owner(agent_id)
    now = datetime.now(UTC)
    workflow_id = f"{MANUAL_PREFIX}{agent_id}-{int(clock.time())}-{uuid.uuid4().hex[:6]}"
    client = await temporal.client()
    handle = await client.start_workflow(
        WORKFLOW,
        args=[agent_id, row["schedule_revision"], now.isoformat()],
        id=workflow_id,
        task_queue=task_queue(),
        execution_timeout=timedelta(minutes=15),
    )
    stored = db.record_run(
        WORKFLOW,
        handle.id,
        handle.result_run_id,
        "manual",
        {"agent_id": agent_id},
        owner_user_id=row["owner_user_id"],
    )
    bus.publish("run.started", {"workflow": WORKFLOW, "workflow_id": handle.id, "trigger": "manual"})
    if stored["status"] == "running":
        from . import runs

        runs.follow(WORKFLOW, handle.id)
    return {
        "workflow": WORKFLOW,
        "workflow_id": handle.id,
        "run_id": handle.result_run_id,
        "trigger": "manual",
    }


@backup_runtime.admitted
async def reconcile(client: Client) -> None:
    desired = {SCHEDULE_PREFIX + row["agent_id"]: row for row in dreams.scheduled_agents()}
    # Existing schedules can have operator pauses (notably staging refresh).
    # Reconciliation owns recurrence and action, never an operator's pause.
    for schedule_id, row in desired.items():
        action = ScheduleActionStartWorkflow(
            WORKFLOW,
            args=[row["agent_id"], row["schedule_revision"]],
            id=schedule_id,
            task_queue=task_queue(),
            execution_timeout=timedelta(minutes=15),
        )
        at = time.fromisoformat(row["at"])
        spec = ScheduleSpec(
            calendars=[
                ScheduleCalendarSpec(hour=(ScheduleRange(at.hour),), minute=(ScheduleRange(at.minute),))
            ],
            time_zone_name=row["timezone"],
        )
        managed = Schedule(
            action=action,
            spec=spec,
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP, catchup_window=timedelta(hours=6)),
        )
        handle = client.get_schedule_handle(schedule_id)

        async def update(current: Any, *, wanted: Schedule = managed) -> ScheduleUpdate | None:
            existing = current.description.schedule
            wanted_action = wanted.action
            if (
                existing.spec == wanted.spec
                and existing.policy == wanted.policy
                and isinstance(existing.action, ScheduleActionStartWorkflow)
                and isinstance(wanted_action, ScheduleActionStartWorkflow)
                and existing.action.workflow == wanted_action.workflow
                and existing.action.id == wanted_action.id
                and existing.action.task_queue == wanted_action.task_queue
                and existing.action.execution_timeout == wanted_action.execution_timeout
                and await current.description.data_converter.decode(existing.action.args)
                == list(wanted_action.args)
            ):
                return None
            return ScheduleUpdate(schedule=replace(wanted, state=existing.state))

        try:
            await handle.update(update, rpc_timeout=timedelta(seconds=10))
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise
            try:
                await client.create_schedule(schedule_id, managed, rpc_timeout=timedelta(seconds=10))
            except ScheduleAlreadyRunningError:
                pass  # Another backend won creation; the next reconciliation checks it.
    async for listed in await client.list_schedules(rpc_timeout=timedelta(seconds=10)):
        if listed.id.startswith(SCHEDULE_PREFIX) and listed.id not in desired:
            try:
                await client.get_schedule_handle(listed.id).delete(rpc_timeout=timedelta(seconds=10))
            except RPCError as exc:
                if exc.status != RPCStatusCode.NOT_FOUND:
                    raise


async def _reconcile_loop(client: Client) -> None:
    while True:
        try:
            if not backup_runtime.blocked():
                with write():
                    await reconcile(client)
        except UNAVAILABLE:
            pass
        except Exception:
            log.warning("Dream schedule reconciliation failed; will retry")
        await asyncio.sleep(30)


async def serve() -> None:
    """System worker runs in the backend, where private chat and model access belong."""
    while True:
        try:
            async with asyncio.timeout(15):
                client = await temporal.client()
            async with (
                Worker(
                    client,
                    task_queue=task_queue(),
                    workflows=[NightlyDream],
                    activities=[reflect_agent],
                    max_concurrent_activities=2,
                ),
                asyncio.TaskGroup() as tasks,
            ):
                tasks.create_task(_reconcile_loop(client))
                await asyncio.Future()
        except Exception:
            log.warning("Dream system worker is unavailable; will retry")
            await asyncio.sleep(15)
