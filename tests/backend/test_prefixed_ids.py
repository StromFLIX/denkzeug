"""Tests for prefixed entity IDs, O(1) ID resolution (HTTP + MCP), and log/OTel ID correlation."""

from __future__ import annotations

import logging
import time
from typing import Any

from nautionette.ids import (
    is_chat_id,
    is_output_id,
    is_project_id,
    kind_for_id,
    new_id,
    new_schedule_id,
    new_workflow_run_id,
    parse_prefix,
)
from nautionette.telemetry import (
    ContextLogFilter,
    SafeLoggingHandler,
    SafeSpanExporter,
    current_context,
    scoped_context,
)
from nautionette_backend import api_keys
from nautionette_backend.main import backend_mcp
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter


def test_id_minting_parsing_and_legacy_compatibility():
    chat_id = new_id("ch")
    project_id = new_id("prj")
    output_id = new_id("out")
    run_id = new_workflow_run_id("daily_brief")
    sched_id = new_schedule_id("daily_brief")

    assert chat_id.startswith("ch_") and is_chat_id(chat_id)
    assert is_chat_id("a1b2c3d4e5f6")
    assert not is_chat_id("bad_123")

    assert project_id.startswith("prj_") and is_project_id(project_id)
    assert is_project_id("a" * 32)
    assert not is_project_id("prj_short")

    assert output_id.startswith("out_") and is_output_id(output_id)
    assert is_output_id("b" * 32)

    assert run_id.startswith("wfr_daily_brief-")
    assert sched_id.startswith("sch_daily_brief--")
    assert parse_prefix(chat_id) == "ch"
    assert kind_for_id(chat_id) == "chat"
    assert kind_for_id(run_id) == "run"
    assert kind_for_id(sched_id) == "schedule"
    assert parse_prefix("plain search query") is None


def test_created_entities_use_prefixed_ids(client, db):
    chat = client.post("/api/chats", json={"title": "Prefixed Chat"}).json()
    assert chat["id"].startswith("ch_")

    msg = db.add_message(chat["id"], "assistant", "Hello world")
    assert msg["id"].startswith("msg_")

    agent = client.post("/api/agents", json={"name": "Prefix Bot"}).json()
    assert agent["id"].startswith("agt_")

    wf_id = api_keys.workflow_identity("url_digest")
    assert wf_id.startswith("wf_")

    run = db.record_run("url_digest", new_workflow_run_id("url_digest"), None, "manual", {})
    assert run["id"].startswith("wfr_")
    assert run["workflow_id"].startswith("wfr_")


def test_resolve_endpoint_finds_every_prefixed_and_legacy_entity(client, db):
    chat = client.post("/api/chats", json={"title": "Incident Triage"}).json()
    msg = db.add_message(chat["id"], "assistant", "Investigating timeout")
    agent = client.post("/api/agents", json={"name": "Ops Agent"}).json()
    wf_id = api_keys.workflow_identity("url_digest")
    run_wf_id = new_workflow_run_id("url_digest")
    db.record_run("url_digest", run_wf_id, None, "manual", {})
    project_id = new_id("prj")
    db.execute(
        "INSERT INTO projects (id, repository_id, full_name, default_branch, status) VALUES (?,?,?,?,?)",
        (project_id, 424242, "acme/denkzeug", "main", "ready"),
    )
    legacy_chat = db.create_chat("Legacy Hex Chat", "default", chat_id="abcdef123456")

    for query, expected_kind, expected_route in (
        (chat["id"], "chat", f"/chats/{chat['id']}"),
        (msg["id"], "message", f"/chats/{chat['id']}#message-{msg['id']}"),
        (agent["id"], "agent", "/settings/agents"),
        (wf_id, "workflow", "/workflows/url_digest"),
        (run_wf_id, "run", f"/workflows/url_digest/runs/{run_wf_id}"),
        (project_id, "project", "/settings/projects"),
        (legacy_chat["id"], "chat", f"/chats/{legacy_chat['id']}"),
    ):
        resp = client.get("/api/search/resolve", params={"q": query})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["match"] is not None, query
        assert body["match"]["kind"] == expected_kind
        assert body["match"]["route"] == expected_route

    miss = client.get("/api/search/resolve", params={"q": "not an id"}).json()
    assert miss["match"] is None


def test_resolve_enforces_account_isolation(db):
    from nautionette_backend import id_resolver
    from nautionette_backend.security import Principal, current_principal

    alice_id = new_id("usr")
    bob_id = new_id("usr")
    now = time.time()
    for uid, name, role in ((alice_id, "alice", "member"), (bob_id, "bob", "admin")):
        db.execute(
            "INSERT INTO auth_users(id,username,display_name,role,status,created_at,updated_at) "
            "VALUES(?,?,?,?,'active',?,?)",
            (uid, name, name.title(), role, now, now),
        )
    alice_chat = db.create_chat("Alice Secret", "default", owner_user_id=alice_id)
    bob_chat = db.create_chat("Bob Secret", "default", owner_user_id=bob_id)

    token = current_principal.set(Principal(alice_id, "member"))
    try:
        assert id_resolver.resolve(alice_chat["id"])["match"]["id"] == alice_chat["id"]
        assert id_resolver.resolve(bob_chat["id"])["match"] is None
        assert id_resolver.resolve(bob_id)["match"] is None
        assert id_resolver.resolve(alice_id)["match"]["id"] == alice_id
    finally:
        current_principal.reset(token)

    token = current_principal.set(Principal(bob_id, "admin"))
    try:
        hit = id_resolver.resolve(alice_chat["id"])["match"]
        assert hit is not None
        assert hit["id"] == alice_chat["id"]
        assert hit["owner_user_id"] == alice_id
        assert id_resolver.resolve(alice_id)["match"]["id"] == alice_id
    finally:
        current_principal.reset(token)


def test_resolve_id_is_exposed_via_backend_mcp():
    tool_names = {tool.name for tool in backend_mcp.tools}
    assert "resolve_id" in tool_names


def test_log_and_otel_context_include_prefixed_ids_without_leaking_payload():
    user_id = new_id("usr")
    chat_id = new_id("ch")
    run_id = new_workflow_run_id("digest")

    emitted: list[dict[str, Any]] = []

    class FakeLogger:
        def emit(self, **kwargs: Any) -> None:
            emitted.append(kwargs)

    class FakeProvider:
        def get_logger(self, name: str) -> FakeLogger:
            return FakeLogger()

    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(SafeSpanExporter(memory)))
    tracer = provider.get_tracer("test")

    log_filter = ContextLogFilter()
    otel_handler = SafeLoggingHandler(logging.INFO, FakeProvider())  # type: ignore[arg-type]

    with scoped_context(user_id=user_id, chat_id=chat_id, run_id=run_id):
        assert current_context() == {"user_id": user_id, "chat_id": chat_id, "run_id": run_id}
        record = logging.LogRecord(
            name="nautionette.test",
            level=logging.WARNING,
            pathname=__file__,
            lineno=1,
            msg="secret prompt %s",
            args=("do-not-export",),
            exc_info=None,
        )
        otel_handler.emit(record)
        log_filter.filter(record)
        assert f"user_id={user_id}" in str(record.msg)
        assert f"chat_id={chat_id}" in str(record.msg)
        assert f"run_id={run_id}" in str(record.msg)

        access_record = logging.LogRecord(
            name="uvicorn.access",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg='%s - "%s %s HTTP/%s" %d',
            args=("127.0.0.1:1234", "GET", "/api/system", "1.1", 200),
            exc_info=None,
        )
        log_filter.filter(access_record)
        assert isinstance(access_record.args, tuple) and len(access_record.args) == 5

        with tracer.start_as_current_span("op") as span:
            span.set_attribute("denkzeug.user_id", user_id)
            span.set_attribute("denkzeug.chat_id", chat_id)
            span.set_attribute("secret.prompt", "never")

    assert current_context() == {}
    assert len(emitted) == 1
    assert emitted[0]["attributes"]["denkzeug.user_id"] == user_id
    assert emitted[0]["attributes"]["denkzeug.chat_id"] == chat_id
    assert emitted[0]["attributes"]["denkzeug.run_id"] == run_id
    assert "do-not-export" not in emitted[0]["body"]
    assert user_id in emitted[0]["body"]

    spans = memory.get_finished_spans()
    assert len(spans) == 1
    assert spans[0].attributes["denkzeug.user_id"] == user_id
    assert spans[0].attributes["denkzeug.chat_id"] == chat_id
    assert "secret.prompt" not in spans[0].attributes
