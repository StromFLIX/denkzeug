from unittest.mock import AsyncMock

import pytest
from nautionette import workspace
from temporalio.exceptions import ApplicationError

DEFINITION = {
    "steps": [
        {"id": "fetch", "fields": {}},
        {"id": "result", "fields": {"count": {"type": "integer", "minimum": 1}, "label": {"type": "string"}}},
    ]
}


async def test_old_histories_keep_the_original_temporal_commands(monkeypatch):
    execute = AsyncMock(return_value={"ok": True})
    sleep = AsyncMock()
    monkeypatch.setattr(workspace.workflow, "patched", lambda _: False)
    monkeypatch.setattr(workspace.workflow, "execute_activity", execute)
    monkeypatch.setattr(workspace.workflow, "sleep", sleep)
    ws = await workspace.Workspace.open(DEFINITION, {"unused": {}}, {}, "revision")
    assert ws.value("result", "count", 3) == 3
    assert await ws.observe("result", 1, 2) == 2
    await ws.activity("fetch", "example", {"argument": 1}, task_queue="example-queue")
    await ws.sleep("timer", 3)
    execute.assert_awaited_once_with("example", {"argument": 1}, task_queue="example-queue")
    sleep.assert_awaited_once_with(3)


async def test_replayed_snapshot_binds_recorded_output_and_input_not_new_defaults(monkeypatch):
    snapshot = {
        "definition": DEFINITION,
        "overrides": {
            "result": {
                "count": {"source": "output", "step": "fetch", "path": ["items", 1]},
                "label": {"source": "input", "key": "name"},
            }
        },
    }
    execute = AsyncMock(side_effect=[snapshot, {"items": [1, 4]}, {"items": [1, 5]}])
    monkeypatch.setattr(workspace.workflow, "patched", lambda _: True)
    monkeypatch.setattr(workspace.workflow, "execute_activity", execute)
    ws = await workspace.Workspace.open(DEFINITION, {}, {"name": "from input"}, "new revision")
    with pytest.raises(ApplicationError, match="Configured value unavailable"):
        ws.value("result", "count", 7)
    with ws.iteration(2), ws.iteration(3):
        await ws.activity("fetch", "example", {})
    assert execute.await_args.kwargs["activity_id"] == "dz:fetch:1:2:3"
    assert ws.value("result", "count", 7) == 4
    assert ws.value("result", "label", "fallback") == "from input"
    await ws.activity("fetch", "example", {})
    assert execute.await_args.kwargs["activity_id"] == "dz:fetch:2"
    assert ws.value("result", "count", 7) == 5
