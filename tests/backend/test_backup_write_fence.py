import asyncio
import json
import sqlite3
import subprocess
import sys
import threading
import time

import httpx
import pytest
from nautionette_backend import main
from nautionette_backend.background import run_blocking, spawn
from nautionette_backend.backup_admission import BackupAdmission, BackupAdmissionClosed, BackupPhase
from nautionette_backend.backup_write_fence import BackupWriteFenceMiddleware, background_writer, write
from nautionette_backend.security import AccountBoundaryMiddleware
from starlette.middleware import Middleware


@pytest.fixture
def fence(monkeypatch, tmp_path, backend):
    gate = BackupAdmission(tmp_path)
    gate.initialize()
    monkeypatch.setenv("BACKUP_CONTROL_DIR", str(tmp_path))
    monkeypatch.setattr(backend.db, "_backup_admission", gate)
    middleware = list(main.app.user_middleware)
    boundary = next(i for i, m in enumerate(middleware) if m.cls is AccountBoundaryMiddleware)
    if not any(m.cls is BackupWriteFenceMiddleware for m in middleware):
        middleware.insert(boundary + 1, Middleware(BackupWriteFenceMiddleware))
    monkeypatch.setattr(main.app, "user_middleware", middleware)
    monkeypatch.setattr(main.app, "middleware_stack", None)
    return gate


def test_read_only_http_preserves_auth_and_refuses_writes(client, anonymous, backend, fence):
    created = client.post("/api/chats", json={})
    assert created.status_code == 200
    made = created.json()
    previous = time.time() - 300
    backend.db.execute("UPDATE auth_sessions SET last_seen_at=?", (previous,))
    with fence.snapshot(drain_timeout_seconds=2):
        assert client.get("/api/auth/me").status_code == 200
        assert anonymous.get("/api/auth/me").status_code == 401
        assert anonymous.post("/api/chats", json={}).status_code == 401
        assert backend.db.one("SELECT last_seen_at FROM auth_sessions")["last_seen_at"] == previous
        assert client.get(f"/api/chats/{made['id']}/draft").status_code == 200
        assert client.get("/api/settings/storage").status_code == 200
        for method, path, body in (
            ("POST", "/api/chats", {}),
            ("POST", "/api/auth/login", {"password": "must not echo"}),
            ("GET", "/api/projects/github-app/start", None),
        ):
            result = client.request(method, path, json=body)
            assert result.status_code == 503, result.text
            assert result.headers["Retry-After"] == "5"
            assert "must not echo" not in result.text
        with pytest.raises(BackupAdmissionClosed):
            backend.db.execute("DELETE FROM chats")
        target = fence.directory / "detached.db"
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            backend.db.query("ATTACH ? AS bypass", (str(target),))
        assert not target.exists()
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            with backend.db.read_snapshot() as conn:
                conn.execute("PRAGMA query_only = OFF")
    assert client.post("/api/chats", json={}).status_code == 200


async def test_backend_mcp_uses_http_fence_without_losing_read_tools(backend, fence):
    with fence.snapshot(drain_timeout_seconds=2):
        tools = await main.backend_mcp.list_tools(None, None)
        assert any(tool.name == "list_agents" for tool in tools.tools)
        read = await main.backend_mcp.call("list_agents", {})
        assert not read.is_error
        write_attempt = await main.backend_mcp.call("restart_workers", {})
        assert write_attempt.is_error
        assert json.loads(write_attempt.content[0].text)["detail"]["code"] == "backup_write_unavailable"
        assert not backend.broker.restarts


async def test_mounted_mcp_keeps_auth_and_key_reads_during_capture(client, backend, fence):
    result = client.post(
        "/api/tokens",
        json={
            "name": "Read-only capture test",
            "grants": [
                {"scope": scope, "resources": None} for scope in ("mcp:read", "mcp:execute", "system:read")
            ],
        },
    )
    assert result.status_code == 201
    before = backend.db.one("SELECT count(*) AS n FROM api_key_requests")["n"]
    async with main.backend_mcp.http_app.router.lifespan_context(main.backend_mcp.http_app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app),
            base_url="http://testserver",
            headers={"Accept": "application/json, text/event-stream"},
        ) as http:
            with fence.snapshot(drain_timeout_seconds=2):
                listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
                assert (await http.post("/mcp/", json=listing)).status_code == 401
                http.headers["Authorization"] = "Bearer dz_key_invalid"
                assert (await http.post("/mcp/", json=listing)).status_code == 401
                http.headers["Authorization"] = f"Bearer {result.json()['secret']}"
                listed = await http.post("/mcp/", json=listing)
                assert listed.status_code == 200
                assert any(tool["name"] == "system_status" for tool in listed.json()["result"]["tools"])
                assert (await http.get("/api/system")).status_code == 200
                assert backend.db.one("SELECT count(*) AS n FROM api_key_requests")["n"] == before


async def wait_for_phase(gate, phase):
    async with asyncio.timeout(5):
        while gate.phase() is not phase:
            await asyncio.sleep(0.01)


async def test_cancellation_does_not_release_inflight_mutation(fence, backend):
    entered, release, captured = threading.Event(), threading.Event(), threading.Event()
    target = fence.directory / "finished"

    def slow_mutation():
        entered.set()
        assert release.wait(5)
        backend.db.set_setting("committed", True)
        target.touch()

    async def app(scope, receive, send):
        await run_blocking(slow_mutation)
        await send({"type": "http.response.start", "status": 204})
        await send({"type": "http.response.body", "body": b""})

    def snapshot():
        with fence.snapshot(drain_timeout_seconds=5):
            assert target.is_file()
            assert backend.db.get_setting("committed") is True
            captured.set()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=BackupWriteFenceMiddleware(app)), base_url="http://test"
    ) as client:
        request = asyncio.create_task(client.post("/test"))
        coordinator = None
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            coordinator = asyncio.create_task(asyncio.to_thread(snapshot))
            await wait_for_phase(fence, BackupPhase.READ_ONLY)
            request.cancel()
            await asyncio.sleep(0)
            assert not request.done()
            assert not captured.is_set()
            assert (await client.post("/test")).status_code == 503
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await request
            if coordinator:
                await coordinator
        assert captured.is_set()


async def test_detached_writer_does_not_inherit_request_lease(fence):
    entered = asyncio.Event()

    @background_writer
    async def mutate():
        entered.set()

    with write():
        # Keep the parent lease active until read-only is advertised, then let
        # the snapshot proceed. The spawned task must obtain its own lease.
        coordinator = asyncio.create_task(asyncio.to_thread(_snapshot, fence))
        await wait_for_phase(fence, BackupPhase.READ_ONLY)
        task = spawn(mutate(), name="fence-test-detached-writer")
        await asyncio.sleep(0)
        assert not entered.is_set()
    await coordinator
    async with asyncio.timeout(3):
        await task
    assert entered.is_set()


def _snapshot(gate):
    with gate.snapshot(drain_timeout_seconds=5):
        pass


async def test_chat_reply_stream_does_not_pin_write_lease(fence):
    streaming = asyncio.Event()
    release_stream = asyncio.Event()
    captured = threading.Event()

    async def app(scope, receive, send):
        scope["state"] = {"api_route": "/api/chats/{chat_id}/messages"}
        await guarded(scope, receive, send)

    async def chat(scope, receive, send):
        # Exercise a response implementation that sends in a different task.
        async with asyncio.TaskGroup() as group:
            group.create_task(send({"type": "http.response.start", "status": 200}))
        streaming.set()
        await release_stream.wait()
        await send({"type": "http.response.body", "body": b"done"})

    def snapshot():
        with fence.snapshot(drain_timeout_seconds=2):
            captured.set()

    guarded = BackupWriteFenceMiddleware(chat)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        request = asyncio.create_task(client.post("/api/chats/chat/messages"))
        try:
            async with asyncio.timeout(3):
                await streaming.wait()
            await asyncio.to_thread(snapshot)
            assert captured.is_set()
            assert not request.done()
        finally:
            release_stream.set()
            assert (await request).text == "done"


def test_production_database_uses_configured_admission(monkeypatch, tmp_path):
    control = tmp_path / "control"
    control.mkdir()
    BackupAdmission(control).initialize()
    monkeypatch.setenv("BACKUP_CONTROL_DIR", str(control))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    script = """
from nautionette_backend.db import db
from nautionette_backend.backup_admission import BackupAdmissionClosed

db.set_setting('seed', True)
with db._backup_admission.snapshot(drain_timeout_seconds=2):
    assert db.get_setting('seed') is True
    try:
        db.set_setting('denied', True)
    except BackupAdmissionClosed:
        pass
    else:
        raise AssertionError('write admitted by the production DB during capture')
"""
    subprocess.run([sys.executable, "-c", script], check=True, timeout=10)  # noqa: S603 - fixed script


def test_missing_control_phase_fails_closed_without_breaking_reads(client, fence):
    (fence.directory / "phase").unlink()
    assert client.get("/api/auth/me").status_code == 200
    assert client.post("/api/chats", json={}).status_code == 503
