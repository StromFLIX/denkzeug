"""External runner contract, tested through the real account boundary and chat store."""

import asyncio
import base64
import json
import time
from io import BytesIO
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from nautionette_backend import cli_sessions, main
from nautionette_backend.config import settings
from nautionette_backend.routers import cli
from PIL import Image

from .test_api_keys import create, external

BASE = "/api/cli/v1"
MODEL = "openai/gpt-4o-mini"


@pytest.fixture
def available(gateway, db):
    db.set_setting("default_model", MODEL)
    gateway.served_models = [{"id": MODEL, "name": "Test model"}]


def connect(http: TestClient, *, browser: bool = True, **extra: Any) -> tuple[str, str, dict[str, Any]]:
    runner = str(uuid4())
    res = http.post(
        f"{BASE}/sessions",
        json={"runner_id": runner, "session_id": str(uuid4()), "browser": browser, **extra},
    )
    assert res.status_code == 200, res.text
    result = res.json()
    return result["chat_id"], runner, result


def test_scoped_device_and_safe_browser_handoff(client, anonymous, available):
    assert anonymous.get(f"{BASE}/agents").status_code == 401
    assert client.get(f"{BASE}/agents").status_code == 403
    assert external(create(client)["secret"]).get(f"{BASE}/agents").status_code == 403
    key = create(client, ("cli:connect",))
    cli_http = external(key["secret"])
    chat_id, runner, boot = connect(cli_http)
    path = f"{BASE}/sessions/{chat_id}"
    headers = {"X-Denkzeug-Runner": runner}
    assert boot["model"] == MODEL and boot["tools"] == [] and boot["output_actions"] == []
    assert cli_http.get(f"/api/chats/{chat_id}").status_code == 403
    assert (
        external(create(client, ("cli:connect",))["secret"]).post(f"{path}/poll", headers=headers).status_code
        == 404
    )
    assert cli_http.post(f"{path}/poll", headers={"X-Denkzeug-Runner": str(uuid4())}).status_code == 409
    connection = client.get(f"/api/chats/{chat_id}").json()["chat"]["cli"]
    assert connection["connected"] is True and connection["browser_enabled"] is True
    assert connection["device_name"] == key["token"]["name"]
    assert connection["session_id"] and connection["runtime"] is None
    submitted = client.post(f"/api/chats/{chat_id}/messages", json={"text": "Browser prompt"})
    assert submitted.status_code == 202, submitted.text
    turn_id = submitted.json()["turn_id"]
    assert cli_http.post(f"{path}/poll", headers=headers).json() == {}
    for _ in range(2):  # lost delivery response: the same process can fetch again before starting
        assert cli_http.post(f"{path}/poll?idle=true", headers=headers).json() == {
            "prompt": {"turn_id": turn_id, "text": "Browser prompt"}
        }
    assert (
        cli_http.post(f"{path}/turns", headers=headers, json={"id": str(uuid4()), "text": "Race"}).status_code
        == 409
    )
    events = [{"seq": 1, "type": "delta", "text": "From Pi"}, {"seq": 2, "type": "finish"}]
    for _ in range(2):  # retries must not append duplicate text or duplicate assistant messages
        assert cli_http.post(
            f"{path}/turns/{turn_id}/events", headers=headers, json={"events": events}
        ).json() == {"ack": 2}
    snapshot = client.get(f"/api/chats/{chat_id}").json()
    assert [message["content"] for message in snapshot["messages"]] == ["Browser prompt", "From Pi"]
    assert snapshot["active_turn"] is None
    assert client.delete(f"/api/tokens/{key['token']['id']}").status_code == 200
    assert cli_http.post(f"{path}/poll", headers=headers).status_code == 401
    assert client.get(f"/api/chats/{chat_id}").json()["chat"]["cli"]["connected"] is False
    branch_response = client.post(f"/api/chats/{chat_id}/branch")
    assert branch_response.status_code == 200, branch_response.text
    branch = branch_response.json()
    assert branch["cli"] is None and branch["project_ids"] == [] and branch["pi_session_id"] is None
    copied = client.get(f"/api/chats/{branch['id']}").json()
    assert [message["content"] for message in copied["messages"]] == ["Browser prompt", "From Pi"]


@pytest.mark.parametrize("source", ["terminal", "browser"])
@pytest.mark.parametrize("rename", [False, True])
async def test_cli_first_prompt_gets_a_background_title(client, available, live, monkeypatch, source, rename):
    cli_http = external(create(client, ("cli:connect",))["secret"])
    chat_id, runner, _ = connect(cli_http)
    started, release = asyncio.Event(), asyncio.Event()

    async def generate(*_args):
        started.set()
        await release.wait()
        return "Inspect NAS storage"

    title = AsyncMock(side_effect=generate)
    monkeypatch.setattr(live.gateway, "chat_title", title)
    text = "Can you help me check the available storage on my NAS?"
    message_id = uuid4()
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://backend.test") as http:
        browser_headers = dict(client.headers)
        cli_headers = {**dict(cli_http.headers), "X-Denkzeug-Runner": runner}
        if source == "terminal":
            path = f"{BASE}/sessions/{chat_id}/turns"
            headers, payload, status = cli_headers, {"id": str(message_id), "text": text}, 200
        else:
            path = f"/api/chats/{chat_id}/messages"
            headers, payload, status = browser_headers, {"message_id": message_id.hex, "text": text}, 202
        chat_path = f"/api/chats/{chat_id}"
        first = await asyncio.wait_for(http.post(path, headers=headers, json=payload), timeout=2)
        assert first.status_code == status, first.text
        task = next(task for task in asyncio.all_tasks() if task.get_name() == f"chat-title-{chat_id}")
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            assert (await http.get(chat_path, headers=browser_headers)).json()["chat"]["title"] == text
            retry = await http.post(path, headers=headers, json=payload)
            assert retry.status_code == status and retry.json()["turn_id"] == first.json()["turn_id"]
            if rename:
                updated = await http.patch(chat_path, headers=browser_headers, json={"title": "My NAS"})
                assert updated.status_code == 200, updated.text
        finally:
            release.set()
            await asyncio.wait_for(task, timeout=2)
        snapshot = (await http.get(chat_path, headers=browser_headers)).json()
        assert snapshot["chat"]["title"] == ("My NAS" if rename else "Inspect NAS storage")
        assert [message["content"] for message in snapshot["messages"]] == [text]
    title.assert_awaited_once()
    assert title.await_args.args[::2] == (MODEL, text)


async def test_cli_title_refines_once_after_three_successful_turns(client, available, db, live, monkeypatch):
    cli_http = external(create(client, ("cli:connect",))["secret"])
    chat_id, runner, _ = connect(cli_http)
    title = AsyncMock(side_effect=["Inspect NAS storage", "Plan NAS storage upgrade"])
    monkeypatch.setattr(live.gateway, "chat_title", title)
    spawn = Mock(wraps=cli_sessions.spawn)
    tasks: list[asyncio.Task[None]] = []

    def track(*args, **kwargs):
        task = spawn(*args, **kwargs)
        tasks.append(task)
        return task

    monkeypatch.setattr(cli_sessions, "spawn", track)
    headers = {**dict(cli_http.headers), "X-Denkzeug-Runner": runner}
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://backend.test", headers=headers
    ) as http:
        for index, flags in enumerate(({}, {"error": True}, {}, {"interrupted": True}, {}, {})):
            start = await http.post(
                f"{BASE}/sessions/{chat_id}/turns", json={"id": str(uuid4()), "text": f"Question {index}"}
            )
            assert start.is_success, start.text
            events_path = f"{BASE}/sessions/{chat_id}/turns/{start.json()['turn_id']}/events"
            events = [
                {"seq": 1, "type": "delta", "text": f"Reply {index}"},
                {"seq": 2, "type": "finish", **flags},
            ]
            # A lost acknowledgement must not schedule another refinement.
            for _ in range(2):
                response = await http.post(events_path, json={"events": events})
                assert response.json() == {"ack": 2}
            if tasks:
                await asyncio.wait_for(asyncio.gather(*tasks), timeout=2)
                tasks.clear()
            assert title.await_count == (1 if index < 4 else 2)
    assert spawn.call_count == 4
    assert db.get_chat(chat_id)["title"] == "Plan NAS storage upgrade"
    transcript = json.loads(title.await_args.args[2])
    assert [entry["content"] for entry in transcript if entry["role"] == "assistant"] == [
        "Reply 0",
        "Reply 2",
        "Reply 4",
    ]


def test_browser_settings_and_image_handoff(client, available):
    http = external(create(client, ("cli:connect",))["secret"])
    chat_id, runner, _ = connect(http)
    chat = f"/api/chats/{chat_id}"
    poll = f"{BASE}/sessions/{chat_id}/poll?idle=true"
    headers = {"X-Denkzeug-Runner": runner}
    buffer = BytesIO()
    Image.new("RGB", (1, 1), "red").save(buffer, format="PNG")
    png = buffer.getvalue()
    image = client.post(f"{chat}/attachments", content=png, headers={"Content-Type": "image/png"}).json()
    document = client.post(
        f"{chat}/attachments", content=b"local file?", headers={"Content-Type": "text/plain"}
    ).json()
    payload = {"attachment_ids": [image["id"]], "message_id": uuid4().hex}
    assert client.post(f"{chat}/messages", json=payload).status_code == 422
    selection = {"model": MODEL, "reasoning": "low"}
    assert client.patch(chat, json={"cli_selection": selection}).status_code == 409
    assert (
        http.post(
            poll,
            headers=headers,
            json={
                "settings": {
                    "model": MODEL,
                    "reasoning": "off",
                    "models": [{"id": MODEL, "name": "Vision", "images": True, "efforts": ["off", "low"]}],
                    "tools": ["read"],
                    "tool_previews": False,
                    "server_host": "denkzeug.test",
                    "device_host": "lab-01",
                }
            },
        ).json()
        == {}
    )
    assert (
        client.patch(chat, json={"cli_selection": {"model": "unregistered", "reasoning": "low"}}).status_code
        == 422
    )
    assert client.patch(chat, json={"agent_id": "different"}).status_code == 409
    changed = client.patch(chat, json={"cli_selection": selection})
    assert changed.status_code == 200, changed.text
    assert changed.json()["cli"]["selection_pending"]
    assert client.post(f"{chat}/messages", json=payload).status_code == 409
    assert http.post(poll, headers=headers).json() == {}  # Legacy poll never receives new commands.
    selected = http.post(poll, headers=headers, json={}).json()["selection"]
    assert {key: selected[key] for key in selection} == selection
    assert (
        http.post(
            poll, headers=headers, json={"selection_result": {"id": selected["id"], "applied": True}}
        ).json()
        == {}
    )
    assert not client.get(chat).json()["chat"]["cli"]["selection_pending"]
    assert client.post(f"{chat}/messages", json={"attachment_ids": [document["id"]]}).status_code == 422
    assert client.post(f"{chat}/messages", json={"attachment_ids": ["other-chat-upload"]}).status_code == 422
    sent = client.post(f"{chat}/messages", json=payload)
    assert sent.status_code == 202, sent.text
    assert client.post(f"{chat}/messages", json=payload).json()["created"] is False
    assert sent.json()["message"]["meta"]["attachments"][0]["id"] == image["id"]
    assert client.patch(chat, json={"cli_selection": selection}).status_code == 409
    assert http.post(poll, headers=headers).json() == {}
    expected = {
        "prompt": {
            "turn_id": sent.json()["turn_id"],
            "text": "",
            "images": [{"type": "image", "mimeType": "image/png", "data": base64.b64encode(png).decode()}],
        }
    }
    assert http.post(poll, headers=headers, json={}).json() == expected
    assert http.delete(poll.split("?")[0].removesuffix("/poll"), headers=headers).status_code == 204
    saved = client.get(chat).json()["chat"]["cli"]
    assert not saved["connected"] and saved["runtime"]["server_host"] == "denkzeug.test"
    assert saved["runtime"]["tools"] == ["read"]
    row = next(item for item in client.get("/api/chats").json()["chats"] if item["id"] == chat_id)
    assert row["cli_origin"] == {"server_host": "denkzeug.test", "device_host": "lab-01"}
    assert row["cli"] is None


def test_local_tool_previews_survive_live_and_saved_chat_snapshots(client, available):
    http = external(create(client, ("cli:connect",))["secret"])
    chat_id, runner, boot = connect(http)
    assert boot["supports_tool_details"] is True
    path = f"{BASE}/sessions/{chat_id}/turns"
    headers = {"X-Denkzeug-Runner": runner}
    response = http.post(path, headers=headers, json={"id": str(uuid4()), "text": "Run a check"})
    assert response.status_code == 200, response.text
    events_path = f"{path}/{response.json()['turn_id']}/events"

    def send(*events: dict[str, Any]) -> httpx.Response:
        return http.post(events_path, headers=headers, json={"events": events})

    start = {"seq": 1, "type": "tool", "name": "bash", "call_id": "check"}
    args = {"command": "git status --short", "timeout": 10}
    assert send({**start, "args": {"command": "x" * 2001}}).status_code == 422
    assert send({**start, "name": "remote_echo", "args": args}).status_code == 422
    assert send({**start, "args": args}).json() == {"ack": 1}
    steps = client.get(f"/api/chats/{chat_id}").json()["active_turn"]["steps"]
    assert len(steps) == 1
    assert steps[0]["args"] == args and steps[0]["ok"] is None

    done = {**start, "seq": 2, "type": "tool_done", "error": True, "text": "Not a git repository"}
    legacy = {"type": "tool", "name": "read", "call_id": "private"}
    remaining = (done, {**legacy, "seq": 3}, {**legacy, "seq": 4, "type": "tool_done"})
    for _ in range(2):
        assert send(*remaining).json() == {"ack": 4}
    steps = client.get(f"/api/chats/{chat_id}").json()["active_turn"]["steps"]
    assert len(steps) == 2
    assert steps[0]["args"] == args and steps[0]["ok"] is False
    assert steps[0]["result"] == "Not a git repository"
    assert steps[1]["args"] is None and steps[1]["result"] == "" and steps[1]["ok"] is True

    assert send(
        {"seq": 5, "type": "delta", "text": "Check complete"}, {"seq": 6, "type": "finish"}
    ).json() == {"ack": 6}
    saved = client.get(f"/api/chats/{chat_id}").json()["messages"][-1]
    assert saved["content"] == "Check complete" and saved["meta"]["steps"][:2] == steps


def test_resume_fences_ownership_and_stops_expired_turn(client, db, available):
    key = create(client, ("cli:connect",))
    http = external(key["secret"])
    session_id = str(uuid4())
    chat_id, runner, _ = connect(http, browser=False, session_id=session_id)
    path = f"{BASE}/sessions/{chat_id}"
    headers = {"X-Denkzeug-Runner": runner}
    assert client.post(f"/api/chats/{chat_id}/messages", json={"text": "Denied"}).status_code == 409
    result = http.post(f"{path}/turns", headers=headers, json={"id": str(uuid4()), "text": "Terminal prompt"})
    assert result.status_code == 200, result.text
    turn_id = result.json()["turn_id"]
    other = {"runner_id": str(uuid4()), "session_id": session_id, "resume": True}
    assert http.get(path).json() == {"session_id": session_id}
    assert client.get(path).status_code == 403
    assert http.get(f"{BASE}/sessions/ch_000000000000").status_code == 404
    different_key = external(create(client, ("cli:connect",))["secret"])
    assert different_key.get(path).status_code == 404
    assert different_key.post(f"{BASE}/sessions", json=other).status_code == 404
    assert http.post(f"{BASE}/sessions", json=other).status_code == 409
    db.execute("UPDATE cli_chats SET connected_until=? WHERE chat_id=?", (time.time() - 1, chat_id))
    stopped = client.post(f"/api/chats/{chat_id}/stop", json={"turn_id": turn_id})
    assert stopped.status_code == 200 and stopped.json()["active_turn"] is None
    assert http.post(f"{BASE}/sessions", json=other).json()["chat_id"] == chat_id
    assert http.post(f"{path}/poll", headers=headers).status_code == 409


def test_tool_and_output_allowlists(client, available, gateway, monkeypatch):
    gateway.file_targets = [
        {"name": "remote", "host": "https://example.test/mcp"},
        {"name": "shell", "host": "", "transport": "stdio"},
    ]
    schema = {"type": "object", "properties": {}}
    gateway.tools[""] = [
        {"name": "remote_echo", "server": "remote", "inputSchema": schema},
        {"name": "shell_execute", "server": "shell", "inputSchema": schema},
        {"name": "read", "server": "remote", "inputSchema": schema},
        {"name": "remote_ungranted", "server": "remote", "inputSchema": schema},
    ]
    res = client.post(
        "/api/tokens",
        json={
            "name": "Scoped CLI",
            "grants": [
                {"scope": "cli:connect", "resources": None},
                {
                    "scope": "cli:tools",
                    "resources": ["remote_echo", "shell_execute", "read", "publish_output", "read_output"],
                },
            ],
        },
    )
    assert res.status_code == 201, res.text
    http = external(res.json()["secret"])
    chat_id, runner, boot = connect(http)
    assert [tool["name"] for tool in boot["tools"]] == ["remote_echo"]
    assert boot["output_actions"] == ["publish_output", "read_output"]
    path = f"{BASE}/sessions/{chat_id}"
    headers = {"X-Denkzeug-Runner": runner}
    turn_id = http.post(f"{path}/turns", headers=headers, json={"id": str(uuid4()), "text": "hello"}).json()[
        "turn_id"
    ]
    path += f"/turns/{turn_id}"
    calls = []

    async def remote(tool, target, args):
        calls.append((tool, target, args))
        return {"content": [{"type": "text", "text": "tool-result"}], "_meta": {"private": "ignored"}}

    monkeypatch.setattr(cli.gateway, "cli_tool", remote)
    for name in ("shell_execute", "read", "remote_ungranted"):
        assert (
            http.post(f"{path}/tools", headers=headers, json={"tool": name, "call_id": name}).status_code
            == 403
        )
    for _ in range(2):
        result = http.post(f"{path}/tools", headers=headers, json={"tool": "remote_echo", "call_id": "same"})
        assert result.json() == {"content": [{"type": "text", "text": "tool-result"}], "isError": False}
    assert calls == [("remote_echo", "remote", {})]
    publish = {
        "title": "Local output",
        "request_id": "publication-1",
        "files": [
            {
                "name": "note.txt",
                "mime_type": "text/plain",
                "role": "file",
                "data": base64.b64encode(b"Hello").decode(),
            }
        ],
    }
    result = http.post(f"{path}/outputs", headers=headers, json=publish)
    assert result.status_code == 200, result.text
    assert (
        http.post(f"{path}/outputs/read", headers=headers, json={}).json()["outputs"][0]["id"]
        == result.json()["id"]
    )
    snapshot = client.get(f"/api/chats/{chat_id}").json()
    assert snapshot["outputs"][0]["title"] == "Local output"
    assert snapshot["active_turn"]["steps"][0]["name"] == "remote_echo"


def test_only_gateway_reviewed_stdio_tools_are_bridged(client, available, gateway, monkeypatch):
    gateway.file_targets = [
        {
            "name": "brave-search",
            "host": "",
            "transport": "stdio",
            "cli_stdio_tools": ["brave_web_search"],
        },
        {"name": "impostor", "host": "", "transport": "stdio"},
    ]
    schema = {"type": "object", "properties": {"query": {"type": "string"}}}
    brave = "brave-search_brave_web_search"
    blocked = ("brave-search_exec", "impostor_brave_web_search")
    gateway.tools[""] = [
        {"name": name, "server": name.split("_", 1)[0], "inputSchema": schema} for name in (brave, *blocked)
    ]
    calls = []

    async def remote(tool, target, args):
        calls.append((tool, target, args))
        return {"content": [{"type": "text", "text": "Search result"}]}

    monkeypatch.setattr(cli.gateway, "cli_tool", remote)
    no_tools = external(create(client, ("cli:connect",))["secret"])
    assert connect(no_tools)[2]["tools"] == []
    http = external(create(client, ("cli:connect", "cli:tools"))["secret"])
    chat_id, runner, boot = connect(http)
    assert [tool["name"] for tool in boot["tools"]] == [brave]
    path = f"{BASE}/sessions/{chat_id}"
    headers = {"X-Denkzeug-Runner": runner}
    turn_id = http.post(f"{path}/turns", headers=headers, json={"id": str(uuid4()), "text": "Search"}).json()[
        "turn_id"
    ]
    path += f"/turns/{turn_id}/tools"
    for name in blocked:
        assert http.post(path, headers=headers, json={"tool": name, "call_id": "blocked"}).status_code == 403
    args = {"query": "Denkzeug releases"}
    result = http.post(path, headers=headers, json={"tool": brave, "call_id": "brave", "arguments": args})
    assert result.json() == {"content": [{"type": "text", "text": "Search result"}], "isError": False}
    assert calls == [(brave, "brave-search", args)]


def test_model_proxy_keeps_gateway_identity_private(client, available, monkeypatch):
    seen = []
    monkeypatch.setattr(settings, "gateway_admin_token", "test-gateway-admin")
    monkeypatch.setattr(cli.gateway, "base_url", "http://gateway-admin.test:4002")

    async def upstream(request):
        seen.append(request)
        if request.headers.get("authorization") != "Bearer test-gateway-admin":
            return httpx.Response(401)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=('data: {"type":"error","errorMessage":"private upstream diagnostic"}\n\n'),
        )

    transport = httpx.MockTransport(upstream)
    monkeypatch.setattr(cli, "shared", lambda: httpx.AsyncClient(transport=transport))
    token = create(client, ("cli:connect",))
    http = external(token["secret"])
    chat_id, runner, _ = connect(http)
    path = f"{BASE}/sessions/{chat_id}"
    headers = {"X-Denkzeug-Runner": runner}
    turn_id = http.post(f"{path}/turns", headers=headers, json={"id": str(uuid4()), "text": "hello"}).json()[
        "turn_id"
    ]
    headers["X-Denkzeug-Turn"] = turn_id
    body = {"model": "unauthorized", "context": {"messages": []}}
    assert http.post(f"{path}/v1/messages", headers=headers, json=body).status_code == 403
    assert not seen
    body["model"] = MODEL
    result = http.post(f"{path}/v1/messages", headers=headers, json=body)
    assert result.status_code == 200 and "private upstream diagnostic" not in result.text
    assert "test-gateway-admin" not in result.text
    assert "could not complete" in result.text and len(seen) == 1
    assert seen[0].url == "http://gateway-admin.test:4002/v1/messages"
    assert not ({"x-denkzeug-turn", "x-denkzeug-runner"} & set(seen[0].headers))


@pytest.mark.parametrize("mode", ["provider", "gateway", "stream", "recovered", "stopped"])
def test_cli_model_diagnostics_survive_sync_without_raw_provider_data(client, available, monkeypatch, mode):
    calls = 0

    async def upstream(request):
        nonlocal calls
        calls += 1
        if mode == "gateway":
            return httpx.Response(503, text="PRIVATE_GATEWAY_BODY")
        if mode == "stream":
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=": opened\n\n")
        event = (
            {"type": "done", "usage": {"input": 10}}
            if calls > 1
            else {
                "type": "error",
                "reason": "error",
                "usage": {"input": 0},
                "errorMessage": "PRIVATE_PROVIDER_BODY",
                "modelDiagnostic": {
                    "provider": "copilot",
                    "api": "openai-completions",
                    "upstream_status": 400,
                    "code": "invalid_request_body",
                    "field": "tools[0].function.parameters",
                    "effective_thinking": "medium",
                    "raw_body": "PRIVATE_PROVIDER_BODY",
                },
            }
        )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=f"data: {json.dumps(event)}\n\n"
        )

    transport = httpx.MockTransport(upstream)
    monkeypatch.setattr(cli, "shared", lambda: httpx.AsyncClient(transport=transport))
    http = external(create(client, ("cli:connect",))["secret"])
    chat_id, runner, _ = connect(http)
    path = f"{BASE}/sessions/{chat_id}"
    headers = {"X-Denkzeug-Runner": runner}
    turn_id = http.post(f"{path}/turns", headers=headers, json={"id": str(uuid4()), "text": "hello"}).json()[
        "turn_id"
    ]
    events_url = f"{path}/turns/{turn_id}/events"
    seq = 1
    if mode == "provider":
        for event_type in ("tool", "tool_done"):
            event = {"seq": seq, "type": event_type, "name": "write", "call_id": "local"}
            assert http.post(events_url, headers=headers, json={"events": [event]}).status_code == 200
            seq += 1
    model_headers = {**headers, "X-Denkzeug-Turn": turn_id}
    body = {"model": MODEL, "context": {"messages": []}, "options": {"reasoning": "high"}}
    response = http.post(f"{path}/v1/messages", headers=model_headers, json=body)
    assert response.status_code == (502 if mode == "gateway" else 200)
    assert "PRIVATE_" not in response.text
    if mode == "recovered":
        assert http.post(f"{path}/v1/messages", headers=model_headers, json=body).status_code == 200
    finished = {"seq": seq, "type": "finish", "error": mode != "recovered", "interrupted": mode == "stopped"}
    assert http.post(events_url, headers=headers, json={"events": [finished]}).status_code == 200

    inspected = client.get(f"/api/chat-inspection/sessions/{turn_id}/events", params={"include_data": True})
    assert inspected.status_code == 200, inspected.text
    assert "PRIVATE_" not in inspected.text
    records = [e["model_diagnostic"] for e in inspected.json()["events"] if e["type"] == "model_diagnostic"]
    assert len(records) == 1
    record = records[0]
    assert record["id"] == turn_id
    assert record["model"] == MODEL
    assert record["requested_thinking"] == "high"
    assert record["tools_started"] == (mode == "provider")
    if mode == "gateway":
        assert record["stage"] == "gateway" and record["gateway_status"] == 503
        assert "upstream_status" not in record
    elif mode == "stream":
        assert record["stage"] == "stream"
    else:
        assert record["stage"] == "provider"
        assert record["provider"] == "copilot" and record["upstream_status"] == 400
        assert record["code"] == "invalid_request_body" and record["effective_thinking"] == "medium"
        assert record["field"] == "tools[0].function.parameters"

    snapshot = client.get(f"/api/chats/{chat_id}")
    assert "PRIVATE_" not in snapshot.text
    answer = snapshot.json()["messages"][-1]
    if mode in {"recovered", "stopped"}:
        assert "model_diagnostic" not in answer["meta"]
    else:
        assert answer["meta"]["model_diagnostic"] == record
        assert answer["meta"]["error"] == answer["content"]
        if mode == "provider":
            assert "HTTP 400 invalid_request_body" in answer["content"]
            assert "check completed work before retrying" in answer["content"]


def test_saved_agent_delegates_with_no_hosted_local_tools(client, db, available, monkeypatch):
    from nautionette_backend.routers import chats

    monkeypatch.setattr(chats, "spawn", lambda coroutine, **kwargs: coroutine.close())
    child = client.post("/api/agents", json={"name": "CLI child"}).json()
    root = client.post("/api/agents", json={"name": "CLI root", "allowed_subagents": [child["id"]]}).json()
    key = create(client, ("cli:connect", "cli:tools"))
    http = external(key["secret"])
    assert root["id"] in {agent["id"] for agent in http.get(f"{BASE}/agents").json()["agents"]}
    chat_id, runner, boot = connect(http, agent_id=root["id"])
    assert {tool["name"] for tool in boot["tools"]} == {
        "list_subagents",
        "call_subagent",
        "wait_for_subagent",
    }
    path = f"{BASE}/sessions/{chat_id}"
    headers = {"X-Denkzeug-Runner": runner}
    turn_id = http.post(
        f"{path}/turns", headers=headers, json={"id": str(uuid4()), "text": "Delegate"}
    ).json()["turn_id"]
    path += f"/turns/{turn_id}/tools"
    response = http.post(
        path,
        headers=headers,
        json={
            "tool": "call_subagent",
            "call_id": "delegate-1",
            "arguments": {"agent_id": child["id"], "text": "Find facts"},
        },
    )
    assert response.status_code == 200 and not response.json()["isError"], response.text
    result = json.loads(response.json()["content"][0]["text"])
    job = json.loads(db.one("SELECT job FROM chat_turns WHERE id=?", (result["turn_id"],))["job"])
    assert job["cli_restricted"] and job["agent_set"] == "default"
    assert job["tools"] == job["project_ids"] == job["packages"] == []
    assert client.delete(f"/api/tokens/{key['token']['id']}").status_code == 200
    assert cli_sessions.key_inactive(result["turn_id"])


def test_cli_policy_is_registered_and_no_browser_prompt_by_default():
    assert cli_sessions.Connect(session_id=uuid4(), runner_id=uuid4()).browser is False
    from nautionette_backend.api_policy import validate_routes

    validate_routes(main.app)
