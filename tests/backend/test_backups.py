from __future__ import annotations

import os
import threading

from nautionette_backend.routers import backups

from scripts import backup_host

PATH = "/api/settings/backups"


def test_only_human_admin_can_access_backups(anonymous, client, db, monkeypatch):
    def unavailable(*args):
        raise FileNotFoundError

    monkeypatch.setattr(backups, "exchange", unavailable)
    assert anonymous.get(PATH).status_code == 401
    assert anonymous.post(PATH + "/estimate").status_code == 401
    assert client.get(PATH).json()["available"] is False
    assert client.post(PATH + "/jobs", json={"action": "create"}).status_code == 503
    db.execute("UPDATE auth_users SET role='member' WHERE id='test-admin'")
    assert client.get(PATH).status_code == 403
    assert client.get(PATH + "/estimate").status_code == 403
    assert client.post(PATH + "/estimate").status_code == 403
    assert client.put(PATH + "/policy", json={"interval_hours": 24, "keep": 3}).status_code == 403


def test_recent_confirmation_validation_and_job_contract(client, db, monkeypatch):
    db.execute("UPDATE auth_sessions SET reauth_at=0 WHERE id='test-session'")
    assert client.post(PATH + "/jobs", json={"action": "create"}).status_code == 403
    db.execute("UPDATE auth_sessions SET reauth_at=unixepoch() WHERE id='test-session'")
    calls = []

    def exchange(operation, payload=None):
        calls.append(operation)
        if operation == "policy":
            return payload.model_dump()
        return {
            "id": "1" * 32,
            "action": payload.action,
            "status": "queued",
            "backup_id": payload.backup_id,
            "message": "Waiting for the host controller.",
        }

    monkeypatch.setattr(backups, "exchange", exchange)
    assert client.post(PATH + "/jobs", json={"action": "restore", "backup_id": "a" * 32}).status_code == 422
    assert client.post(PATH + "/jobs", json={"action": "verify", "backup_id": "../x"}).status_code == 422
    assert client.put(PATH + "/policy", json={"interval_hours": True, "keep": 3}).status_code == 422
    assert calls == []
    response = client.post(
        PATH + "/jobs", json={"action": "restore", "backup_id": "a" * 32, "confirmation": "RESTORE"}
    )
    assert response.status_code == 202
    assert response.json()["status"] == "queued"
    assert client.put(PATH + "/policy", json={"interval_hours": 24, "keep": 3}).json() == {
        "interval_hours": 24,
        "keep": 3,
    }
    assert calls == ["job", "policy"]


def test_api_round_trip_with_real_host_socket(client, tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    socket_path = tmp_path / "control.sock"
    controller = backup_host.Controller("test-stack", "development", tmp_path, state)
    monkeypatch.setattr(backup_host, "BACKEND_UID", os.getuid())
    monkeypatch.setattr(backups, "SOCKET", socket_path)
    with backup_host.Server(socket_path, controller) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            overview = client.get(PATH).json()
            assert overview["available"] is True
            assert overview["supports_estimates"] is True
            assert client.get(PATH + "/estimate").json()["status"] == "idle"
            assert client.post(PATH + "/jobs", json={"action": "create"}).status_code == 202
            assert client.get(PATH).json()["job"]["status"] == "queued"
            assert client.post(PATH + "/jobs", json={"action": "create"}).status_code == 409
        finally:
            server.shutdown()
            thread.join()
