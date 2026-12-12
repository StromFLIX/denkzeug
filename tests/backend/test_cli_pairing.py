"""Installer origin pinning and the two-party CLI credential exchange."""

import base64
import json
import time

import pytest
from fastapi.testclient import TestClient
from nautionette_backend import cli_pairing, main
from nautionette_backend.auth_store import digest
from nautionette_backend.config import settings
from nautionette_backend.routers import cli

from .test_api_keys import create, external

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
    assert (
        browser.post(
            f"{BASE}/decide",
            json={**body, "approve": True},
            headers={**headers, "Origin": "https://evil.test"},
        ).status_code
        == 403
    )
    key_only = external(create(client, ("cli:connect",))["secret"])
    assert key_only.post(f"{BASE}/decide", json={**body, "approve": True}).status_code == 403
    approval = browser.post(f"{BASE}/decide", json={**body, "approve": True}, headers=headers)
    assert approval.json() == {"approved": True}
    assert browser.post(f"{BASE}/decide", json={**body, "approve": True}, headers=headers).status_code == 404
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
    assert {g["scope"] for g in json.loads(saved["grants"])} == set(cli_pairing.SCOPES_REQUESTED)
    assert client.delete(f"/api/tokens/{saved['id']}").status_code == 200
    assert paired.get("/api/cli/v1/agents").status_code == 401


@pytest.mark.parametrize("action", ["denied", "logout", "expired", "no_tools"])
def test_pairing_state_is_fenced(client, anonymous, db, action):
    device = start(anonymous)
    decision = client.post(
        f"{BASE}/decide",
        json={"user_code": device["user_code"], "approve": action != "denied", "allow_tools": False},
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
