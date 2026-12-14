import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from nautionette_backend import background, backup_runtime, backup_temporal, runs
from nautionette_backend.main import backend_mcp
from temporalio.client import Schedule, ScheduleActionStartWorkflow, ScheduleIntervalSpec, ScheduleSpec


async def test_root_lease_tracks_real_lifetime_and_cannot_be_inherited():
    entered, leave = asyncio.Event(), asyncio.Event()

    @backup_runtime.admitted
    async def inner():
        return True

    @backup_runtime.admitted
    async def root():
        entered.set()
        await leave.wait()
        assert await inner()
        with pytest.raises(HTTPException, match="paused for backup"):
            await asyncio.create_task(inner())

    root_task = asyncio.create_task(root())
    await entered.wait()
    backup_runtime.begin("backup")
    waiter = asyncio.create_task(backup_runtime.wait_roots())
    try:
        await asyncio.sleep(0)
        assert not waiter.done()
        with pytest.raises(HTTPException, match="paused for backup"):
            await inner()
        leave.set()
        await asyncio.wait_for(root_task, 2)
        await asyncio.wait_for(waiter, 2)
    finally:
        leave.set()
        backup_runtime.release("backup")
        await asyncio.gather(root_task, waiter, return_exceptions=True)


async def test_chat_and_workflow_callback_lifetimes_hold_final_drain(backend):
    leave = asyncio.Event()
    backup_runtime.begin("backup")
    chat = background.spawn(leave.wait(), "test-chat", chat_turn=True)
    try:
        with backup_runtime.lease(continuation=True):
            backup_runtime.seal("backup")
            with pytest.raises(HTTPException, match="paused for backup"):
                with backup_runtime.lease(continuation=True):
                    pass
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(backup_runtime.wait_idle(), 0.01)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(backup_runtime.wait_for_agents(), 0.01)
        leave.set()
        await asyncio.wait_for(backup_runtime.wait_for_agents(), 2)
    finally:
        leave.set()
        backup_runtime.release("backup")
        await chat


async def test_run_api_webhook_and_mcp_share_root_fence(client, backend, monkeypatch):
    backend.authoring.add_workflow("digest")
    start = AsyncMock()
    monkeypatch.setattr(runs.temporal, "start", start)
    backup_runtime.begin("backup")
    try:
        assert client.post("/api/workflows/digest/run", json={}).status_code == 503
        assert client.post("/api/triggers/digest", json={}).status_code == 503
        result = await backend_mcp.call("run_workflow", {"name": "digest", "body": {}})
        assert result.is_error
        assert "paused for backup" in result.content[0].text
        start.assert_not_called()
    finally:
        backup_runtime.release("backup")


async def test_temporal_restores_only_its_pause_without_rewriting_schedule(monkeypatch):
    class Handle:
        def __init__(self, queue, *, paused=False, note=None):
            self.schedule = Schedule(
                action=ScheduleActionStartWorkflow("test", id="test", task_queue=queue),
                spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(minutes=1))]),
            )
            self.schedule.state.paused = paused
            self.schedule.state.note = note
            self.buffer = 0
            self.token = 1

        async def describe(self, **_):
            raw = backup_temporal.Schedule()
            raw.state.paused = self.schedule.state.paused
            raw.state.notes = self.schedule.state.note or ""
            raw.spec.timezone_name = "Etc/UTC"
            return SimpleNamespace(
                schedule=self.schedule,
                info=SimpleNamespace(running_actions=[]),
                raw_description=SimpleNamespace(
                    schedule=raw,
                    conflict_token=bytes([self.token]),
                    info=SimpleNamespace(buffer_size=self.buffer),
                ),
            )

    queue = backup_temporal.settings.temporal_task_queue
    handles = {
        "active": Handle(queue, note="prior note"),
        "system": Handle(f"{queue}.system"),
        "guarded": Handle(f"{queue}.guarded"),
        "operator": Handle(queue, paused=True, note="operator pause"),
        "other": Handle("different-queue"),
    }

    class Client:
        identity = "backup-test"
        namespace = "default"

        @property
        def workflow_service(self):
            return self

        async def update_schedule(self, request, **_):
            from dataclasses import replace

            handle = handles[request.schedule_id]
            assert request.conflict_token == bytes([handle.token])
            assert request.schedule.spec.timezone_name == "Etc/UTC"
            handle.token += 1
            handle.schedule = replace(
                handle.schedule,
                state=replace(
                    handle.schedule.state,
                    paused=request.schedule.state.paused,
                    note=request.schedule.state.notes or None,
                ),
            )

        async def list_schedules(self, **_):
            async def listed():
                for key in handles:
                    yield SimpleNamespace(id=key)

            return listed()

        def get_schedule_handle(self, schedule_id):
            return handles[schedule_id]

        async def list_workflows(self, query, **_):
            assert f"'{queue}.system'" in query
            assert f"'{queue}.guarded'" in query
            for item in active_runs:
                yield item

    active_runs = ["existing-run"]
    monkeypatch.setattr(backup_temporal.temporal, "client", AsyncMock(return_value=Client()))
    original = handles["active"].schedule
    await backup_temporal.pause("backup")
    await backup_temporal.pause("backup")
    await backup_temporal.release("different-backup")
    assert handles["active"].schedule.state.paused
    assert handles["system"].schedule.state.paused
    assert handles["guarded"].schedule.state.paused
    assert not handles["other"].schedule.state.paused
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(backup_temporal.drain("backup", poll_seconds=0), 0.01)
    active_runs.clear()
    handles["active"].buffer = 1
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(backup_temporal.drain("backup", poll_seconds=0), 0.01)
    handles["active"].buffer = 0
    await asyncio.wait_for(backup_temporal.drain("backup", quiet_seconds=0, poll_seconds=0), 2)
    await backup_temporal.release("backup")
    await backup_temporal.release("backup")
    assert handles["active"].schedule == original
    assert not handles["system"].schedule.state.paused
    assert handles["operator"].schedule.state.paused
    assert handles["operator"].schedule.state.note == "operator pause"
