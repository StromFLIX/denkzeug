"""Tests for the Compose-native backup service engine, volume helper, and RPC server."""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from scripts import backup_restore
from services.backup import engine as backup_engine
from services.backup import server as backup_server
from services.backup import volume_helper


def _seed_volumes(root: Path) -> dict[str, str]:
    core_keys = sorted(backup_restore.CORE)
    core_map: dict[str, str] = {}
    for key in core_keys:
        vol_dir = root / key
        vol_dir.mkdir(parents=True)
        core_map[key] = f"proj-{key}"
        if key == "backend-data":
            db_path = vol_dir / "nautionette.db"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
            conn.execute("INSERT INTO items (name) VALUES ('hello backup')")
            conn.commit()
            conn.close()
            (vol_dir / "note.txt").write_text("backend note", encoding="utf-8")
        elif key == "postgres-data":
            (vol_dir / "PG_VERSION").write_text("17\n", encoding="ascii")
            (vol_dir / "global").mkdir()
            (vol_dir / "global" / "pg_control").write_bytes(b"pg-control-fixture")
            (vol_dir / "pg_wal").mkdir()
            (vol_dir / "pg_tblspc").mkdir()
        else:
            (vol_dir / f"{key}.txt").write_text(f"payload-{key}", encoding="utf-8")
    return core_map


def test_volume_helper_inventory_capture_and_apply_round_trip(tmp_path: Path) -> None:
    volumes = tmp_path / "volumes"
    volumes.mkdir()
    core_map = _seed_volumes(volumes)

    inv = volume_helper.cmd_inventory(volumes)
    assert len(inv["datasets"]) == len(backup_restore.CORE)
    assert all(d["bytes"] >= 0 and d["entries"] >= 1 for d in inv["datasets"])

    snap_id = "a" * 32
    snap_root = tmp_path / "staging" / snap_id
    meta = {
        "id": snap_id,
        "app": "denkzeug-test",
        "environment": "staging",
        "release": "v1.34.1",
        "created_at": "2026-04-15T03:00:00+00:00",
        "core": core_map,
        "dynamic": {},
        "postgres_image": "sha256:" + "1" * 64,
    }
    meta_path = tmp_path / "meta.json"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    # Skip rsync check if rsync is not installed in the sandbox container
    if not Path("/usr/bin/rsync").exists():
        pytest.skip("rsync binary not installed in sandbox container")

    captured = volume_helper.cmd_capture(volumes, snap_root, meta_path)
    manifest = captured["manifest"]
    assert manifest["id"] == snap_id
    assert manifest["format"] == 2
    assert set(manifest["datasets"]) == backup_restore.CORE

    # Mutate live volumes and verify cmd_apply restores original state + checksums
    (volumes / "workflows" / "extra.txt").write_text("should disappear", encoding="utf-8")
    (volumes / "workflows" / "workflows.txt").write_text("corrupted", encoding="utf-8")

    applied = volume_helper.cmd_apply(volumes, snap_root)
    assert set(applied["restored"]) == backup_restore.CORE
    assert not (volumes / "workflows" / "extra.txt").exists()
    assert (volumes / "workflows" / "workflows.txt").read_text(encoding="utf-8") == "payload-workflows"


def test_sqlite_copy_handles_readonly_dir_with_uncheckpointed_wal(tmp_path: Path) -> None:
    """Reproduces stopped-backend WAL DB on a read-only mount (no -shm file)."""
    src = tmp_path / "src"
    src.mkdir()
    db_file = src / "nautionette.db"
    conn = sqlite3.connect(db_file)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT)")
    conn.execute("INSERT INTO items (val) VALUES ('from-main')")
    conn.commit()
    conn.execute("INSERT INTO items (val) VALUES ('from-wal')")
    conn.commit()

    ro = tmp_path / "ro"
    ro.mkdir()
    (ro / "nautionette.db").write_bytes(db_file.read_bytes())
    wal = src / "nautionette.db-wal"
    if wal.exists():
        (ro / "nautionette.db-wal").write_bytes(wal.read_bytes())
    conn.close()

    os.chmod(ro, 0o500)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    target = out_dir / "nautionette.db"
    try:
        volume_helper._sqlite_copy(ro / "nautionette.db", target)
    finally:
        os.chmod(ro, 0o700)

    with sqlite3.connect(target) as verify:
        rows = [r[0] for r in verify.execute("SELECT val FROM items ORDER BY id").fetchall()]
    assert rows == ["from-main", "from-wal"]
    assert not list(out_dir.glob(".sqlite-stage-*"))


def test_extract_secret_key_accepts_full_keyfile_and_rejects_junk() -> None:
    secret = "AGE-SECRET-KEY-1" + "Q" * 58
    keyfile = f"# created: 2026-04-15T00:00:00Z\n# public key: age1{'q' * 58}\n{secret}\n"
    assert backup_engine._extract_secret_key(keyfile) == secret
    assert backup_engine._extract_secret_key(secret) == secret
    with pytest.raises(backup_restore.Rejected, match="AGE-SECRET-KEY-1"):
        backup_engine._extract_secret_key("age1" + "q" * 58)
    with pytest.raises(backup_restore.Rejected):
        backup_engine._extract_secret_key("")


def test_engine_strictly_scopes_topology_to_own_compose_project(tmp_path: Path, monkeypatch) -> None:
    base, control, archives = tmp_path / "staging", tmp_path / "control", tmp_path / "archives"
    eng = backup_engine.ComposeBackupEngine(
        base_dir=base, control_dir=control, archives_dir=archives, project_override="proj-stage"
    )
    eng._self_cache = backup_engine.SelfIdentity(
        container_id="0" * 64,
        image="sha256:" + "9" * 64,
        project="proj-stage",
        staging_volume="proj-stage_backup-staging",
        archives_volume="proj-stage_backup-archives",
        control_volume="proj-stage_backup-control",
    )

    def make_row(project: str, svc: str, cid_char: str) -> dict:
        mounts = []
        for key, (ms, dest) in backup_engine.storage.DATASETS.items():
            if ms == svc:
                mounts.append({"Type": "volume", "Name": f"{project}-{key}", "Destination": dest, "RW": True})
        return {
            "Id": cid_char * 64,
            "Name": f"/{project}-{svc}-1",
            "Image": "sha256:" + cid_char * 64,
            "Config": {
                "Labels": {"com.docker.compose.project": project, "com.docker.compose.service": svc},
                "Env": [
                    f"APP_ENVIRONMENT={'staging' if project == 'proj-stage' else 'production'}",
                    "APP_RELEASE_TAG=v1.34.1",
                ],
                "StopTimeout": 30,
            },
            "State": {"Status": "running", "Running": True, "Paused": False},
            "HostConfig": {"RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0}},
            "NetworkSettings": {"Networks": {f"{project}-data": {}}},
            "Mounts": mounts,
        }

    # Include BOTH staging and production stacks on the same shared Docker host!
    svcs = sorted(backup_engine.CAPTURE_SERVICES)
    stage_rows = [make_row("proj-stage", s, hex(i + 1)[2:]) for i, s in enumerate(svcs)]
    prod_rows = [make_row("proj-prod", s, hex(i + 1)[2:]) for i, s in enumerate(svcs)]
    # Give prod distinct container IDs
    for idx, row in enumerate(prod_rows):
        row["Id"] = f"f{idx:063d}"

    monkeypatch.setattr(backup_engine, "_rows", lambda: stage_rows + prod_rows)
    monkeypatch.setattr(backup_engine, "_docker", lambda *args, **kwargs: "")

    top, rows = eng._topology()
    assert top.project == "proj-stage"
    assert top.environment == "staging"
    assert all(v.startswith("proj-stage-") for v in top.core_volumes.values())
    assert len(top.members) == len(backup_engine.CAPTURE_SERVICES)
    # Must NOT fail foreign-writer check because prod stack uses its own volumes!
    eng._assert_no_foreign_writers(top, rows)


def test_rows_retries_when_ephemeral_container_vanishes_mid_inspect(monkeypatch) -> None:
    calls: list[tuple[str, ...]] = []
    alive = "a" * 64
    ephemeral = "b" * 64

    def fake_docker(*args: str, timeout: int = 180) -> str:
        calls.append(args)
        if args == ("ps", "-aq", "--no-trunc"):
            # First ps sees the ephemeral container; subsequent ps calls do not.
            return f"{alive}\n{ephemeral}" if len(calls) == 1 else alive
        if args == ("inspect", alive, ephemeral):
            raise backup_restore.Rejected(f"Docker inspect failed: error: no such object: {ephemeral}")
        if args == ("inspect", alive):
            return json.dumps([{"Id": alive}])
        raise AssertionError(f"Unexpected docker call: {args}")

    monkeypatch.setattr(backup_engine, "_docker", fake_docker)
    rows = backup_engine._rows()
    assert rows == [{"Id": alive}]


def test_rows_raises_when_inspect_fails_for_existing_container(monkeypatch) -> None:
    alive = "a" * 64

    def fake_docker(*args: str, timeout: int = 180) -> str:
        if args == ("ps", "-aq", "--no-trunc"):
            return alive
        raise backup_restore.Rejected("Docker inspect failed: permission denied")

    monkeypatch.setattr(backup_engine, "_docker", fake_docker)
    with pytest.raises(backup_restore.Rejected, match="permission denied"):
        backup_engine._rows()


def test_check_postgres_shutdown_in_volume_uses_read_only_dac_read_search(
    tmp_path: Path, monkeypatch
) -> None:
    eng = backup_engine.ComposeBackupEngine(
        base_dir=tmp_path / "staging",
        control_dir=tmp_path / "control",
        archives_dir=tmp_path / "archives",
        project_override="proj-stage",
    )
    eng._self_cache = backup_engine.SelfIdentity(
        container_id="0" * 64,
        image="sha256:" + "9" * 64,
        project="proj-stage",
        staging_volume="proj-stage_backup-staging",
        archives_volume="proj-stage_backup-archives",
        control_volume="proj-stage_backup-control",
    )
    captured: list[tuple[str, ...]] = []

    def fake_docker(*args: str, timeout: int = 180) -> str:
        captured.append(args)
        return "Database cluster state:               shut down\n"

    monkeypatch.setattr(backup_engine, "_docker", fake_docker)
    eng._check_postgres_shutdown_in_volume("snapshots/abc/datasets/postgres-data", "sha256:" + "1" * 64)
    assert len(captured) == 1
    args = captured[0]
    assert "--read-only" in args
    assert "--cap-drop=ALL" in args
    assert "--cap-add=DAC_READ_SEARCH" in args
    assert "--entrypoint" in args and "pg_controldata" in args


def test_stop_services_recovers_all_started_services_on_partial_stop_failure(
    tmp_path: Path, monkeypatch
) -> None:
    eng = backup_engine.ComposeBackupEngine(
        base_dir=tmp_path / "staging",
        control_dir=tmp_path / "control",
        archives_dir=tmp_path / "archives",
        project_override="proj-stage",
    )
    top = backup_engine.StackTopology(
        project="proj-stage",
        environment="staging",
        release="v1.34.1",
        postgres_image="sha256:" + "1" * 64,
        members={
            "1" * 64: {
                "Id": "1" * 64,
                "Config": {
                    "Labels": {"com.docker.compose.service": "docker-broker"},
                    "StopTimeout": 30,
                },
                "HostConfig": {"RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0}},
                "State": {"Status": "running", "Running": True, "Paused": False, "ExitCode": 0},
            },
            "2" * 64: {
                "Id": "2" * 64,
                "Config": {
                    "Labels": {"com.docker.compose.service": "backend"},
                    "StopTimeout": 60,
                },
                "HostConfig": {"RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0}},
                "State": {"Status": "running", "Running": True, "Paused": False, "ExitCode": 0},
            },
        },
        core_volumes={},
        dynamic_volumes={},
        protected_networks=set(),
    )
    events: list[tuple[str, ...]] = []
    states: dict[str, dict] = {
        "1" * 64: {"Status": "running", "Running": True, "Paused": False, "ExitCode": 0},
        "2" * 64: {"Status": "running", "Running": True, "Paused": False, "ExitCode": 0},
    }

    def fake_docker(*args: str, timeout: int = 180) -> str:
        events.append(args)
        if args[0] == "stop":
            cid = args[-1]
            # Simulate backend getting SIGKILL (137) after docker-broker stopped cleanly
            states[cid] = {
                "Status": "exited",
                "Running": False,
                "Paused": False,
                "ExitCode": 137 if cid == "2" * 64 else 0,
            }
        elif args[0] == "start":
            cid = args[-1]
            states[cid] = {
                "Status": "running",
                "Running": True,
                "Paused": False,
                "ExitCode": 0,
                "Health": {"Status": "healthy"},
            }
        return ""

    def fake_inspect(cid: str) -> dict:
        return {"Id": cid, "State": states[cid]}

    monkeypatch.setattr(backup_engine, "_docker", fake_docker)
    monkeypatch.setattr(backup_engine, "_inspect_one", fake_inspect)
    monkeypatch.setattr(backup_engine.time, "sleep", lambda _: None)

    with pytest.raises(backup_restore.Rejected, match="SIGKILL"):
        eng._stop_services(top, ("docker-broker", "backend"))

    # Both services must have been restarted and had their restart policies restored!
    assert ("start", "1" * 64) in events
    assert ("start", "2" * 64) in events
    assert ("update", "--restart=unless-stopped", "1" * 64) in events
    assert ("update", "--restart=unless-stopped", "2" * 64) in events
    assert not (eng.state_dir / backup_engine.JOURNAL).exists()


def test_package_direct_writes_into_archives_dir_without_duplicate_copy(tmp_path: Path, monkeypatch) -> None:
    base, control, archives = tmp_path / "staging", tmp_path / "control", tmp_path / "archives"
    eng = backup_engine.ComposeBackupEngine(
        base_dir=base, control_dir=control, archives_dir=archives, project_override="proj-stage"
    )
    job_id = "d" * 32
    snap = eng.snapshots_dir / job_id
    snap.mkdir(parents=True)
    (snap / "manifest.json").write_text(
        json.dumps(
            {
                "id": job_id,
                "release": "v1.34.1",
                "created_at": "2026-04-15T03:00:00+00:00",
                "bytes": 2048,
                "datasets": {"backend-data": {}},
            }
        ),
        encoding="utf-8",
    )

    def fake_package(snapshot: Path, dest: Path, *, recipient: str) -> str:
        assert snapshot == snap
        assert dest.parent == archives
        dest.write_bytes(b"encrypted-direct-payload")
        return "a" * 64

    monkeypatch.setattr(backup_engine.backup_archive, "package_snapshot", fake_package)
    monkeypatch.setattr(os, "chown", lambda *a, **kw: None)

    reply = eng.package_direct(job_id, "age1" + "q" * 58)
    assert reply["published_direct"] is True
    assert reply["sha256"] == "a" * 64
    assert reply["size"] == len(b"encrypted-direct-payload")
    assert (archives / f"denkzeug-{job_id}.tar.gz.age").read_bytes() == b"encrypted-direct-payload"
    # Zero temporary archive created inside snapshots_dir!
    assert not (eng.snapshots_dir / f"{job_id}.tar.gz.age").exists()


def test_direct_publish_estimate_storage_reduces_required_scratch(tmp_path: Path) -> None:
    from nautionette_backend.backup_storage import DatasetSize, estimate_storage

    target = tmp_path / "archives"
    target.mkdir()
    datasets = [DatasetSize(name="maxio-data", bytes=20 * 1024**3, entries=100)]
    dev = target.stat().st_dev
    legacy = estimate_storage(datasets, 50 * 1024**3, dev, target, direct_publish=False)
    direct = estimate_storage(datasets, 50 * 1024**3, dev, target, direct_publish=True)
    # Direct publish avoids the duplicate encrypted copy in staging (~21 GiB saved on a 20 GiB backup)
    assert direct.scratch.required_bytes < legacy.scratch.required_bytes - 19 * 1024**3


def test_rpc_server_ping_and_restore_verbs(tmp_path: Path, monkeypatch) -> None:
    sock_path = tmp_path / "rpc" / "capture.sock"
    fake_engine = MagicMock(spec=backup_engine.ComposeBackupEngine)
    fake_engine.archives_dir = tmp_path / "archives"
    fake_engine.archives_dir.mkdir()
    archive_id = "b" * 32
    (fake_engine.archives_dir / f"denkzeug-{archive_id}.tar.gz.age").write_bytes(b"ciphertext")
    fake_engine.verify_archive.return_value = {
        "id": archive_id,
        "created_at": "2026-04-15T03:00:00+00:00",
        "release": "v1.34.1",
        "environment": "staging",
        "bytes": 1024,
        "datasets": ["backend-data"],
        "postgres_major": "17",
        "same_environment": True,
        "same_release": True,
    }
    fake_engine.restore_status.return_value = {"status": "idle"}

    # Allow current test UID to connect
    monkeypatch.setattr(backup_server, "APP_UID", os.geteuid())
    monkeypatch.setattr(os, "chown", lambda *a, **kw: None)

    srv = backup_server.BackupRPCServer(sock_path, fake_engine)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        assert backup_server._healthcheck(sock_path) == 0

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.connect(str(sock_path))
            conn.sendall(
                json.dumps(
                    {
                        "operation": "verify_restore",
                        "archive_id": archive_id,
                        "secret_key": "AGE-SECRET-KEY-1" + "Q" * 58,
                    }
                ).encode()
                + b"\n"
            )
            reply = json.loads(conn.makefile("rb").readline())
            assert reply["ok"] is True
            assert reply["restore_preview"]["id"] == archive_id
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)
