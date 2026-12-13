"""Browser launch and persistent presence through the real API policy boundary."""

import time
from uuid import UUID, uuid4

from .test_account_privacy_integration import member as member
from .test_api_keys import create, external
from .test_cli import BASE, connect
from .test_cli import available as available


def test_console_only_and_offline_presence(client, anonymous, available):
    assert anonymous.get(f"{BASE}/targets").status_code == 401
    key = create(client, ("cli:connect",))
    device = external(key["secret"])
    assert device.get(f"{BASE}/targets").status_code == 403
    assert client.get(f"{BASE}/targets").json()["devices"] == []
    chat_id, runner, _ = connect(device, device_name="workstation")
    connect(device, device_name="workstation")
    (target,) = client.get(f"{BASE}/targets").json()["devices"]
    assert target["name"] == "workstation" and target["connected"] and not target["can_start"]
    assert client.post(f"{BASE}/launches/{target['id']}", json={}).status_code == 404
    assert (
        device.delete(f"{BASE}/sessions/{chat_id}", headers={"X-Denkzeug-Runner": runner}).status_code == 204
    )
    assert client.delete(f"/api/tokens/{target['id']}").status_code == 200
    (offline,) = client.get(f"{BASE}/targets").json()["devices"]
    assert not offline["connected"] and not offline["can_start"]
    assert offline["last_seen_at"] > time.time() - 30


def test_browser_launch_only_reaches_its_listener(client, member, available, db):
    key = create(client, ("cli:connect",))
    device = external(key["secret"])
    other = external(create(client, ("cli:connect",))["secret"])
    device_id = key["token"]["id"]
    headers = {"X-Denkzeug-Runner": str(uuid4())}
    wrong_runner = {"X-Denkzeug-Runner": str(uuid4())}
    poll = f"{BASE}/listener/poll"
    beat = {"name": "home-server-1", "available": True}
    assert client.post(poll, headers=headers, json=beat).status_code == 403
    assert device.post(poll, headers=headers, json=beat).json() == {"work": None}
    assert device.post(poll, headers=wrong_runner, json=beat).status_code == 409
    (target,) = client.get(f"{BASE}/targets").json()["devices"]
    assert target["id"] == device_id and target["connected"] and target["can_start"]
    assert member.get(f"{BASE}/targets").json()["devices"] == []
    launch = f"{BASE}/launches/{device_id}"
    assert device.post(launch, json={}).status_code == 403
    submitted = client.post(launch, json={})
    assert submitted.status_code == 202, submitted.text
    launch_id = submitted.json()["id"]
    status = f"{BASE}/launches/{launch_id}"
    complete = f"{BASE}/listener/launches/{launch_id}"
    assert client.post(launch, json={}).status_code == 409
    assert member.get(status).status_code == 404
    assert other.post(poll, headers=headers, json=beat).json() == {"work": None}
    for _ in range(2):  # Re-deliver to the same listener if the first HTTP response was lost.
        assert device.post(poll, headers=headers, json=beat).json() == {
            "work": {"id": launch_id, "agent_id": None}
        }
    assert client.get(status).json()["state"] == "claimed"
    assert device.post(complete, headers=headers, json={"ready": True}).status_code == 409
    chat_id, runner, _ = connect(device, session_id=str(UUID(launch_id)), device_name=beat["name"])
    assert device.post(complete, headers=wrong_runner, json={"ready": True}).status_code == 409
    assert other.post(complete, headers=headers, json={"ready": True}).status_code == 409
    assert device.post(complete, headers=headers, json={"ready": True}).status_code == 204
    assert client.get(status).json() == {"id": launch_id, "state": "ready", "chat_id": chat_id}
    res = client.post(f"/api/chats/{chat_id}/messages", json={"text": "First browser prompt"})
    assert res.status_code == 202, res.text
    assert (
        device.post(
            f"{BASE}/sessions/{chat_id}/poll?idle=true", headers={"X-Denkzeug-Runner": runner}
        ).json()["prompt"]["text"]
        == "First browser prompt"
    )
    pending = client.post(launch, json={}).json()["id"]
    assert device.delete(f"{BASE}/listener", headers=headers).status_code == 204
    assert client.get(f"{BASE}/launches/{pending}").json()["state"] == "failed"
    db.execute("UPDATE cli_listeners SET last_seen_at=0")
    # Session presence is independent of its listener.
    assert next(t for t in client.get(f"{BASE}/targets").json()["devices"] if t["id"] == device_id)[
        "connected"
    ]
