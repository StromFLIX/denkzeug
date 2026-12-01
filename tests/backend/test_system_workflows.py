"""First-party system workflows: visibility toggle, diagnostics, manual runs, and isolation."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from nautionette_backend import dream_temporal, dream_workflow, dreams, main, runs
from nautionette_backend.clients import temporal

from .test_dreams import enable, profile, second_user, turn


class _FakeTemporalClient:
    def __init__(self):
        self.started = []

    async def start_workflow(self, workflow, *, args, id, task_queue, execution_timeout):
        self.started.append(
            {
                "workflow": workflow,
                "args": list(args),
                "id": id,
                "task_queue": task_queue,
                "execution_timeout": execution_timeout,
            }
        )
        return SimpleNamespace(id=id, result_run_id=f"run-{len(self.started)}")

    def get_schedule_handle(self, schedule_id):
        class _Handle:
            async def describe(self, **kwargs):
                return SimpleNamespace(
                    schedule=SimpleNamespace(state=SimpleNamespace(paused=False)),
                    info=SimpleNamespace(next_action_times=[datetime(2026, 6, 1, 21, 30, tzinfo=UTC)]),
                )

        return _Handle()


def test_system_workflows_hidden_by_default_and_toggled_via_settings(client, db, monkeypatch):
    fake_client = _FakeTemporalClient()

    async def get_client():
        return fake_client

    monkeypatch.setattr(temporal, "client", get_client)

    assert client.get("/api/settings").json()["settings"]["show_system_workflows"] is False
    assert client.put("/api/settings", json={"show_system_workflows": "yes"}).status_code == 422

    # Hidden by default in /api/workflows and /api/runs
    assert not any(
        w["name"] == dream_temporal.WORKFLOW for w in client.get("/api/workflows").json()["workflows"]
    )

    agent_id, _ = enable(client, db)
    started = client.post(f"/api/agents/{agent_id}/dream/run")
    assert started.status_code == 200, started.text
    wf_id = started.json()["workflow_id"]
    assert started.json()["workflow"] == dream_temporal.WORKFLOW
    assert started.json()["trigger"] == "manual"
    assert len(fake_client.started) == 1
    assert fake_client.started[0]["task_queue"] == dream_workflow.task_queue()
    assert fake_client.started[0]["id"].startswith(f"{dream_temporal.MANUAL_PREFIX}{agent_id}-")

    # Run is hidden from All runs while show_system_workflows is False
    assert all(r["workflow_id"] != wf_id for r in client.get("/api/runs").json()["runs"])
    # Direct inspection of the run still works for the owner (e.g. from AgentDream link)
    direct = client.get(f"/api/runs/{wf_id}")
    assert direct.status_code == 200
    assert direct.json()["system"] is True
    assert direct.json()["run"]["workflow"] == dream_temporal.WORKFLOW

    # Enable show_system_workflows in settings
    assert client.put("/api/settings", json={"show_system_workflows": True}).status_code == 200
    workflows = client.get("/api/workflows").json()["workflows"]
    system_wf = next((w for w in workflows if w["name"] == dream_temporal.WORKFLOW), None)
    assert system_wf is not None
    assert system_wf["system"] is True
    assert len(system_wf["schedules"]) == 1

    # System runs now appear in All runs with system=True
    all_runs = client.get("/api/runs", params={"compact": "true"}).json()["runs"]
    found = next((r for r in all_runs if r["workflow_id"] == wf_id), None)
    assert found is not None
    assert found["system"] is True


def test_system_workflow_detail_manual_run_and_read_only_guards(client, db, monkeypatch):
    fake_client = _FakeTemporalClient()

    async def get_client():
        return fake_client

    monkeypatch.setattr(temporal, "client", get_client)

    agent_id, _ = profile(client, "Unscheduled")
    # Dreaming not enabled yet -> 409
    assert client.post(f"/api/agents/{agent_id}/dream/run").status_code == 409
    assert (
        client.post(
            f"/api/workflows/{dream_temporal.WORKFLOW}/run", json={"input": {"agent_id": agent_id}}
        ).status_code
        == 409
    )

    # Enable dreaming and run via /api/workflows/{name}/run
    enabled_id, _ = enable(client, db)
    res = client.post(
        f"/api/workflows/{dream_temporal.WORKFLOW}/run", json={"input": {"agent_id": enabled_id}}
    )
    assert res.status_code == 200, res.text
    assert res.json()["workflow"] == dream_temporal.WORKFLOW

    # Detail view exposes code, graph, manifest, runs, and schedules
    detail = client.get(f"/api/workflows/{dream_temporal.WORKFLOW}").json()
    assert detail["system"] is True
    assert "NightlyDream" in detail["code"]
    assert detail["graph"]["nodes"]
    assert len(detail["runs"]) == 1
    assert len(detail["schedules"]) == 1

    # Input options return only owned agents
    options = client.get(
        f"/api/workflows/{dream_temporal.WORKFLOW}/input-options", params={"field": "/agent_id"}
    ).json()
    option_ids = {item["value"] for item in options["items"]}
    assert enabled_id in option_ids

    # Mutating endpoints reject system workflows with 403
    assert (
        client.patch(
            f"/api/workflows/{dream_temporal.WORKFLOW}/settings", json={"disabled": True}
        ).status_code
        == 403
    )
    assert client.delete(f"/api/workflows/{dream_temporal.WORKFLOW}").status_code == 403
    assert (
        client.post(f"/api/workflows/{dream_temporal.WORKFLOW}/deploy", json={"code": "x"}).status_code == 403
    )
    assert (
        client.post(
            f"/api/workflows/{dream_temporal.WORKFLOW}/schedules",
            json={"frequency": "daily", "at": "09:00", "timezone": "UTC", "input": {}},
        ).status_code
        == 403
    )
    assert client.post(f"/api/triggers/{dream_temporal.WORKFLOW}", json={}).status_code == 403


def test_system_workflow_privacy_across_admins_and_members(client, db, monkeypatch):
    fake_client = _FakeTemporalClient()

    async def get_client():
        return fake_client

    monkeypatch.setattr(temporal, "client", get_client)

    assert client.put("/api/settings", json={"show_system_workflows": True}).status_code == 200
    agent_id, _ = enable(client, db)
    wf_id = client.post(f"/api/agents/{agent_id}/dream/run").json()["workflow_id"]

    # Another admin cannot trigger dreaming for this agent or see this run
    other_admin = second_user(db, role="admin")
    other_client = TestClient(main.app, headers={"Authorization": f"Bearer {other_admin.user_id}"})
    assert other_client.post(f"/api/agents/{agent_id}/dream/run").status_code == 404
    assert other_client.get(f"/api/runs/{wf_id}").status_code == 404
    assert other_client.get(f"/api/workflows/{dream_temporal.WORKFLOW}").json()["runs"] == []
    assert other_client.get(f"/api/workflows/{dream_temporal.WORKFLOW}").json()["schedules"] == []

    # A non-admin member never sees system workflows
    member = second_user(db, role="member")
    member_client = TestClient(main.app, headers={"Authorization": f"Bearer {member.user_id}"})
    assert not any(
        w["name"] == dream_temporal.WORKFLOW for w in member_client.get("/api/workflows").json()["workflows"]
    )
    assert member_client.get(f"/api/workflows/{dream_temporal.WORKFLOW}").status_code in (403, 404)


async def test_dream_failure_diagnostics_are_actionable_and_privacy_safe(client, db, monkeypatch):
    agent, path = enable(client, db)
    turn(db, agent, "TOP_SECRET_TRANSCRIPT_MARKER", finish=False)
    nominal = datetime.now(UTC)

    # 1. Invalid JSON response
    async def bad_json(*args, **kwargs):
        return "SECRET_PROVIDER_BODY not json"

    monkeypatch.setattr(dreams.gateway, "text_completion", bad_json)
    with pytest.raises(dreams.DreamError) as exc_info:
        await dreams.reflect(agent, 1, nominal, run_id="dream-run-1")
    assert exc_info.value.code == "invalid_json_response"
    assert exc_info.value.retryable is True
    assert "SECRET_PROVIDER_BODY" not in exc_info.value.summary
    assert "TOP_SECRET_TRANSCRIPT_MARKER" not in exc_info.value.summary
    state = client.get(path).json()
    assert state["last_status"] == "failed"
    assert "non-JSON" in state["last_error"]
    assert state["last_run_id"] == "dream-run-1"

    # 2. HTTP 502 from gateway (retryable) vs HTTP 400 (non-retryable)
    for status_code, expected_retryable in ((502, True), (400, False)):

        async def http_err(*args, _code=status_code, **kwargs):
            req = httpx.Request("POST", "http://gateway/v1/chat/completions")
            resp = httpx.Response(_code, request=req, text="SECRET_GATEWAY_ERROR")
            raise httpx.HTTPStatusError("err", request=req, response=resp)

        monkeypatch.setattr(dreams.gateway, "text_completion", http_err)
        with pytest.raises(dreams.DreamError) as exc_info:
            await dreams.reflect(agent, 1, nominal, run_id=f"dream-run-{status_code}")
        assert exc_info.value.code == "gateway_http_error"
        assert exc_info.value.retryable is expected_retryable
        assert f"HTTP {status_code}" in exc_info.value.summary
        assert "SECRET_GATEWAY_ERROR" not in exc_info.value.summary

    # 3. Timeout error
    async def timed_out(*args, **kwargs):
        raise TimeoutError("internal socket detail")

    monkeypatch.setattr(dreams.gateway, "text_completion", timed_out)
    with pytest.raises(dreams.DreamError) as exc_info:
        await dreams.reflect(agent, 1, nominal, run_id="dream-run-timeout")
    assert exc_info.value.code == "model_timeout"
    assert "timed out" in exc_info.value.summary.lower()

    # 4. Subsequent success clears last_error and allows same-day manual rerun
    async def ok(*args, **kwargs):
        return json.dumps({"dream": "Updated cleanly."})

    monkeypatch.setattr(dreams.gateway, "text_completion", ok)
    assert await dreams.reflect(agent, 1, nominal, run_id="dream-run-ok") == "updated"
    after = client.get(path).json()
    assert after["last_status"] == "updated"
    assert after["last_error"] is None
    assert after["last_run_id"] == "dream-run-ok"

    # Scheduled run on the same local day is skipped, but manual rerun later the same day runs
    later = nominal + timedelta(minutes=5)
    assert await dreams.reflect(agent, 1, later, manual=False) == "skipped"
    turn(db, agent, "Follow-up chat", ago=60, finish=False)
    # Place the new turn inside (nominal, later)
    db.execute(
        "UPDATE chat_turns SET started_at=? WHERE started_at>?",
        (nominal.timestamp() + 30, nominal.timestamp() - 120),
    )
    assert await dreams.reflect(agent, 1, later, manual=True, run_id="dream-run-manual") == "updated"
    assert client.get(path).json()["last_run_id"] == "dream-run-manual"


def test_system_workflow_runs_never_deliver_chat_notifications():
    assert runs.should_deliver("completed", "updated", workflow=dream_temporal.WORKFLOW) is False
    assert runs.should_deliver("failed", {"summary": "err"}, workflow=dream_temporal.WORKFLOW) is False
