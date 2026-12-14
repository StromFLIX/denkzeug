"""Opt-in real Temporal test: NAUTIONETTE_TEMPORAL_TEST=1 uv run pytest -k real_schedule.

The SDK downloads a local dev server. No production services or models are used.
"""

import asyncio
import os
import time
from datetime import timedelta
from unittest.mock import patch

import httpx
import pytest
from nautionette.workflow_authority import ADMISSION_DENIED, guarded_queue
from nautionette_backend import background, runs, workflow_admission
from nautionette_backend.clients.temporal_server import TemporalGateway
from nautionette_backend.config import settings
from nautionette_backend.main import app
from nautionette_worker import workflow_admission as worker_admission
from temporalio import activity, workflow
from temporalio.client import (
    ScheduleActionExecutionStartWorkflow,
    ScheduleIntervalSpec,
    ScheduleSpec,
    WorkflowFailureError,
)
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker


@workflow.defn(name="schedule_probe")
class ScheduleProbe:
    @workflow.run
    async def run(self, payload: dict) -> dict:
        return {"summary": f"Received {len(payload['text'])} characters"}


@pytest.mark.skipif(os.environ.get("NAUTIONETTE_TEMPORAL_TEST") != "1", reason="opt-in local Temporal")
async def test_real_schedule_is_discovered_and_delivered(backend, monkeypatch):
    # Minimal agent containers may not export USER; the Go dev server requires it.
    monkeypatch.setenv("USER", os.environ.get("USER") or "temporal-test")
    async with await WorkflowEnvironment.start_local() as env:
        gateway = TemporalGateway()
        gateway._client = env.client
        monkeypatch.setattr(runs, "temporal", gateway)
        monkeypatch.setattr(runs, "POLL_FLOOR_SECONDS", 0.05)
        monkeypatch.setattr(runs, "POLL_CEILING_SECONDS", 0.05)
        async with Worker(
            env.client,
            task_queue=settings.temporal_task_queue,
            workflows=[ScheduleProbe],
            workflow_runner=UnsandboxedWorkflowRunner(),
        ):
            payload = {"text": "x" * 5000}
            await gateway.set_schedule(
                "schedule_probe",
                ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(seconds=1))]),
                payload,
                timeout_minutes=2,
            )
            handle = env.client.get_schedule_handle("schedule-schedule_probe")
            try:
                async with asyncio.timeout(45):
                    while not backend.db.list_runs():
                        await runs.discover_scheduled_runs(started_since=time.time() - 300)
                        await asyncio.sleep(0.1)
                    await handle.pause()
                    await asyncio.gather(*background._running)
                row = backend.db.list_runs()[0]
                assert row["trigger"] == "schedule"
                assert row["input"] == payload
                assert row["status"] == "completed"
                assert row["result"] == {"summary": "Received 5000 characters"}
                history = await env.client.get_workflow_handle(row["workflow_id"]).fetch_history()
                started = history.events[0].workflow_execution_started_event_attributes
                assert started.workflow_execution_timeout.ToTimedelta() == timedelta(minutes=2)
                chat = backend.db.workflow_settings("schedule_probe")["chat_id"]
                result = backend.db.list_messages(chat)[-1]
                assert result["content"] == "Received 5000 characters"
                assert result["meta"]["workflow_attempt"]["status"] == "completed"
                # Real SDK updates decode/encode args differently from the test fake.
                before = await handle.describe()
                await gateway.ensure_schedule_timeout("schedule_probe", 3)
                after = await handle.describe()
                assert after.schedule.state.paused
                assert after.schedule.spec == before.schedule.spec
                assert (await gateway.schedule("schedule_probe"))["input"] == payload
                assert after.schedule.action.execution_timeout == timedelta(minutes=3)
                # An operator pause is not owned by the workflow Disable control.
                await gateway.set_workflow_disabled("schedule_probe", True)
                await gateway.set_workflow_disabled("schedule_probe", False)
                assert (await handle.describe()).schedule.state.paused
                await handle.unpause()
                await gateway.set_workflow_disabled("schedule_probe", True)
                await gateway.set_workflow_disabled("schedule_probe", True)  # Lost response retry.
                paused = await handle.describe()
                assert paused.schedule.state.paused
                assert paused.schedule.spec == after.schedule.spec
                assert (await gateway.schedule("schedule_probe"))["input"] == payload
                await asyncio.sleep(1.2)
                count = (await handle.describe()).info.num_actions
                await asyncio.sleep(1.2)
                assert (await handle.describe()).info.num_actions == count
                await gateway.set_workflow_disabled("schedule_probe", False)
                assert not (await handle.describe()).schedule.state.paused
                extra_id = "schedule-schedule_probe--" + "a" * 32
                extra = env.client.get_schedule_handle(extra_id)
                try:
                    spec = ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(days=1))])
                    await gateway.set_schedule(
                        "schedule_probe", spec, {"text": "extra"}, schedule_id=extra_id
                    )
                    assert (await extra.describe()).schedule.action.id != (
                        await handle.describe()
                    ).schedule.action.id
                    await extra.pause(note="operator pause")
                    updated = await gateway.set_schedule(
                        "schedule_probe", spec, {"text": "edited"}, schedule_id=extra_id, update_only=True
                    )
                    assert updated["paused"]
                    assert (await extra.describe()).schedule.state.note == "operator pause"
                    assert (await gateway.schedule("schedule_probe", schedule_id=extra_id))["input"] == {
                        "text": "edited"
                    }
                    assert (await gateway.schedule("schedule_probe"))["input"] == payload
                    async with asyncio.timeout(15):
                        while extra_id not in await gateway.workflow_schedule_ids("schedule_probe"):
                            await asyncio.sleep(0.1)
                    await gateway.set_workflow_disabled("schedule_probe", True)
                    assert (await handle.describe()).schedule.state.paused
                    assert (await extra.describe()).schedule.state.paused
                finally:
                    await gateway.delete_schedule("schedule_probe", schedule_id=extra_id)
            finally:
                await handle.delete()
                await background.drain()


@workflow.defn(name="resource_probe")
class ResourceProbe:
    @workflow.run
    async def run(self, payload: dict) -> str:
        if payload.get("wait"):
            await workflow.wait_condition(lambda: self._released)
        return await workflow.execute_activity(
            "resource_probe_effect", payload["agent"], start_to_close_timeout=timedelta(seconds=5)
        )

    _released = False

    @workflow.signal
    def release(self) -> None:
        self._released = True


@pytest.mark.skipif(os.environ.get("NAUTIONETTE_TEMPORAL_TEST") != "1", reason="opt-in local Temporal")
async def test_real_schedule_checks_current_owner_before_effects(backend, monkeypatch):
    monkeypatch.setenv("USER", os.environ.get("USER") or "temporal-test")
    refs = {"agent": "agent"}
    backend.authoring.add_workflow(
        "resource_probe",
        manifest={
            "inputs": {
                "type": "object",
                "required": ["agent"],
                "properties": {"agent": {"type": "string", "x_resource": {"kind": "agent"}}},
            }
        },
    )
    backend.db.execute(
        "INSERT INTO agent_profiles(id,name,description,created_at,updated_at) VALUES('agent-a','A','',0,0)"
    )
    effects = []

    @activity.defn(name="resource_probe_effect")
    async def effect(agent: str) -> str:
        effects.append(agent)
        return agent

    async with await WorkflowEnvironment.start_local() as env:
        gateway = TemporalGateway()
        gateway._client = env.client
        monkeypatch.setattr(workflow_admission, "temporal", gateway)
        monkeypatch.setattr(worker_admission, "BACKEND_URL", "http://backend")
        monkeypatch.setattr(
            worker_admission, "_headers", lambda: {"X-Internal-Token": settings.internal_token}
        )
        async_client = httpx.AsyncClient

        def backend_client(**kwargs):
            return async_client(transport=httpx.ASGITransport(app=app), **kwargs)

        async with Worker(
            env.client,
            task_queue=guarded_queue(settings.temporal_task_queue),
            workflows=[ResourceProbe],
            activities=[worker_admission.authorize_inputs, effect],
            interceptors=[worker_admission.InputAdmission({"resource_probe": refs}, guarded=True)],
            workflow_runner=UnsandboxedWorkflowRunner(),
        ):
            spec = ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(days=1))])
            payload = {"agent": "agent-a"}
            schedule_id = "schedule-resource_probe"
            await gateway.set_schedule(
                "resource_probe", spec, payload, paused=True, owner_user_id="test-admin"
            )
            schedule = env.client.get_schedule_handle(schedule_id)

            async def fire():
                await schedule.trigger()
                async with asyncio.timeout(30):
                    while True:
                        actions = (await schedule.describe()).info.recent_actions
                        action = actions[-1].action if actions else None
                        if (
                            isinstance(action, ScheduleActionExecutionStartWorkflow)
                            and action.first_execution_run_id not in seen
                        ):
                            seen.add(action.first_execution_run_id)
                            return env.client.get_workflow_handle(
                                action.workflow_id, run_id=action.first_execution_run_id
                            )
                        await asyncio.sleep(0.05)

            seen = set()
            try:
                with patch.object(worker_admission.httpx, "AsyncClient", side_effect=backend_client):
                    first = await fire()
                    assert await asyncio.wait_for(first.result(), 15) == "agent-a"
                assert effects == ["agent-a"]
                # Editing updates the action and exercises the SDK's raw-payload round trip.
                await gateway.set_schedule(
                    "resource_probe",
                    spec,
                    payload,
                    schedule_id=schedule_id,
                    update_only=True,
                    owner_user_id="test-admin",
                )
                assert await gateway.schedule_uses_guard(schedule_id)
                with patch.object(worker_admission.httpx, "AsyncClient", side_effect=backend_client):
                    waiting = await gateway.start(
                        "resource_probe",
                        "waiting-probe",
                        {**payload, "wait": True},
                        owner_user_id="test-admin",
                    )
                    pending = env.client.get_workflow_handle(waiting["workflow_id"], run_id=waiting["run_id"])
                    async with asyncio.timeout(15):
                        while not any(
                            event.HasField("activity_task_completed_event_attributes")
                            for event in (await pending.fetch_history()).events
                        ):
                            await asyncio.sleep(0.05)
                    backend.db.execute("DELETE FROM auth_users WHERE id='test-admin'")
                    await pending.signal(ResourceProbe.release)
                    with pytest.raises(WorkflowFailureError) as later:
                        await asyncio.wait_for(pending.result(), 15)
                    assert runs.input_authorization_failed(later.value)
                    denied = await fire()
                    with pytest.raises(WorkflowFailureError) as error:
                        await asyncio.wait_for(denied.result(), 15)
                assert isinstance(error.value.cause, ApplicationError)
                assert error.value.cause.type == ADMISSION_DENIED
                assert effects == ["agent-a"]
            finally:
                await schedule.delete()
