import asyncio
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from nautionette_backend import backup_controller, backup_runtime, backup_temporal, conversations
from nautionette_backend.backup_admission import BackupRecoveryRequired
from nautionette_backend.backup_storage import DatasetSize


class SnapshotService:
    def __init__(self, events: list[str], *, fail_release: bool) -> None:
        self.events = events
        self.fail_release = fail_release

    def capacity(self) -> tuple[list[DatasetSize], int, int]:
        return [], 10**12, 0

    def capture(self) -> None:
        self.events.append("capture")

    def package(self, destination: Path, *, recipient: str) -> None:
        raise AssertionError("Unexpected packaging")

    def discard(self) -> None:
        raise AssertionError("Unexpected discard")

    def release(self) -> None:
        self.events.append("storage resumed")
        if self.fail_release:
            raise OSError("lost reply")


@pytest.mark.parametrize("fail_release", [False, True])
async def test_execution_adapter_orders_storage_temporal_and_local_release(
    tmp_path, monkeypatch, fail_release
):
    job_id = "a" * 32
    events: list[str] = []

    async def pause(owner: str) -> None:
        assert owner == job_id
        assert backup_runtime.blocked() and not backup_runtime.blocked(continuation=True)
        events.append("pause")

    async def drain(owner: str) -> None:
        assert owner == job_id
        events.append("drain")

    async def wait_for_agents() -> None:
        assert backup_runtime.blocked(continuation=True)
        events.append("agents drained")

    async def release(owner: str) -> None:
        assert owner == job_id
        assert backup_runtime.blocked(continuation=True)
        events.append("schedules resumed")

    def resume_chat_queues() -> None:
        assert not backup_runtime.blocked()
        events.append("queue reopened")

    monkeypatch.setattr(backup_temporal, "pause", pause)
    monkeypatch.setattr(backup_temporal, "drain", drain)
    monkeypatch.setattr(backup_temporal, "release", release)
    monkeypatch.setattr(backup_runtime, "wait_for_agents", wait_for_agents)
    monkeypatch.setattr(conversations, "resume_chat_queues", resume_chat_queues)
    adapter = backup_controller.ExecutionAdapter(
        job_id, asyncio.get_running_loop(), SnapshotService(events, fail_release=fail_release)
    )

    def run() -> None:
        deadline = time.monotonic() + 5
        adapter.fence_starts(deadline)
        adapter.quiesce(deadline)
        adapter.capture()
        adapter.release()
        adapter.reopened()

    try:
        expected = ["pause", "drain", "agents drained", "capture", "storage resumed"]
        if fail_release:
            with pytest.raises(BackupRecoveryRequired):
                await asyncio.to_thread(run)
            assert backup_runtime.blocked(continuation=True)
        else:
            await asyncio.to_thread(run)
            expected.extend(["schedules resumed", "queue reopened"])
        assert events == expected
    finally:
        backup_runtime.release(job_id)


async def test_pause_transport_error_still_reconciles_schedule_hold(monkeypatch):
    job_id = "b" * 32
    release = AsyncMock()
    monkeypatch.setattr(backup_temporal, "pause", AsyncMock(side_effect=OSError("lost reply")))
    monkeypatch.setattr(backup_temporal, "release", release)
    monkeypatch.setattr(conversations, "resume_chat_queues", lambda: None)
    adapter = backup_controller.ExecutionAdapter(
        job_id, asyncio.get_running_loop(), SnapshotService([], fail_release=False)
    )
    try:
        with pytest.raises(OSError, match="lost reply"):
            await asyncio.to_thread(adapter.fence_starts, time.monotonic() + 5)
        await asyncio.to_thread(adapter.release)
        release.assert_awaited_once_with(job_id)
        assert backup_runtime.blocked()
        await asyncio.to_thread(adapter.reopened)
        assert not backup_runtime.blocked()
    finally:
        backup_runtime.release(job_id)
