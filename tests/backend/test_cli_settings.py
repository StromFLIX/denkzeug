"""Account CLI settings: authorization, defaults, and durable key inventory."""

from .test_account_privacy_integration import member as member
from .test_agent_profiles import create as create_agent
from .test_api_keys import create, external
from .test_cli import BASE, connect
from .test_cli import available as available
from .test_cli_pairing import start

SETTINGS = "/api/settings/cli"


def test_account_can_pause_and_reenable_cli_without_revoking_keys(client, member, anonymous, available):
    assert anonymous.get(SETTINGS).status_code == 401
    settings = client.get(SETTINGS).json()["preferences"]
    assert settings == {
        "enabled": True,
        "default_agent_id": None,
        "browser_prompts": True,
        "share_tool_details": True,
    }
    token = create(client, ("cli:connect",))
    create(client)  # A key with no CLI scope is not a terminal.
    device = external(token["secret"])
    assert device.get(SETTINGS).status_code == 403
    assert device.put(SETTINGS, json=settings).status_code == 403
    assert client.put(SETTINGS, json={**settings, "default_agent_id": "unavailable"}).status_code == 422
    assert member.get(SETTINGS).json()["devices"] == []
    assert member.put(SETTINGS, json=settings).status_code == 200
    (entry,) = client.get(SETTINGS).json()["devices"]
    assert entry["id"] == token["token"]["id"] and entry["status"] == "Not connected yet"
    assert token["secret"] not in str(entry)
    chat, runner, _ = connect(device, device_name="Test terminal")
    headers = {"X-Denkzeug-Runner": runner}
    assert client.get(SETTINGS).json()["devices"][0]["status"] == "Online"
    assert (
        device.post(
            f"{BASE}/listener/poll", headers=headers, json={"name": "Listener", "available": True}
        ).status_code
        == 200
    )
    launch = client.post(f"{BASE}/launches/{entry['id']}", json={}).json()["id"]
    pairing = start(anonymous)
    approval = {"user_code": pairing["user_code"], "approve": True, "tool_names": []}
    assert client.post(f"{BASE}/device/decide", json=approval).status_code == 200

    paused = {**settings, "enabled": False, "browser_prompts": False, "share_tool_details": False}
    assert client.put(SETTINGS, json=paused).json() == paused
    assert member.get(SETTINGS).json()["preferences"] == settings
    assert client.get(SETTINGS).json()["devices"][0]["status"] == "Offline"
    assert device.get(f"{BASE}/agents").status_code == 403
    assert device.post(f"{BASE}/sessions/{chat}/poll", headers=headers).status_code == 403
    assert client.get(f"/api/chats/{chat}").json()["chat"]["cli"]["connected"] is False
    assert client.post(f"/api/chats/{chat}/messages", json={"text": "Blocked"}).status_code == 403
    assert client.get(f"{BASE}/targets").json()["devices"] == []
    assert client.get(f"{BASE}/launches/{launch}").json()["state"] == "failed"
    assert client.post(f"{BASE}/launches/{entry['id']}", json={}).status_code == 403
    pending = start(anonymous)
    assert client.post(f"{BASE}/device/review", json={"user_code": pending["user_code"]}).status_code == 403

    assert client.put(SETTINGS, json={**paused, "enabled": True}).status_code == 200
    assert anonymous.post(f"{BASE}/device/token", json={"device_code": pairing["device_code"]}).json() == {
        "status": "denied"
    }
    assert device.get(f"{BASE}/agents").json()["browser_prompts"] is False
    new_chat, _, bootstrap = connect(device, browser=False)
    assert bootstrap["share_tool_details"] is False
    assert client.get(f"/api/chats/{new_chat}").json()["chat"]["cli"]["browser_enabled"] is False
    assert client.delete(f"/api/tokens/{entry['id']}").status_code == 200
    assert client.get(SETTINGS).json()["devices"][0]["status"] == "Revoked"


def test_default_agent_only_applies_to_new_unselected_sessions(client, available):
    first = create_agent(client, name="CLI default")["id"]
    second = create_agent(client, name="Explicit agent")["id"]
    original = client.get(SETTINGS).json()["preferences"]
    response = client.put(SETTINGS, json={**original, "default_agent_id": first})
    assert response.status_code == 200, response.text
    device = external(create(client, ("cli:connect",))["secret"])
    assert connect(device)[2]["agent_id"] == first
    assert connect(device, agent_id=second)[2]["agent_id"] == second
