"""Device revocation keeps the acting session and account boundary intact."""

from __future__ import annotations

import pytest

from .test_accounts import PASSWORD, csrf, login, web_client


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("role", ["admin", "member"])
def test_sign_out_others_keeps_current_session_and_other_accounts(backend, db, native, role):
    db.execute("UPDATE auth_users SET role=? WHERE id='test-admin'", (role,))
    current, other_web, other_native, unrelated = (web_client() for _ in range(4))
    signed_in = login(current, native=native).json()
    assert login(other_web).status_code == 200
    other_tokens = login(other_native, native=True).json()
    db.execute(
        "INSERT INTO auth_users(id,username,display_name,role,password_hash,created_at,updated_at) "
        "SELECT 'member','member','Member','member',password_hash,created_at,updated_at "
        "FROM auth_users WHERE id='test-admin'"
    )
    assert (
        unrelated.post("/api/auth/login", json={"username": "member", "password": PASSWORD}).status_code
        == 200
    )
    headers = {"Authorization": "Bearer " + signed_in["access_token"]} if native else csrf(current)
    response = current.post("/api/auth/logout", headers=headers, json={"other_devices": True})
    assert response.status_code == 200, response.text
    assert response.json()["count"] >= 2
    assert "set-cookie" not in response.headers
    assert current.get("/api/auth/me", headers=headers).status_code == 200
    assert other_web.get("/api/auth/me").status_code == 401
    assert (
        other_native.get(
            "/api/auth/me", headers={"Authorization": "Bearer " + other_tokens["access_token"]}
        ).status_code
        == 401
    )
    assert (
        other_native.post(
            "/api/auth/refresh", json={"refresh_token": other_tokens["refresh_token"]}
        ).status_code
        == 401
    )
    assert unrelated.get("/api/auth/me").status_code == 200
    sessions = current.get("/api/auth/sessions", headers=headers).json()["sessions"]
    assert len(sessions) == 1 and sessions[0]["current"]
    # An already-clean account is an idempotent success, not a logout.
    assert (
        current.post("/api/auth/logout", headers=headers, json={"other_devices": True}).json()["count"] == 0
    )
    assert current.get("/api/auth/me", headers=headers).status_code == 200
    event = db.one("SELECT * FROM auth_audit_events WHERE action='session.others_revoked'")
    assert event["actor_user_id"] == event["subject_user_id"] == "test-admin"


def test_sign_out_others_requires_auth_exact_csrf_and_trusted_origin(backend):
    http, other = web_client(), web_client()
    assert http.post("/api/auth/logout", json={"other_devices": True}).status_code == 401
    assert login(http).status_code == login(other).status_code == 200
    assert http.post("/api/auth/logout", json={"other_devices": True}).status_code == 403
    assert http.post("/api/auth/logout", headers=csrf(other), json={"other_devices": True}).status_code == 403
    assert (
        http.post(
            "/api/auth/logout", headers={"X-CSRF-Token": "wrong"}, json={"other_devices": True}
        ).status_code
        == 403
    )
    assert (
        http.post(
            "/api/auth/logout",
            headers={**csrf(http), "Origin": "https://evil.example"},
            json={"other_devices": True},
        ).status_code
        == 403
    )
    assert (
        http.post(
            "/api/auth/logout", headers=csrf(http), json={"other_devices": True, "all_devices": True}
        ).status_code
        == 422
    )
    assert http.get("/api/auth/me").status_code == other.get("/api/auth/me").status_code == 200


@pytest.mark.parametrize("all_devices", [False, True])
def test_existing_logout_always_ends_current_and_only_optionally_others(backend, all_devices):
    current, other = web_client(), web_client()
    assert login(current).status_code == login(other).status_code == 200
    result = current.post("/api/auth/logout", headers=csrf(current), json={"all_devices": all_devices})
    assert result.status_code == 200
    assert current.get("/api/auth/me").status_code == 401
    assert other.get("/api/auth/me").status_code == (401 if all_devices else 200)


def test_individual_device_revocation_keeps_current_until_current_is_targeted(backend):
    current, other = web_client(), web_client()
    assert login(current).status_code == login(other).status_code == 200
    sessions = current.get("/api/auth/sessions").json()["sessions"]
    own = next(row for row in sessions if row["current"])
    other_id = other.get("/api/auth/me").json()["session_id"]
    assert current.delete(f"/api/auth/sessions/{other_id}", headers=csrf(current)).status_code == 200
    assert current.get("/api/auth/me").status_code == 200
    assert other.get("/api/auth/me").status_code == 401
    assert current.delete(f"/api/auth/sessions/{own['id']}", headers=csrf(current)).status_code == 200
    assert current.get("/api/auth/me").status_code == 401
