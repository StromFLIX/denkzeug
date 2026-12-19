"""Real sessions through the production router and delegated MCP boundaries."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import local

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from nautionette_backend import account_streams, auth, chat_outputs, main
from nautionette_backend.db import Database
from nautionette_backend.security import Principal, current_principal


@pytest.fixture
def member(client, db):
    row = db.one("SELECT * FROM auth_users WHERE id='test-admin'")
    db.execute(
        "INSERT INTO auth_users(id,username,email,display_name,role,email_verified,password_hash,created_at,"
        "updated_at) VALUES('member','member','member@example.test','Member','member',1,?,?,?)",
        (row["password_hash"], time.time(), time.time()),
    )
    http = TestClient(main.app)
    result = http.post(
        "/api/auth/login",
        json={"username": "member", "password": "a correct horse battery staple for tests", "native": True},
    )
    assert result.status_code == 200
    http.headers["Authorization"] = "Bearer " + result.json()["access_token"]
    return http


def test_member_private_chats_granted_agents_and_admin_separation(client, member, db):
    admin_chat = client.post("/api/chats", json={"title": "Admin secret"}).json()
    assert member.get(f"/api/chats/{admin_chat['id']}").status_code == 404
    agent = client.post("/api/agents", json={"name": "Shared assistant", "config": {"tools": []}}).json()
    assert member.post("/api/chats", json={"agent_id": agent["id"]}).status_code == 404
    assert (
        client.put(
            "/api/access/grants", json={"kind": "agent", "resource_id": agent["id"], "user_id": "member"}
        ).status_code
        == 200
    )
    created = member.post("/api/chats", json={"agent_id": agent["id"], "title": "Member secret"})
    assert created.status_code == 200, created.text
    chat = created.json()
    assert chat["owner_user_id"] == "member"
    assert client.get(f"/api/chats/{chat['id']}").status_code == 404
    assert member.get("/api/chats").json()["chats"][0]["id"] == chat["id"]
    assert member.patch(f"/api/chats/{chat['id']}", json={"tools": None}).status_code == 403
    assert member.post("/api/agents", json={"name": "Escalate", "config": {}}).status_code == 403
    assert member.get("/api/settings").status_code == 403
    assert client.get("/api/chat-inspection/chats").json()["chats"][0]["id"] == admin_chat["id"]
    assert member.get("/api/chat-inspection/chats").json()["chats"][0]["id"] == chat["id"]
    assert member.get("/api/catalog").json()["agents"][0]["id"] == agent["id"]
    assert (
        client.request(
            "DELETE",
            "/api/access/grants",
            json={"kind": "agent", "resource_id": agent["id"], "user_id": "member"},
        ).status_code
        == 200
    )
    assert member.post(f"/api/chats/{chat['id']}/messages", json={"text": "run"}).status_code == 403


def test_system_agents_are_admin_settings_not_shareable_profiles(client, member, db):
    from nautionette_backend.system_agent_definitions import CHAT_TITLE_AGENT_ID

    assert client.put("/api/settings", json={"show_system_agents": True}).status_code == 200
    assert client.get(f"/api/agents/{CHAT_TITLE_AGENT_ID}").status_code == 200
    assert all(
        row["resource_id"] != CHAT_TITLE_AGENT_ID
        for row in client.get("/api/access/resources").json()["resources"]
    )
    assert (
        client.put(
            "/api/access/grants",
            json={"kind": "agent", "resource_id": CHAT_TITLE_AGENT_ID, "user_id": "member"},
        ).status_code
        == 404
    )
    db.execute("INSERT INTO access_grants VALUES('agent',?,'member',?)", (CHAT_TITLE_AGENT_ID, time.time()))
    assert member.get(f"/api/agents/{CHAT_TITLE_AGENT_ID}").status_code == 404
    assert member.get("/api/agents?include_system=true").json()["agents"] == []
    assert member.get("/api/catalog").json()["agents"] == []


def test_agent_visibility_is_private_reversible_and_does_not_revoke_access(client, member, db):
    private = client.post("/api/agents", json={"name": "Private assistant"}).json()["id"]
    shared = [
        client.post("/api/agents", json={"name": name, "config": {"tools": []}}).json()["id"]
        for name in ("Ada", "Bert")
    ]
    assert client.put("/api/settings", json={"default_agent_id": shared[0]}).status_code == 200
    for agent_id in shared:
        assert (
            client.put(
                "/api/access/grants", json={"kind": "agent", "resource_id": agent_id, "user_id": "member"}
            ).status_code
            == 200
        )
    path = f"/api/agents/{shared[0]}/visibility"
    assert TestClient(main.app).put(path, json={"hidden": True}).status_code == 401
    assert member.put(f"/api/agents/{private}/visibility", json={"hidden": True}).status_code == 404
    assert member.put(path, json={"hidden": True, "user_id": "test-admin"}).status_code == 422
    assert member.put(path, json={"hidden": "yes"}).status_code == 422
    assert member.put(path, json={"hidden": True}).json() == {"hidden": True}
    assert member.put(path, json={"hidden": True}).status_code == 200
    assert member.get("/api/agents").json()["hidden_agent_ids"] == [shared[0]]
    assert "hidden_agent_ids" not in member.get("/api/agents?compact=true").json()
    assert client.get("/api/agents").json()["hidden_agent_ids"] == []
    assert client.post("/api/chats").json()["agent_id"] == shared[0]
    assert member.post("/api/chats").json()["agent_id"] == shared[1]
    assert member.post("/api/chats", json={"agent_id": shared[0]}).json()["agent_id"] == shared[0]
    assert member.put(f"/api/agents/{shared[1]}/visibility", json={"hidden": True}).status_code == 200
    assert member.post("/api/chats").status_code == 409
    assert member.put(path, json={"hidden": False}).json() == {"hidden": False}
    assert member.post("/api/chats").json()["agent_id"] == shared[0]
    assert client.put(path, json={"hidden": True}).status_code == 200
    assert client.post("/api/chats").json()["agent_id"] is None
    assert client.get("/api/settings").json()["settings"]["default_agent_id"] == shared[0]
    assert client.delete(f"/api/agents/{shared[1]}").status_code == 200
    assert db.one("SELECT 1 FROM hidden_agents WHERE user_id='member'") is None
    event = {"kind": "agent.visibility.changed", "user_id": "member"}
    assert account_streams.visible(event, Principal("member", "member"))
    assert not account_streams.visible(event, Principal("test-admin", "admin"))


def test_chat_archive_pages_are_private_and_do_not_crowd_out_visible_chats(client, member, db):
    agent_id = client.post("/api/agents", json={"name": "Ada"}).json()["id"]
    assert (
        client.put(
            "/api/access/grants", json={"kind": "agent", "resource_id": agent_id, "user_id": "member"}
        ).status_code
        == 200
    )
    root = db.create_chat("Visible parent", "default", owner_user_id="member")
    first = db.create_chat("Hidden child", "default", owner_user_id="member", agent_id=agent_id)
    second = db.create_chat("Newer hidden chat", "default", owner_user_id="member", agent_id=agent_id)
    db.execute("UPDATE chats SET delegated_parent_chat_id=? WHERE id=?", (root["id"], first["id"]))
    other = db.create_chat("Other account", "default", agent_id=agent_id)
    db.set_chat_read_state(first["id"], unread=True)
    db.add_message(second["id"], "assistant", "Hidden reply")
    db.add_message(other["id"], "assistant", "Other user's reply")
    path = f"/api/agents/{agent_id}/visibility"
    assert member.put(path, json={"hidden": True}).status_code == 200

    def ids(response):
        assert response.status_code == 200, response.text
        return [chat["id"] for chat in response.json()["chats"]]

    main_list = member.get("/api/chats?limit=1")
    assert main_list.json()["archived_count"] == 2
    assert main_list.json()["activity"]["unread"] == 0
    assert ids(main_list) == [root["id"]]
    assert ids(member.get("/api/chats?archived=true&limit=1")) == [second["id"]]
    assert ids(member.get("/api/chats?archived=true&limit=1&offset=1")) == [first["id"]]
    assert ids(client.get("/api/chats?archived=true")) == []
    other_list = client.get("/api/chats")
    assert ids(other_list) == [other["id"]]
    assert other_list.json()["activity"]["unread"] == 1
    assert member.get(f"/api/chats/{first['id']}").status_code == 200
    assert member.put(path, json={"hidden": False}).status_code == 200
    visible_list = member.get("/api/chats")
    assert set(ids(visible_list)) == {root["id"], first["id"], second["id"]}
    assert visible_list.json()["activity"]["unread"] == 2
    assert visible_list.json()["activity"]["agents"][agent_id]["unread"] == 2
    assert ids(member.get("/api/chats?archived=true")) == []


async def test_live_turn_delegation_never_becomes_a_master_token(client, member, db):
    admin_chat = db.create_chat("Administrator's chat", "default")
    db.accept_chat_message(admin_chat["id"], "Inspect my workspace", "admin-turn")
    member_chat = db.create_chat("Member's chat", "default", owner_user_id="member")
    db.accept_chat_message(member_chat["id"], "Inspect my workspace", "member-turn")
    db.execute(
        "UPDATE chat_turns SET job=? WHERE id IN ('admin-turn','member-turn')", (json.dumps({"tools": None}),)
    )
    with chat_outputs.publication_grant(admin_chat["id"], "admin-turn") as admin_grant:
        result = await main.backend_mcp.call("search_chats", {"__denkzeug_actor": admin_grant["grant"]})
        assert not result.is_error
        assert member_chat["id"] not in result.content[0].text
    with chat_outputs.publication_grant(member_chat["id"], "member-turn") as member_grant:
        result = await main.backend_mcp.call("system_status", {"__denkzeug_actor": member_grant["grant"]})
        assert result.is_error
        result = await main.backend_mcp.call(
            "inspect_chat", {"chat_id": admin_chat["id"], "__denkzeug_actor": member_grant["grant"]}
        )
        assert result.is_error and admin_chat["title"] not in result.content[0].text
        db.execute("UPDATE auth_users SET status='suspended' WHERE id='member'")
        result = await main.backend_mcp.call("search_chats", {"__denkzeug_actor": member_grant["grant"]})
        assert result.is_error


async def test_stream_revocation_and_event_projection(client, member, db):
    admin_chat = db.create_chat("Administrator's chat", "default")
    member_chat = db.create_chat("Member's chat", "default", owner_user_id="member")
    who = Principal("test-admin", "admin", "test-session")
    assert account_streams.visible({"kind": "chat.changed", "chat_id": admin_chat["id"]}, who)
    assert not account_streams.visible({"kind": "chat.changed", "chat_id": member_chat["id"]}, who)
    assert not account_streams.visible({"kind": "unknown.private", "secret": "hidden"}, who)

    async def frames():
        yield "first"
        db.execute("UPDATE auth_sessions SET revoked_at=? WHERE id='test-session'", (time.time(),))
        yield "must not leak after revocation"

    assert [frame async for frame in account_streams.guarded(frames(), who)] == ["first"]


def test_two_database_connections_cannot_bootstrap_two_initial_admins(db, monkeypatch):
    db.execute("DELETE FROM auth_users")
    db.execute("UPDATE access_state SET legacy_owner=NULL WHERE id=1")
    current_principal.set(None)
    token = auth.issue_setup_token()
    connections = [Database(db.path), Database(db.path)]
    thread_state = local()
    monkeypatch.setattr(auth, "store", lambda: thread_state.database)

    def claim(index):
        thread_state.database = connections[index]
        try:
            auth.bootstrap(
                token, f"owner{index}", f"owner{index}@example.test", "a concurrent bootstrap passphrase 728!"
            )
            return True
        except HTTPException:
            return False

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sum(pool.map(claim, (0, 1))) == 1
        assert db.one("SELECT COUNT(*) AS n FROM auth_users")["n"] == 1
    finally:
        for connection in connections:
            connection._conn.close()
