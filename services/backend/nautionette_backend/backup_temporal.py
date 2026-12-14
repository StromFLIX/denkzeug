"""Quiesce managed Temporal schedules without cancelling workflow executions.

The pause owner is written atomically into the Temporal schedule note. Recovery
can release an interrupted job without relying on a successful RPC response or
an in-memory list. A full state update on release gives Temporal a new update
boundary, so missed ticks during the backup do not catch up on resume.
"""

from __future__ import annotations

import asyncio
import time
from datetime import timedelta
from uuid import uuid4

from nautionette.workflow_authority import guarded_queue
from temporalio.api.schedule.v1 import Schedule
from temporalio.api.workflowservice.v1 import UpdateScheduleRequest
from temporalio.client import Client, ScheduleActionStartWorkflow, ScheduleDescription
from temporalio.service import RPCError, RPCStatusCode

from .clients import temporal
from .config import settings

_RPC_TIMEOUT = timedelta(seconds=10)
_MARKER = "Denkzeug backup pause: "


def _prefix(job_id: str) -> str:
    if not job_id or "\n" in job_id or "\r" in job_id:
        raise ValueError("Invalid backup job identity")
    return f"{_MARKER}{job_id}\n"


def _managed(description: ScheduleDescription) -> bool:
    action = description.schedule.action
    return isinstance(action, ScheduleActionStartWorkflow) and action.task_queue in {
        settings.temporal_task_queue,
        f"{settings.temporal_task_queue}.system",
        guarded_queue(settings.temporal_task_queue),
    }


async def _inventory(client: Client) -> list[tuple[str, ScheduleDescription]]:
    schedules = []
    async for item in await client.list_schedules(rpc_timeout=_RPC_TIMEOUT):
        try:
            description = await client.get_schedule_handle(item.id).describe(rpc_timeout=_RPC_TIMEOUT)
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                raise
        else:
            schedules.append((item.id, description))
    return schedules


async def _update_state(
    client: Client, schedule_id: str, description: ScheduleDescription, *, paused: bool, note: str
) -> None:
    # The pinned SDK's convenience update omits the compare-and-swap token.
    # Copy the server's protobuf to avoid dropping fields the SDK cannot round-trip.
    raw = description.raw_description
    if not raw.conflict_token:
        raise RuntimeError("Temporal did not return a schedule conflict token")
    replacement = Schedule()
    replacement.CopyFrom(raw.schedule)
    replacement.state.paused = paused
    replacement.state.notes = note
    await client.workflow_service.update_schedule(
        UpdateScheduleRequest(
            namespace=client.namespace,
            schedule_id=schedule_id,
            schedule=replacement,
            conflict_token=raw.conflict_token,
            identity=client.identity,
            request_id=str(uuid4()),
        ),
        retry=True,
        timeout=_RPC_TIMEOUT,
    )


async def pause(job_id: str) -> None:
    """Pause every schedule on app task queues. Existing pauses are untouched."""
    marker = _prefix(job_id)
    client = await temporal.client()
    for schedule_id, description in await _inventory(client):
        state = description.schedule.state
        if _managed(description) and not state.paused:
            await _update_state(
                client, schedule_id, description, paused=True, note=marker + (state.note or "")
            )


async def drain(job_id: str, *, quiet_seconds: float = 5, poll_seconds: float = 1) -> None:
    """Wait out existing runs and scheduler buffers, never terminate/replay work.

    Caller supplies a deadline. Visibility is eventually consistent; require a
    continuous quiet period, not a single empty list. The stack must not have
    other writers starting executions directly on these internal task queues.
    """
    marker = _prefix(job_id)
    client = await temporal.client()
    queue = settings.temporal_task_queue.replace("'", "''")
    queues = f"'{queue}', '{queue}.system', '{guarded_queue(queue)}'"
    query = f"ExecutionStatus = 'Running' AND TaskQueue IN ({queues})"
    quiet_since = None
    while True:
        busy = False
        for _, description in await _inventory(client):
            if not _managed(description):
                continue
            state = description.schedule.state
            if not state.paused:
                # Schedule list visibility may have lagged at the initial pause.
                await pause(job_id)
                busy = True
                break
            note = state.note or ""
            if note.startswith(_MARKER) and not note.startswith(marker):
                raise RuntimeError("Another backup still owns a Temporal schedule pause")
            info = description.raw_description.info
            if info.buffer_size or description.info.running_actions:
                busy = True
        if not busy:
            async for _ in client.list_workflows(query, limit=1, rpc_timeout=_RPC_TIMEOUT):
                busy = True
        now = time.monotonic()
        if busy:
            quiet_since = None
        elif quiet_since is None:
            quiet_since = now
        elif now - quiet_since >= quiet_seconds:
            return
        await asyncio.sleep(poll_seconds)


async def release(job_id: str) -> None:
    """Resume exactly the schedules owned by this backup; safe to retry."""
    marker = _prefix(job_id)
    client = await temporal.client()

    failures = []
    for schedule_id, description in await _inventory(client):
        note = description.schedule.state.note or ""
        if not note.startswith(marker):
            continue
        try:
            await _update_state(client, schedule_id, description, paused=False, note=note[len(marker) :])
            state = (
                await client.get_schedule_handle(schedule_id).describe(rpc_timeout=_RPC_TIMEOUT)
            ).schedule.state
            if (state.note or "").startswith(marker):
                raise RuntimeError("Temporal has not confirmed release of the backup pause")
        except RPCError as exc:
            if exc.status != RPCStatusCode.NOT_FOUND:
                failures.append(exc)
        except RuntimeError as exc:
            failures.append(exc)
    if failures:
        raise ExceptionGroup("Could not release all Temporal backup pauses", failures)
