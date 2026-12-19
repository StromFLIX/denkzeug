"""Workflow activity, linked conversations and results share one durable chat."""

import hashlib
import json

import pytest
from fastapi import HTTPException
from nautionette_backend import runs, workflow_agents, workflow_chats
from nautionette_backend.db import Database
from nautionette_backend.security import Principal, current_principal


def cards(db, chat_id):
    return [m["meta"]["workflow_call"] for m in db.list_messages(chat_id) if "workflow_call" in m["meta"]]


async def test_run_opens_an_active_chat_and_pins_result_destination(client, backend):
    backend.authoring.add_workflow("digest", manifest={"schema": 1, "name": "digest"})
    started = client.post("/api/workflows/digest/run", json={}).json()
    chat_id, run_id = started["chat_id"], started["workflow_id"]
    row = client.get("/api/chats").json()["chats"][0]
    assert row["answering"] is True
    assert row["source_workflow"] == "digest"
    snapshot = client.get(f"/api/chats/{chat_id}").json()
    assert snapshot["chat"]["workflow_run"]["status"] == "running"
    assert snapshot["active_turn"] is None
    assert snapshot["messages"][0]["meta"]["origin"]["relation"] == "start"
    activity = snapshot["messages"][0]["meta"]["workflow_attempt"]
    assert activity["root_id"] == run_id and activity["status"] == "running"
    assert activity["ended_at"] is None
    blocked = client.post(f"/api/chats/{chat_id}/messages", json={"text": "What changed?"})
    assert blocked.status_code == 409
    backend.db.set_workflow_settings("digest", {"chat_mode": "new"})
    await runs.complete_run("digest", run_id, "completed", "**Two useful items.**")
    await runs.retry_deliveries()
    snapshot = client.get(f"/api/chats/{chat_id}").json()
    assert snapshot["chat"]["workflow_run"]["status"] == "completed"
    assert [m["content"] for m in snapshot["messages"]] == ["The workflow started.", "**Two useful items.**"]
    assert len(backend.db.list_chats()) == 1
    assert client.get(f"/api/runs/{run_id}").json()["chat_id"] == chat_id


async def test_silent_and_deleted_chats_do_not_leave_empty_notifications(client, backend):
    backend.authoring.add_workflow("digest", manifest={"schema": 1, "name": "digest"})
    started = client.post("/api/workflows/digest/run", json={}).json()
    await runs.complete_run("digest", started["workflow_id"], "completed", {"notify": False})
    assert backend.db.list_chats() == []
    started = client.post("/api/workflows/digest/run", json={}).json()
    backend.db.delete_chat(started["chat_id"])
    await runs.complete_run("digest", started["workflow_id"], "completed", "Do not resurrect the chat")
    assert backend.db.list_chats() == []


async def test_saved_call_status_and_recall_use_same_child_chat(client, backend, monkeypatch):
    backend.authoring.add_workflow("digest", manifest={"schema": 1, "name": "digest"})
    started = client.post("/api/workflows/digest/run", json={}).json()
    db = backend.db
    run = runs.stored_run(started["workflow_id"])
    agent = client.post("/api/agents", json={"name": "Analyst"}).json()

    async def accept(chat_id, payload, *, origin):
        db.accept_chat_message(chat_id, payload["text"], payload["message_id"], [], origin=origin)
        db.execute("UPDATE chat_turns SET job='{}' WHERE id=?", (payload["message_id"],))

    monkeypatch.setattr(workflow_agents, "submit_message", accept)

    async def call(activity_id, recall=None):
        source = {
            "workflow": "digest",
            "workflow_id": run["workflow_id"],
            "run_id": run["run_id"],
            "activity_id": activity_id,
        }
        key = hashlib.sha256(f"{run['run_id']}:{activity_id}".encode()).hexdigest()
        return await workflow_agents.start(
            key, agent["id"], f"Check {activity_id}", source=source, recall_turn_id=recall
        )

    first = await call("first")
    parent = started["chat_id"]
    assert db.get_chat(first["chat_id"])["delegated_parent_chat_id"] == parent
    assert db.get_chat(first["chat_id"])["source_workflow"] == "digest"
    assert cards(db, parent)[0]["state"] == "Running"
    assert cards(db, parent)[0]["turn_id"] == first["turn_id"]
    db.finish_chat_turn(first["turn_id"], "The lookup failed.", {"error": "timeout"})
    assert cards(db, parent)[0]["state"] == "Failed"
    recalled = await call("recall", first["turn_id"])
    repeated = await call("recall", first["turn_id"])
    assert recalled == repeated and recalled["chat_id"] == first["chat_id"]
    assert recalled["turn_id"] != first["turn_id"]
    db.finish_chat_turn(recalled["turn_id"], "Finished.", {})
    assert [(c["kind"], c["state"]) for c in cards(db, parent)] == [
        ("agent", "Failed"),
        ("recall", "Completed"),
    ]
    reopened = Database(db.path)
    try:
        assert cards(reopened, parent)[1]["chat_id"] == first["chat_id"]
    finally:
        reopened._conn.close()
    with pytest.raises(HTTPException, match="same agent in this workflow chat"):
        await call("foreign", "workflow-agent-" + "f" * 64)


def test_cross_owner_repair_card_does_not_expose_child(client, backend):
    backend.authoring.add_workflow("digest", manifest={"schema": 1, "name": "digest"})
    started = client.post("/api/workflows/digest/run", json={}).json()
    db = backend.db
    outsider = current_principal.set(Principal("different-owner", "admin"))
    try:
        child = db.create_chat("Private repair", "default")
    finally:
        current_principal.reset(outsider)
    workflow_chats.card(
        started["workflow_id"],
        {
            "id": "repair",
            "kind": "repair",
            "state": "Running",
            "name": "Workflow Self-Healer",
            "agent_id": None,
            "chat_id": child["id"],
            "summary": "Repair 1 of 1.",
        },
    )
    [repair] = cards(db, started["chat_id"])
    assert "chat_id" not in repair and child["id"] not in json.dumps(repair)
    assert db.get_chat(child["id"])["delegated_parent_chat_id"] is None


async def test_progress_updates_one_draft_and_never_becomes_a_chat_result(client, backend, internal_headers):
    backend.authoring.add_workflow("digest", manifest={"schema": 1, "name": "digest"})
    started = client.post("/api/workflows/digest/run", json={}).json()
    run = runs.stored_run(started["workflow_id"])
    assert run
    source = {
        "workflow": "digest",
        "workflow_id": run["workflow_id"],
        "run_id": run["run_id"],
        "activity_id": "progress",
    }

    def emit(markdown, source=source):
        return client.post(
            "/internal/events",
            json={
                "kind": "workflow.progress",
                "scope": "workflow",
                "source": source,
                "payload": {"markdown": markdown},
            },
            headers=internal_headers,
        )

    assert emit("First draft").status_code == 200
    assert emit("Updated draft").status_code == 200
    assert emit("x" * 16_001).status_code == 422
    assert emit("Wrong execution", {**source, "run_id": "other"}).status_code == 409
    chat_id = started["chat_id"]
    messages = backend.db.list_messages(chat_id)
    assert len(messages) == 2
    draft = messages[-1]
    assert draft["meta"]["origin"]["relation"] == "progress"
    assert draft["content"] == "Updated draft"
    assert not backend.db.one("SELECT 1 FROM chat_context_messages WHERE message_id=?", (draft["id"],))
    await runs.complete_run("digest", run["workflow_id"], "completed", "Final report")
    assert emit("Too late").status_code == 200
    assert [m["content"] for m in backend.db.list_messages(chat_id)] == [
        "The workflow started.",
        "Final report",
    ]


async def test_interleaved_execution_and_silent_retry_keep_their_own_lineage(client, backend):
    backend.authoring.add_workflow("digest", manifest={"schema": 1, "name": "digest"})
    root = await runs.start("digest", {}, "manual")
    await runs.complete_run("digest", root["workflow_id"], "failed", "Retry me")
    unrelated = await runs.start("digest", {}, "manual")
    retry = await runs.start("digest", {}, "self_heal", retry_of=root["workflow_id"])
    assert retry["chat_id"] == unrelated["chat_id"] == root["chat_id"]
    await runs.complete_run("digest", retry["workflow_id"], "completed", {"notify": False})
    entries = backend.db.workflow_chat_attempts(root["chat_id"])
    assert entries[retry["workflow_id"]]["root_id"] == root["workflow_id"]
    assert entries[unrelated["workflow_id"]]["root_id"] == unrelated["workflow_id"]
    retry_messages = [
        m
        for m in backend.db.list_messages(root["chat_id"])
        if m["meta"]["origin"]["workflow_id"] == retry["workflow_id"]
    ]
    assert len(retry_messages) == 1
    assert retry_messages[0]["meta"]["workflow_attempt"]["status"] == "completed"
