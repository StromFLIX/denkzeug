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


def test_backup_config_saved_archives_retention_and_restore_endpoints(
    client, db, controller: BackupJobs, monkeypatch
):
    from nautionette_backend import backup_jobs
    from nautionette_backend.backup_capture_client import RestorePreview, RestoreState

    controller.persistent_store = True
    monkeypatch.setattr(backups, "validate_recipient", lambda _: None)
    monkeypatch.setattr(backup_jobs, "validate_recipient", lambda _: None)
    db.execute("UPDATE auth_sessions SET reauth_at=unixepoch() WHERE id='test-session'")

    # Cannot enable schedule without a recovery key
    assert client.put(PATH + "/config", json={"schedule_enabled": True}).status_code == 422

    # Save recovery key + daily schedule + retention
    res = client.put(
        PATH + "/config",
        json={
            "recipient": RECIPIENT,
            "schedule_enabled": True,
            "schedule_frequency": "daily",
            "schedule_hour": 3,
            "schedule_minute": 30,
            "schedule_timezone": "Europe/Zurich",
            "retention_count": 2,
        },
    )
    assert res.status_code == 200
    saved_cfg = res.json()
    assert saved_cfg["recipient"] == RECIPIENT
    assert saved_cfg["schedule_enabled"] is True
    assert saved_cfg["retention_count"] == 2

    # Seed two archives on disk and verify listing + delete
    id_a, id_b = "a" * 32, "b" * 32
    (controller.scratch / f"denkzeug-{id_a}.tar.gz.age").write_bytes(b"archive-a")
    (controller.scratch / f"denkzeug-{id_b}.tar.gz.age").write_bytes(b"archive-b")

    ov = client.get(PATH).json()
    assert ov["config"]["recipient"] == RECIPIENT
    assert ov["next_scheduled_at"] is not None
    assert {item["id"] for item in ov["backups"]} == {id_a, id_b}

    # Verify + apply in-UI restore endpoints
    class FakeClient:
        def restore_status(self) -> RestoreState:
            return RestoreState(status="idle")

        def verify_restore(
            self,
            *,
            secret_key: str,
            archive_id: str | None = None,
            upload_name: str | None = None,
        ):
            assert secret_key.startswith("AGE-SECRET-KEY-1")
            return RestorePreview(
                id=archive_id or id_a,
                created_at="2026-04-15T03:00:00+00:00",
                release="v1.34.1",
                environment="staging",
                bytes=1024,
                datasets=["backend-data"],
                postgres_major="17",
            )

        def start_restore(
            self,
            *,
            secret_key: str | None = None,
            verify_token: str | None = None,
            archive_id: str | None = None,
            upload_name: str | None = None,
            pause_schedules: bool = True,
            skip_safety_snapshot: bool = False,
        ):
            return RestoreState(id="c" * 32, backup_id=archive_id or id_a, status="applying")

    monkeypatch.setattr(backup_controller, "capture_client", lambda job_id=None: FakeClient())
    secret = "AGE-SECRET-KEY-1" + "Q" * 58

    verify_res = client.post(PATH + "/restore/verify", json={"backup_id": id_a, "secret_key": secret})
    assert verify_res.status_code == 200
    assert verify_res.json()["id"] == id_a

    # Missing/wrong confirmation must be rejected
    bad_apply = client.post(
        PATH + "/restore/apply",
        json={"backup_id": id_a, "secret_key": secret, "confirmation": "YES"},
    )
    assert bad_apply.status_code == 422

    apply_res = client.post(
        PATH + "/restore/apply",
        json={"backup_id": id_a, "secret_key": secret, "confirmation": "RESTORE", "pause_schedules": True},
    )
    assert apply_res.status_code == 202
    assert apply_res.json()["status"] == "applying"

    # Delete archive
    assert client.delete(PATH + f"/archives/{id_b}").status_code == 204
    assert {item["id"] for item in client.get(PATH).json()["backups"]} == {id_a}


def test_chunked_restore_upload_and_async_verify_flow(client, db, controller: BackupJobs, monkeypatch):
    from nautionette_backend.backup_capture_client import RestorePreview, RestoreState

    controller.persistent_store = True
    db.execute("UPDATE auth_sessions SET reauth_at=unixepoch() WHERE id='test-session'")

    # 1. Start chunked upload session
    init = client.post(PATH + "/restore/uploads")
    assert init.status_code == 201
    upload_id = init.json()["upload_id"]
    assert init.json()["chunk_size"] == 16 * 1024 * 1024

    # 2. Append two raw binary chunks at exact offsets
    c1 = client.put(
        PATH + f"/restore/uploads/{upload_id}?offset=0",
        content=b"hello-",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert c1.status_code == 200
    assert c1.json()["received_bytes"] == 6

    # Wrong offset rejected cleanly with 409
    bad_off = client.put(
        PATH + f"/restore/uploads/{upload_id}?offset=0",
        content=b"dup",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert bad_off.status_code == 409

    c2 = client.put(
        PATH + f"/restore/uploads/{upload_id}?offset=6",
        content=b"world",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert c2.status_code == 200
    assert c2.json()["received_bytes"] == 11
    staged = controller.scratch / f".restore-upload-{upload_id}.tar.gz.age"
    assert staged.read_bytes() == b"hello-world"

    # 3. Trigger async verify + apply using verify_token (zero re-upload)
    seen: list[dict] = []
    token = "f" * 32

    class FakeClient:
        def start_verify_restore(self, *, secret_key, archive_id=None, upload_name=None):
            seen.append({"op": "verify", "upload_name": upload_name})
            return RestoreState(
                id=token,
                status="verified",
                stage="verified",
                preview=RestorePreview(
                    id="a" * 32,
                    created_at="2026-04-15T03:00:00+00:00",
                    release="v1.34.1",
                    environment="production",
                    bytes=1024,
                    datasets=["backend-data"],
                    postgres_major="17",
                    verify_token=token,
                    safety_snapshot_fits=False,
                ),
            )

        def start_restore(
            self,
            *,
            secret_key=None,
            verify_token=None,
            archive_id=None,
            upload_name=None,
            pause_schedules=True,
            skip_safety_snapshot=False,
        ):
            seen.append(
                {
                    "op": "apply",
                    "verify_token": verify_token,
                    "skip_safety_snapshot": skip_safety_snapshot,
                }
            )
            return RestoreState(id="e" * 32, backup_id="a" * 32, status="applying")

    monkeypatch.setattr(backup_controller, "capture_client", lambda job_id=None: FakeClient())
    secret = "AGE-SECRET-KEY-1" + "Q" * 58

    v = client.post(PATH + "/restore/verify-async", json={"upload_id": upload_id, "secret_key": secret})
    assert v.status_code == 202
    assert v.json()["preview"]["verify_token"] == token
    assert v.json()["preview"]["safety_snapshot_fits"] is False

    a = client.post(
        PATH + "/restore/apply",
        json={
            "verify_token": token,
            "confirmation": "RESTORE",
            "pause_schedules": True,
            "skip_safety_snapshot": True,
        },
    )
    assert a.status_code == 202
    assert seen == [
        {"op": "verify", "upload_name": f".restore-upload-{upload_id}.tar.gz.age"},
        {"op": "apply", "verify_token": token, "skip_safety_snapshot": True},
    ]

    # Cleanup endpoint removes staged upload
    assert client.delete(PATH + f"/restore/uploads/{upload_id}").status_code == 204
    assert not staged.exists()
