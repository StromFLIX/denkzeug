from __future__ import annotations

from pathlib import Path

import pytest
from nautionette_backend import backup_controller
from nautionette_backend.backup_jobs import BackupJob, BackupJobs
from nautionette_backend.routers import backups

PATH = "/api/settings/backups"
PHASE = "/api/system/backup-phase"
RECIPIENT = "age1" + "q" * 58


@pytest.fixture
def controller(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BackupJobs:
    control, scratch = tmp_path / "control", tmp_path / "scratch"
    control.mkdir()
    scratch.mkdir()
    jobs = BackupJobs(control, scratch, None, drain_seconds=1)
    jobs.admission.initialize()
    monkeypatch.setattr(backup_controller, "jobs", jobs)
    return jobs


def test_only_human_admin_can_access_backups(anonymous, client, db, controller: BackupJobs):
    assert anonymous.get(PATH).status_code == 401
    assert anonymous.get(PHASE).status_code == 401
    assert anonymous.get(PATH + "/jobs/" + "a" * 32 + "/download").status_code == 401
    assert client.get(PATH).json()["available"] is True
    db.execute("UPDATE auth_users SET role='member' WHERE id='test-admin'")
    assert client.get(PATH).status_code == 403
    assert client.get(PATH + "/estimate").status_code == 403
    assert client.get(PATH + "/jobs/" + "a" * 32 + "/download").status_code == 403
    assert client.get(PHASE).json() == {"phase": "open"}


def test_recent_confirmation_validation_and_job_contract(client, db, controller: BackupJobs, monkeypatch):
    payload = {"destination": "download", "recipient": RECIPIENT}
    db.execute("UPDATE auth_sessions SET reauth_at=0 WHERE id='test-session'")
    assert client.post(PATH + "/jobs", json=payload).status_code == 403
    db.execute("UPDATE auth_sessions SET reauth_at=unixepoch() WHERE id='test-session'")
    assert (
        client.post(PATH + "/jobs", json={"action": "restore", "confirmation": "RESTORE"}).status_code == 422
    )
    assert client.post(PATH + "/jobs", json={**payload, "recipient": "secret-key"}).status_code == 422
    monkeypatch.setattr(backups, "validate_recipient", lambda _: None)
    scheduled: list[str] = []

    def spawn(coro, *, name: str):
        scheduled.append(name)
        coro.close()

    monkeypatch.setattr(backups, "spawn", spawn)
    response = client.post(PATH + "/jobs", json=payload)
    assert response.status_code == 202
    job = BackupJob.model_validate(response.json())
    assert job.status == "queued"
    assert scheduled == [f"backup-{job.id}"]
    assert client.post(PATH + "/jobs", json=payload).status_code == 409
    assert client.get(PATH + f"/jobs/{job.id}/download").status_code == 404


def test_encrypted_attachment_requires_session_and_is_not_cacheable(
    client, anonymous, controller, monkeypatch
):
    job_id = "e" * 32
    ciphertext = controller.scratch / "ciphertext"
    ciphertext.write_bytes(b"example ciphertext")
    monkeypatch.setattr(controller, "download", lambda _: (ciphertext.open("rb"), ciphertext.stat().st_size))
    path = PATH + f"/jobs/{job_id}/download"
    assert anonymous.get(path).status_code == 401
    response = client.get(path)
    assert response.status_code == 200
    assert response.content == b"example ciphertext"
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["content-disposition"] == f'attachment; filename="denkzeug-{job_id}.tar.gz.age"'
