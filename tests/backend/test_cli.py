"""External runner contract, tested through the real account boundary and chat store."""

import base64
import json
import time
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from nautionette_backend import cli_sessions, main
from nautionette_backend.routers import cli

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
    assert client.get(f"/api/chats/{chat_id}").json()["chat"]["cli"] == {
        "connected": True,
        "browser_enabled": True,
        "device_name": key["token"]["name"],
    }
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
    assert http.post(f"{BASE}/sessions", json=other).status_code == 409
    assert (
        external(create(client, ("cli:connect",))["secret"]).post(f"{BASE}/sessions", json=other).status_code
        == 404
    )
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

    async def upstream(request):
        seen.append(request)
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
    assert "could not complete" in result.text and len(seen) == 1
    assert not ({"authorization", "x-denkzeug-turn", "x-denkzeug-runner"} & set(seen[0].headers))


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
