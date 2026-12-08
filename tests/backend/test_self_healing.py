"""Workflow self-healing: system agent visibility, settings, failure repair, and auto-retry."""

from __future__ import annotations

import asyncio
import json

import pytest
from nautionette_backend import agent_profiles, runs, self_healing
from nautionette_backend.db import db


@pytest.fixture
def digest(backend):
    backend.gateway.resources["llm.model"] = {
        "nautionette-integration-copilot": {
            "id": "nautionette-integration-copilot",
            "name": "copilot/*",
            "provider": "copilot",
        }
    }
    backend.db.set_setting("model_integration:copilot", {})
    backend.gateway.provider_payloads["copilot"] = {
        "data": [
            {
                "id": "gpt-6-astra",
                "supported_endpoints": ["/responses"],
                "capabilities": {
                    "type": "chat",
                    "supports": {"reasoning_effort": ["low", "medium", "high"]},
                },
            }
        ]
    }
    backend.authoring.add_workflow(
        "url_digest",
        manifest={
            "schema": 1,
            "name": "url_digest",
            "timeout_minutes": 12,
            "inputs": {
                "type": "object",
                "properties": {"url": {"type": "string"}},
                "required": ["url"],
            },
        },
    )
    return backend


def _record_done_turn(chat_id: str, turn_id: str, prompt: str, *, content: str = "", error: str = "") -> None:
    msg = db.add_message(chat_id, "user", prompt)
    db.execute(
        "INSERT INTO chat_turns (id, chat_id, user_id, state) VALUES (?,?,?,?)",
        (turn_id, chat_id, msg["id"], "completed"),
    )
    meta = {"error": error} if error else {}
    db.execute(
        "INSERT INTO chat_turn_events (turn_id, payload) VALUES (?,?)",
        (turn_id, json.dumps({"type": "done", "message": {"content": content, "meta": meta}})),
    )


def test_system_agent_hidden_by_default_and_unhidden_in_settings(client):
    assert client.get("/api/settings").json()["settings"]["show_system_agents"] is False
    assert client.get("/api/agents").json()["agents"] == []
    assert client.get("/api/catalog").json()["agents"] == []

    # Invalid type is rejected
    assert client.put("/api/settings", json={"show_system_agents": "yes"}).status_code == 422

    # Unhide in settings
    saved = client.put("/api/settings", json={"show_system_agents": True})
    assert saved.status_code == 200
    assert saved.json()["settings"]["show_system_agents"] is True

    agents = client.get("/api/agents").json()["agents"]
    healer = next((a for a in agents if a["id"] == agent_profiles.SYSTEM_WORKFLOW_HEALER_ID), None)
    assert healer is not None
    assert healer["system"] is True
    assert healer["name"] == "Workflow Self-Healer"
    assert sorted(healer["config"]["tools"]) == sorted(agent_profiles.WORKFLOW_TOOL_NAMES)

    # Also visible in catalog when unhidden
    catalog_agents = client.get("/api/catalog").json()["agents"]
    assert any(a["id"] == agent_profiles.SYSTEM_WORKFLOW_HEALER_ID for a in catalog_agents)

    # Re-hide in settings
    assert client.put("/api/settings", json={"show_system_agents": False}).status_code == 200
    assert client.get("/api/agents").json()["agents"] == []


def test_system_agent_protections(client):
    assert client.put("/api/settings", json={"show_system_agents": True}).status_code == 200
    healer_id = agent_profiles.SYSTEM_WORKFLOW_HEALER_ID

    # Cannot delete system agent
    assert client.delete(f"/api/agents/{healer_id}").status_code == 403

    # Cannot set system agent as default chat agent
    assert client.put("/api/settings", json={"default_agent_id": healer_id}).status_code == 422

    # Cannot expand system agent tools beyond workflow tools
    bad_tools = client.patch(
        f"/api/agents/{healer_id}",
        json={"config": {"tools": ["workflows_read_workflow", "github_list_issues"]}},
    )
    assert bad_tools.status_code == 422

    bad_null_tools = client.patch(
        f"/api/agents/{healer_id}",
        json={"config": {"tools": None}},
    )
    assert bad_null_tools.status_code == 422

    # Can customize model and system prompt while keeping workflow tools
    updated = client.patch(
        f"/api/agents/{healer_id}",
        json={
            "config": {
                "model": "openai/gpt-5.4",
                "tools": list(agent_profiles.WORKFLOW_TOOL_NAMES),
                "system_prompt": "Custom self-healer instructions",
            }
        },
    )
    assert updated.status_code == 200
    assert updated.json()["config"]["model"] == "openai/gpt-5.4"
    assert updated.json()["config"]["system_prompt"] == "Custom self-healer instructions"


def test_workflow_self_healing_settings_validation_and_persistence(client, digest):
    # Defaults
    wf = client.get("/api/workflows/url_digest").json()
    assert wf["settings"]["self_healing"] == {
        "enabled": False,
        "max_attempts": 1,
        "model": None,
        "reasoning_effort": None,
    }

    # Enable with default max_attempts=1, model tier, and reasoning level
    resp = client.patch(
        "/api/workflows/url_digest/settings",
        json={
            "self_healing": {
                "enabled": True,
                "max_attempts": 3,
                "model": "tier/smart",
                "reasoning_effort": None,
            }
        },
    )
    assert resp.status_code == 200
    assert resp.json()["self_healing"] == {
        "enabled": True,
        "max_attempts": 3,
        "model": "tier/smart",
        "reasoning_effort": None,
    }

    # Concrete model with valid reasoning effort
    resp2 = client.patch(
        "/api/workflows/url_digest/settings",
        json={
            "self_healing": {
                "model": "copilot/gpt-6-astra",
                "reasoning_effort": "high",
            }
        },
    )
    assert resp2.status_code == 200
    assert resp2.json()["self_healing"]["model"] == "copilot/gpt-6-astra"
    assert resp2.json()["self_healing"]["reasoning_effort"] == "high"

    # Invalid max_attempts rejected
    assert (
        client.patch(
            "/api/workflows/url_digest/settings",
            json={"self_healing": {"max_attempts": 0}},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            "/api/workflows/url_digest/settings",
            json={"self_healing": {"max_attempts": 11}},
        ).status_code
        == 422
    )

    # Clearing model resets to None and clears reasoning_effort
    cleared = client.patch(
        "/api/workflows/url_digest/settings",
        json={"self_healing": {"model": None}},
    )
    assert cleared.status_code == 200
    assert cleared.json()["self_healing"]["model"] is None
    assert cleared.json()["self_healing"]["reasoning_effort"] is None


@pytest.mark.asyncio
async def test_self_healing_triggers_agent_with_workflow_tools_and_auto_retries(client, digest, monkeypatch):
    # Enable self-healing with max_attempts=1 and custom model/reasoning
    resp = client.patch(
        "/api/workflows/url_digest/settings",
        json={
            "self_healing": {
                "enabled": True,
                "max_attempts": 1,
                "model": "copilot/gpt-6-astra",
                "reasoning_effort": "high",
            }
        },
    )
    assert resp.status_code == 200

    healer_path = f"/api/agents/{agent_profiles.SYSTEM_WORKFLOW_HEALER_ID}"
    assert (
        client.patch(
            healer_path,
            json={"config": {"tools": ["workflows_read_run"], "system_prompt": "Inspect before repairing."}},
        ).status_code
        == 200
    )

    # Capture submitted messages and simulate immediate turn completion
    submitted: list[dict] = []

    async def fake_submit_message(chat_id: str, payload: dict, *, origin=None):
        submitted.append({"chat_id": chat_id, "payload": payload, "origin": origin})
        turn_id = payload["message_id"]
        _record_done_turn(chat_id, turn_id, payload["text"], content="Fixed workflow bug.")
        return {"turn_id": turn_id}

    monkeypatch.setattr("nautionette_backend.routers.chats.submit_message", fake_submit_message)

    # Start a run and complete it as failed
    started = await runs.start("url_digest", {"url": "https://example.com"}, "manual")
    failed_id = started["workflow_id"]
    await runs.complete_run("url_digest", failed_id, "failed", {"summary": "KeyError: 'title'"})

    # Wait for the spawned self-healing task to finish
    for _ in range(50):
        row = db.one("SELECT * FROM workflow_self_heal_attempts WHERE failed_workflow_id = ?", (failed_id,))
        if row and row["status"] == "completed":
            break
        await asyncio.sleep(0.05)

    attempt = db.one("SELECT * FROM workflow_self_heal_attempts WHERE failed_workflow_id = ?", (failed_id,))
    assert attempt is not None
    assert attempt["status"] == "completed"
    assert attempt["attempt"] == 1
    assert attempt["max_attempts"] == 1
    assert attempt["retry_workflow_id"] is not None
    assert attempt["retry_workflow_id"] != failed_id

    # Verify the chat created for the self-healer has ONLY workflow tools + configured model/reasoning
    assert len(submitted) == 1
    chat = db.get_chat(attempt["chat_id"])
    assert chat is not None
    assert chat["agent_id"] == agent_profiles.SYSTEM_WORKFLOW_HEALER_ID
    assert chat["model"] == "copilot/gpt-6-astra"
    assert chat["reasoning_effort"] == "high"
    assert chat["tools"] == ["workflows_read_run"]
    assert chat["system_prompt"] == "Inspect before repairing."
    assert chat["project_ids"] == []
    assert failed_id in submitted[0]["payload"]["text"]

    # Verify the auto-retry run was recorded with trigger='self_heal' and original input
    retry_run = runs.stored_run(attempt["retry_workflow_id"])
    assert retry_run is not None
    assert retry_run["trigger"] == "self_heal"
    assert retry_run["input"] == {"url": "https://example.com"}
    parent_id = started["chat_id"]
    assert chat["delegated_parent_chat_id"] == parent_id
    assert db.get_chat(parent_id)["workflow_run"]["attempt"] == 2
    [repair] = [
        m["meta"]["workflow_call"] for m in db.list_messages(parent_id) if "workflow_call" in m["meta"]
    ]
    assert (repair["kind"], repair["state"], repair["chat_id"]) == ("repair", "Completed", chat["id"])

    # Verify Run detail API exposes self-healing linkage on both runs
    failed_detail = client.get(f"/api/runs/{failed_id}").json()
    assert failed_detail["self_healing"]["triggered"]["retry_workflow_id"] == attempt["retry_workflow_id"]
    retry_detail = client.get(f"/api/runs/{attempt['retry_workflow_id']}").json()
    assert retry_detail["self_healing"]["retried_from"]["failed_workflow_id"] == failed_id

    # If the retry run ALSO fails, max_attempts=1 prevents a second self-healing trigger
    await runs.complete_run(
        "url_digest", attempt["retry_workflow_id"], "failed", {"summary": "Still failing"}
    )
    await asyncio.sleep(0.05)
    all_attempts = db.query("SELECT * FROM workflow_self_heal_attempts WHERE workflow = 'url_digest'")
    assert len(all_attempts) == 1


@pytest.mark.asyncio
async def test_self_healing_respects_max_attempts_and_skips_when_agent_fails_or_canceled(
    client, digest, monkeypatch
):
    # Enable with max_attempts=2
    assert (
        client.patch(
            "/api/workflows/url_digest/settings",
            json={"self_healing": {"enabled": True, "max_attempts": 2}},
        ).status_code
        == 200
    )

    # Canceled run does NOT trigger self-healing
    canceled = await runs.start("url_digest", {"url": "https://cancel.test"}, "manual")
    await runs.complete_run("url_digest", canceled["workflow_id"], "canceled", None)
    await asyncio.sleep(0.05)
    assert (
        db.one(
            "SELECT * FROM workflow_self_heal_attempts WHERE failed_workflow_id = ?",
            (canceled["workflow_id"],),
        )
        is None
    )

    # Simulate agent turn failing -> should mark attempt failed and NOT auto-retry
    async def failing_submit(chat_id: str, payload: dict, *, origin=None):
        turn_id = payload["message_id"]
        _record_done_turn(chat_id, turn_id, payload["text"], error="Provider outage")
        return {"turn_id": turn_id}

    monkeypatch.setattr("nautionette_backend.routers.chats.submit_message", failing_submit)

    started = await runs.start("url_digest", {"url": "https://fail.test"}, "manual")
    await runs.complete_run("url_digest", started["workflow_id"], "failed", {"summary": "Boom"})

    for _ in range(50):
        row = db.one(
            "SELECT * FROM workflow_self_heal_attempts WHERE failed_workflow_id = ?",
            (started["workflow_id"],),
        )
        if row and row["status"] == "failed":
            break
        await asyncio.sleep(0.05)

    attempt = db.one(
        "SELECT * FROM workflow_self_heal_attempts WHERE failed_workflow_id = ?",
        (started["workflow_id"],),
    )
    assert attempt is not None
    assert attempt["status"] == "failed"
    assert attempt["retry_workflow_id"] is None
    assert "Provider outage" in attempt["error"]
    assert self_healing.for_run(started["workflow_id"]) is not None


@pytest.mark.asyncio
async def test_self_healing_multi_attempt_chain_stops_at_max_attempts(client, digest, monkeypatch):
    assert (
        client.patch(
            "/api/workflows/url_digest/settings",
            json={"self_healing": {"enabled": True, "max_attempts": 2}},
        ).status_code
        == 200
    )

    async def ok_submit(chat_id: str, payload: dict, *, origin=None):
        turn_id = payload["message_id"]
        _record_done_turn(chat_id, turn_id, payload["text"], content="Applied fix")
        return {"turn_id": turn_id}

    monkeypatch.setattr("nautionette_backend.routers.chats.submit_message", ok_submit)

    # Initial failure -> attempt 1
    run1 = await runs.start("url_digest", {"url": "https://chain.test"}, "manual")
    await runs.complete_run("url_digest", run1["workflow_id"], "failed", {"summary": "Err 1"})
    for _ in range(50):
        a1 = db.one(
            "SELECT * FROM workflow_self_heal_attempts WHERE failed_workflow_id = ?",
            (run1["workflow_id"],),
        )
        if a1 and a1["status"] == "completed":
            break
        await asyncio.sleep(0.05)
    assert a1 is not None and a1["attempt"] == 1 and a1["retry_workflow_id"]

    # First retry fails -> attempt 2
    run2_id = a1["retry_workflow_id"]
    await runs.complete_run("url_digest", run2_id, "failed", {"summary": "Err 2"})
    for _ in range(50):
        a2 = db.one("SELECT * FROM workflow_self_heal_attempts WHERE failed_workflow_id = ?", (run2_id,))
        if a2 and a2["status"] == "completed":
            break
        await asyncio.sleep(0.05)
    assert a2 is not None and a2["attempt"] == 2 and a2["root_workflow_id"] == run1["workflow_id"]
    assert a2["retry_workflow_id"]

    # Second retry fails -> max_attempts=2 reached, must NOT trigger attempt 3
    run3_id = a2["retry_workflow_id"]
    await runs.complete_run("url_digest", run3_id, "failed", {"summary": "Err 3"})
    await asyncio.sleep(0.05)
    assert (
        db.one("SELECT * FROM workflow_self_heal_attempts WHERE failed_workflow_id = ?", (run3_id,)) is None
    )
    assert len(db.query("SELECT * FROM workflow_self_heal_attempts WHERE workflow = 'url_digest'")) == 2
