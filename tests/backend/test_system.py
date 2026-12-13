"""The status page and the event feed behind it."""

from __future__ import annotations

import asyncio
import time

import pytest
from nautionette_backend.events import bus
from nautionette_backend.routers import operational, system


def _component(payload, name):
    data = payload.model_dump() if hasattr(payload, "model_dump") else payload
    return next(item for item in data["components"] if item["name"] == name)


def test_every_component_reports_in(client):
    payload = client.get("/api/system").json()
    assert payload["version"] == "test"
    assert payload["auth_enabled"] is True
    assert payload["sqlite_schema"]["current"] == payload["sqlite_schema"]["target"] > 0
    assert {item["name"] for item in payload["components"]} == {
        "temporal",
        "broker",
        "agentgateway",
        "workflow-mcp",
    }
    assert all(item["status"] == "ok" for item in payload["components"])
    assert payload["agent_sets"] == [{"name": "default", "image": "pi-agent:test", "ready": True}]


@pytest.mark.asyncio
async def test_system_snapshot_does_not_replace_manual_or_internal_checks(backend, live, monkeypatch):
    checked = await system.system_status()
    assert _component(checked, "broker")["status"] == "ok"
    monkeypatch.setattr(system, "_snapshot", (time.monotonic() - system.HEALTH_TTL, system._snapshot[1]))
    entered, finish = asyncio.Event(), asyncio.Event()
    calls = 0

    async def refuse():
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            await finish.wait()
        raise RuntimeError("broker offline")

    monkeypatch.setattr(live.broker, "health", refuse)
    for result in await asyncio.gather(*(system.system_status() for _ in range(5))):
        assert result.stale is True
        assert result.checked_at == checked.checked_at
        assert _component(result, "broker")["status"] == "ok"
    await asyncio.wait_for(entered.wait(), 1)
    manual = asyncio.create_task(system.system_status(refresh=True))
    await asyncio.sleep(0)
    assert not manual.done()

    private = await operational.system_status()
    assert _component(private, "broker")["status"] == "down"
    assert private.stale is False
    finish.set()
    refreshed = await manual
    assert _component(refreshed, "broker")["status"] == "down"
    assert refreshed.stale is False
    assert refreshed.checked_at >= checked.checked_at
    assert await system.system_status() == refreshed
    assert calls == 2


@pytest.mark.asyncio
async def test_system_times_out_an_unresponsive_probe(backend, live, monkeypatch):
    async def never():
        await asyncio.Event().wait()

    monkeypatch.setattr(system, "PROBE_TIMEOUT", 0.02)
    monkeypatch.setattr(live.gateway, "health", never)
    component = _component(await system.system_status(refresh=True), "agentgateway")
    assert component == {"name": "agentgateway", "status": "down", "detail": "Health check timed out"}


def test_a_component_that_raises_is_reported_not_fatal(client, live, monkeypatch: pytest.MonkeyPatch):
    async def refuse():
        raise RuntimeError("connection refused")

    monkeypatch.setattr(live.broker, "health", refuse)
    payload = client.get("/api/system").json()
    assert _component(payload, "broker") == {
        "name": "broker",
        "status": "down",
        "detail": "connection refused",
    }
    # A broker that is down means no agent sets, not a 500.
    assert payload["agent_sets"] == []


def test_broker_resource_degradation_is_not_hidden_by_http_success(client, live, monkeypatch):
    async def degraded():
        return {"status": "degraded", "image_status": "missing", "workers": {"ready": 0}}

    monkeypatch.setattr(live.broker, "health", degraded)
    payload = client.get("/api/system").json()
    assert _component(payload, "broker")["status"] == "degraded"
    assert _component(payload, "broker")["detail"]["workers"]["ready"] == 0
    assert payload["agent_sets"]


def test_gateway_tool_degradation_is_not_hidden_by_working_models(client, live, monkeypatch):
    async def degraded():
        return {"status": "degraded", "code": 200, "mcp": {"status": "unavailable"}}

    monkeypatch.setattr(live.gateway, "health", degraded)
    component = _component(client.get("/api/system").json(), "agentgateway")
    assert component["status"] == "degraded"
    assert component["detail"]["mcp"]["status"] == "unavailable"


def test_temporal_being_down_carries_its_last_error(client, live, temporal, monkeypatch):
    temporal.up = False
    monkeypatch.setattr(live.temporal, "last_error", "temporal:7233 unreachable")
    assert _component(client.get("/api/system").json(), "temporal") == {
        "name": "temporal",
        "status": "down",
        "detail": "temporal:7233 unreachable",
    }


def test_a_model_answering_once_is_remembered(client, internal_headers):
    assert client.get("/api/system").json()["model_key_present"] is False
    client.post("/internal/agent/call", json={"prompt": "hi"}, headers=internal_headers)
    assert client.get("/api/system").json()["model_key_present"] is True


def test_recent_events_are_replayed_to_a_new_client(client):
    bus.publish("system.test", {"detail": "noted"})
    events = client.get("/api/events/recent").json()["events"]
    assert events[-1]["kind"] == "system.test"
    assert events[-1]["detail"] == "noted"


def test_history_outlives_the_process_that_published_it(client, db):
    bus.publish("run.started", {"workflow": "url_digest"})
    # A restart empties the in-process buffer; what happened is still on disk.
    bus._history.clear()
    events = client.get("/api/events/recent").json()["events"]
    assert events[-1] == {
        "kind": "run.started",
        "at": events[-1]["at"],
        "workflow": "url_digest",
    }
