"""Installer origin pinning and the two-party CLI credential exchange."""

import base64
import json
import time

import pytest
from fastapi.testclient import TestClient
from nautionette_backend import cli_pairing, cli_tools, main
from nautionette_backend.auth_store import digest
from nautionette_backend.config import settings
from nautionette_backend.routers import cli

from .test_account_privacy_integration import member as member
from .test_api_keys import create, external
from .test_cli import available as available
from .test_cli import connect

pytestmark = pytest.mark.usefixtures("backend")

BASE = "/api/cli/v1/device"


def start(http):
    result = http.post(f"{BASE}/start", json={"name": "My terminal"})
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "no-store"
    return result.json()


def test_instance_installer_uses_configured_origin_not_request_headers(anonymous, tmp_path, monkeypatch):
    origin = "https://self-hosted.example:8443"
    monkeypatch.setattr(cli, "INSTALLERS", tmp_path)
    monkeypatch.setattr(settings, "public_url", origin)
    for filename in ("install.sh", "install.ps1"):
        (tmp_path / filename).write_text("const origin='@@INSTANCE_ORIGIN@@';\n")
        path = f"/{filename}"
        headers = {"Host": "other.example", "X-Forwarded-Host": "untrusted.example"}
        response = anonymous.get(path, headers=headers)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert base64.b64decode(response.text.split("'", 2)[1]).decode() == origin
        assert anonymous.head(path, headers=headers).content == b""
    monkeypatch.setattr(settings, "public_url", "")
    assert anonymous.get("/install.sh").status_code == 503


def test_browser_signin_csrf_review_and_single_claim(anonymous, client, db, monkeypatch):
    origin = "https://self-hosted.example"
    monkeypatch.setattr(settings, "public_url", origin)
    browser = TestClient(main.app, base_url=origin)
    device = start(anonymous)
    visible, private = device["user_code"], device["device_code"]
    body = {"user_code": visible}
    poll = {"device_code": private}
    assert visible not in json.dumps(db.query("SELECT * FROM cli_pairings"))
    assert private not in json.dumps(db.query("SELECT * FROM cli_pairings"))
    assert anonymous.post(f"{BASE}/review", json=body).status_code == 401
    assert anonymous.post(f"{BASE}/token", json={"device_code": visible}).status_code == 422
    assert anonymous.post(f"{BASE}/token", json=poll).json() == {"status": "pending"}
    assert anonymous.post(f"{BASE}/token", json=poll).status_code == 429
    login = browser.post(
        "/api/auth/login",
        headers={"Origin": origin},
        json={"username": "admin", "password": "a correct horse battery staple for tests"},
    )
    assert login.status_code == 200, login.text
    assert browser.post(f"{BASE}/review", json=body).status_code == 403
    headers = {"Origin": origin, "X-CSRF-Token": login.json()["csrf_token"]}
    review = browser.post(f"{BASE}/review", json={"user_code": visible.lower()}, headers=headers)
    assert review.status_code == 200, review.text
    assert [item["scope"] for item in review.json()["permissions"]] == list(cli_pairing.SCOPES_REQUESTED)
    assert review.json()["name"] == "My terminal" and private not in review.text
    assert {tool["name"] for tool in review.json()["tools"]} == set(cli_tools.WORKSPACE_ACTIONS)
    selected = {**body, "approve": True, "tool_names": ["read_output"]}
    assert browser.post(f"{BASE}/decide", json={**body, "approve": True}, headers=headers).status_code == 422
    assert (
        browser.post(
            f"{BASE}/decide",
            json=selected,
            headers={**headers, "Origin": "https://evil.test"},
        ).status_code
        == 403
    )
    key_only = external(create(client, ("cli:connect",))["secret"])
    assert key_only.post(f"{BASE}/decide", json=selected).status_code == 403
    approval = browser.post(f"{BASE}/decide", json=selected, headers=headers)
    assert approval.json() == {"approved": True}
    assert browser.post(f"{BASE}/decide", json=selected, headers=headers).status_code == 404
    assert not db.one("SELECT id FROM api_keys WHERE name LIKE 'CLI%'")
    db.execute("UPDATE cli_pairings SET poll_after=0")
    claimed = anonymous.post(f"{BASE}/token", json=poll)
    assert claimed.headers["cache-control"] == "no-store" and claimed.json()["status"] == "approved"
    paired = external(claimed.json()["key"])
    assert paired.get("/api/cli/v1/agents").status_code == 200
    assert paired.get("/api/settings").status_code == 403
    assert anonymous.post(f"{BASE}/token", json=poll).status_code == 404
    saved = db.one("SELECT * FROM api_keys WHERE name='CLI · My terminal'")
    assert saved["secret_hash"] == digest(claimed.json()["key"])
    assert json.loads(saved["grants"]) == [
        {"scope": "cli:connect", "resources": None},
        {"scope": "cli:tools", "resources": ["read_output"]},
    ]
    assert client.delete(f"/api/tokens/{saved['id']}").status_code == 200
    assert paired.get("/api/cli/v1/agents").status_code == 401


@pytest.mark.usefixtures("available")
def test_review_and_approval_share_cli_tool_rules(client, anonymous, db, gateway):
    gateway.file_targets = [
        {"name": "remote", "host": "https://example.test/mcp"},
        {"name": "backend", "host": "https://backend.test/mcp"},
        {"name": "shell", "host": "", "transport": "stdio"},
        {"name": "brave-search", "host": "", "transport": "stdio", "cli_stdio_tools": ["brave_web_search"]},
    ]
    schema = {"type": "object", "properties": {}}
    gateway.tools[""] = [
        {"name": name, "server": server, "inputSchema": schema}
        for server, name in [
            ("remote", "remote_echo"),
            ("remote", "remote_summary"),
            ("remote", "read"),
            ("shell", "shell_execute"),
            ("brave-search", "brave-search_brave_web_search"),
            ("brave-search", "brave-search_exec"),
            ("backend", "backend_get_settings"),
            ("backend", "backend_list_workflows"),
            ("backend", "backend_call_subagent"),
        ]
    ]
    device = start(anonymous)
    code = {"user_code": device["user_code"]}
    review = client.post(f"{BASE}/review", json=code)
    assert review.status_code == 200, review.text
    tools = review.json()["tools"]
    assert {tool["name"] for tool in tools} == {
        "remote_echo",
        "remote_summary",
        "brave-search_brave_web_search",
        "backend_list_workflows",
        *cli_tools.WORKSPACE_ACTIONS,
    }
    assert all(set(tool) == {"name", "server", "title", "description"} for tool in tools)
    for name in (
        "unknown",
        "read",
        "shell_execute",
        "brave-search_exec",
        "backend_get_settings",
        "backend_call_subagent",
    ):
        refused = client.post(f"{BASE}/decide", json={**code, "approve": True, "tool_names": [name]})
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "device_tools_changed"
    gateway.tools[""] = [tool for tool in gateway.tools[""] if tool["name"] != "remote_summary"]
    gateway.tools[""].append({"name": "remote_new", "server": "remote", "inputSchema": schema})
    stale = client.post(f"{BASE}/decide", json={**code, "approve": True, "tool_names": ["remote_summary"]})
    assert stale.status_code == 409, stale.text
    assert db.one("SELECT state FROM cli_pairings")["state"] == "pending"
    selected = ["read_output", "remote_echo"]
    approval = client.post(f"{BASE}/decide", json={**code, "approve": True, "tool_names": selected})
    assert approval.status_code == 200, approval.text
    claim = anonymous.post(f"{BASE}/token", json={"device_code": device["device_code"]})
    assert claim.json()["status"] == "approved"
    _, _, boot = connect(external(claim.json()["key"]))
    assert [tool["name"] for tool in boot["tools"]] == ["remote_echo"]
    assert boot["output_actions"] == ["read_output"]


@pytest.mark.usefixtures("available")
def test_member_review_shows_shared_tools_but_each_agent_keeps_its_own_selection(client, member, db, gateway):
    gateway.file_targets = [{"name": "remote", "host": "https://example.test/mcp"}]
    gateway.tools[""] = [
        {"name": name, "server": "remote", "inputSchema": {"type": "object"}}
        for name in ("remote_allowed", "remote_agent_only", "remote_account_only")
    ]
    child = client.post("/api/agents", json={"name": "Child", "config": {"tools": []}}).json()["id"]
    agent = client.post(
        "/api/agents",
        json={
            "name": "Shared",
            "allowed_subagents": [child],
            "config": {"tools": ["remote_allowed", "remote_agent_only", "call_subagent", "read_output"]},
        },
    ).json()["id"]
    device = start(member)
    code = {"user_code": device["user_code"]}
    assert member.post(f"{BASE}/review", json=code).json()["tools"] == []
    for kind, resource in [
        ("agent", agent),
        ("tool", "remote_allowed"),
        ("tool", "remote_account_only"),
        ("tool", "read_output"),
        ("tool", "call_subagent"),
    ]:
        db.execute("INSERT INTO access_grants VALUES(?,?,'member',?)", (kind, resource, time.time()))
    review = member.post(f"{BASE}/review", json=code)
    assert {tool["name"] for tool in review.json()["tools"]} == {
        "remote_allowed",
        "remote_account_only",
        "read_output",
    }
    db.execute("INSERT INTO access_grants VALUES('agent',?,'member',?)", (child, time.time()))
    review = member.post(f"{BASE}/review", json=code)
    assert {tool["name"] for tool in review.json()["tools"]} == {
        "remote_allowed",
        "remote_account_only",
        "read_output",
        "call_subagent",
    }
    db.execute("DELETE FROM access_grants WHERE kind='tool' AND resource_id='remote_allowed'")
    stale = member.post(f"{BASE}/decide", json={**code, "approve": True, "tool_names": ["remote_allowed"]})
    assert stale.status_code == 409, stale.text
    selected = ["remote_account_only", "read_output", "call_subagent"]
    approved = member.post(f"{BASE}/decide", json={**code, "approve": True, "tool_names": selected})
    assert approved.status_code == 200, approved.text
    claim = member.post(f"{BASE}/token", json={"device_code": device["device_code"]})
    _, _, boot = connect(external(claim.json()["key"]), agent_id=agent)
    assert [tool["name"] for tool in boot["tools"]] == ["call_subagent"]
    assert boot["output_actions"] == ["read_output"]


def test_admin_can_authorize_live_search_with_narrow_global_and_agent_defaults(
    client, db, gateway, live, monkeypatch
):
    db.set_setting("default_tools", [])
    assert (
        client.post("/api/agents", json={"name": "Strict agent", "config": {"tools": []}}).status_code == 201
    )
    gateway.file_targets = [
        {"name": "brave-search", "host": "", "transport": "stdio", "cli_stdio_tools": ["brave_web_search"]},
        {"name": "disconnected", "host": "https://disconnected.test/mcp"},
    ]
    search = "brave-search_brave_web_search"

    async def discover(target):
        if target == "disconnected":
            from .fakes import http_error

            raise http_error(401, "credentials expired")
        assert target == "brave-search"
        return [{"name": search, "server": target, "inputSchema": {"type": "object"}}]

    monkeypatch.setattr(live.gateway, "cli_tool_list", discover)
    device = start(client)
    code = {"user_code": device["user_code"]}
    review = client.post(f"{BASE}/review", json=code).json()
    assert review["remote_tools_unavailable"] is True
    assert {tool["name"] for tool in review["tools"]} == {search, *cli_tools.WORKSPACE_ACTIONS}
    decision = client.post(f"{BASE}/decide", json={**code, "approve": True, "tool_names": [search]})
    assert decision.status_code == 200, decision.text


def test_pairing_handles_large_selections_without_a_wildcard(client, db, gateway):
    gateway.file_targets = [{"name": "remote", "host": "https://example.test/mcp"}]
    names = [f"remote_tool_{i:03d}_with_a_long_name" for i in range(150)]
    gateway.tools[""] = [
        {"name": name, "server": "remote", "inputSchema": {"type": "object"}} for name in names
    ]
    device = start(client)
    code = {"user_code": device["user_code"]}
    review = client.post(f"{BASE}/review", json=code)
    selected = sorted(tool["name"] for tool in review.json()["tools"])
    assert set(selected) == set(names) | set(cli_tools.WORKSPACE_ACTIONS)
    approval = client.post(f"{BASE}/decide", json={**code, "approve": True, "tool_names": selected})
    assert approval.status_code == 200, approval.text
    grants = json.loads(db.one("SELECT grants FROM cli_pairings")["grants"])
    assert grants[-1] == {"scope": "cli:tools", "resources": selected}


def test_unavailable_catalog_does_not_prevent_limited_pairing(client, gateway):
    gateway.file_targets = [{"name": "remote", "host": "https://example.test/mcp"}]
    del gateway.tools[""]
    device = start(client)
    code = {"user_code": device["user_code"]}
    review = client.post(f"{BASE}/review", json=code)
    assert review.status_code == 200, review.text
    assert review.json()["remote_tools_unavailable"] is True
    assert {tool["name"] for tool in review.json()["tools"]} == set(cli_tools.WORKSPACE_ACTIONS)
    assert (
        client.post(
            f"{BASE}/decide", json={**code, "approve": True, "tool_names": ["remote_echo"]}
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"{BASE}/decide", json={**code, "approve": True, "tool_names": ["read_output"]}
        ).status_code
        == 200
    )


def test_unredeemed_legacy_wildcard_approval_is_rejected(client, anonymous, db):
    device = start(anonymous)
    body = {"user_code": device["user_code"], "approve": True, "tool_names": ["read_output"]}
    assert client.post(f"{BASE}/decide", json=body).status_code == 200
    db.execute(
        "UPDATE cli_pairings SET grants=?",
        (
            json.dumps(
                [
                    {"scope": "cli:connect", "resources": None},
                    {"scope": "cli:tools", "resources": None},
                ]
            ),
        ),
    )
    assert anonymous.post(f"{BASE}/token", json={"device_code": device["device_code"]}).json() == {
        "status": "denied"
    }
    assert not db.one("SELECT id FROM api_keys")


@pytest.mark.parametrize("action", ["denied", "logout", "expired", "no_tools"])
def test_pairing_state_is_fenced(client, anonymous, db, action):
    device = start(anonymous)
    decision = client.post(
        f"{BASE}/decide",
        json={"user_code": device["user_code"], "approve": action != "denied", "tool_names": []},
    )
    assert decision.status_code == 200, decision.text
    if action == "expired":
        db.execute("UPDATE cli_pairings SET expires_at=?", (time.time() - 1,))
    if action == "logout":
        assert client.post("/api/auth/logout", json={}).status_code == 200
    result = anonymous.post(f"{BASE}/token", json={"device_code": device["device_code"]})
    if action == "expired":
        assert result.status_code == 404
    elif action == "no_tools":
        assert result.json()["status"] == "approved"
        assert json.loads(db.one("SELECT grants FROM api_keys")["grants"]) == [
            {"scope": "cli:connect", "resources": None}
        ]
        return
    else:
        assert result.json() == {"status": "denied"}
    assert not db.one("SELECT id FROM api_keys")
