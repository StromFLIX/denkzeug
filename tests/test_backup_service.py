"""Tests for the socketless, networkless `backup-tools` volume helper."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from scripts import backup_restore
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


def test_guard_stops_rsync_when_free_space_drops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rsync = shutil.which("rsync")
    if rsync is None:
        pytest.skip("rsync binary not installed in sandbox container")
    monkeypatch.setattr(volume_helper, "_RSYNC", rsync)
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    with (source / "large").open("wb") as stream:
        stream.truncate(256 * 1024**2)
    checks = 0

    def fail_during_copy(_path: Path, *, pending_bytes: int = 0) -> None:
        nonlocal checks
        assert pending_bytes > 0
        checks += 1
        if checks == 2:
            raise volume_helper.backup_archive.BackupSpaceLow

    monkeypatch.setattr(volume_helper.backup_archive, "check_backup_space", fail_during_copy)
    with pytest.raises(volume_helper.backup_archive.BackupSpaceLow):
        volume_helper._rsync(source, target, guard_space=True)
    assert checks == 2
    assert not (target / "large").exists()
    assert (source / "large").stat().st_size == 256 * 1024**2


def test_guarded_capture_removes_partial_snapshot_before_returning(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    volumes = tmp_path / "volumes"
    volumes.mkdir()
    source = volumes / "projects"
    source.mkdir()
    (source / "live").write_bytes(b"original")
    target = tmp_path / "staging" / "snapshots" / ("a" * 32)
    other_snapshot = target.with_name("b" * 32)
    other_snapshot.mkdir(parents=True)

    def fail_copy(_source: Path, dest: Path, **kwargs: object) -> None:
        assert kwargs["guard_space"] is True
        (dest / "partial").write_bytes(b"partial")
        raise volume_helper.backup_archive.BackupSpaceLow

    monkeypatch.setattr(volume_helper, "_rsync_with_progress", fail_copy)
    monkeypatch.setattr(volume_helper.backup_archive, "check_backup_space", lambda _: None)
    status = volume_helper.main(
        [
            "capture",
            "--volumes",
            str(volumes),
            "--target",
            str(target),
            "--guard-space",
            "--meta-json",
            json.dumps({"core": {"projects": "fixture"}, "dynamic": {}}),
        ]
    )
    assert status == 1
    assert "1 GiB free" in capsys.readouterr().err
    assert not target.exists()
    assert other_snapshot.exists()
    assert (source / "live").read_bytes() == b"original"


@pytest.mark.parametrize("guard_space", [False, True])
def test_volume_helper_inventory_capture_package_verify_and_apply_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, guard_space: bool
) -> None:
    volumes = tmp_path / "volumes"
    volumes.mkdir()
    staging = tmp_path / "staging"
    staging.mkdir()
    archives = tmp_path / "archives"
    archives.mkdir()
    core_map = _seed_volumes(volumes)

    inv = volume_helper.cmd_inventory(volumes, staging)
    assert len(inv["datasets"]) == len(backup_restore.CORE)
    assert all(d["bytes"] >= 0 and d["entries"] >= 1 for d in inv["datasets"])
    assert inv["available_bytes"] > 0
    assert isinstance(inv["staging_device"], int)

    rsync = shutil.which("rsync")
    if rsync is None:
        pytest.skip("rsync binary not installed in sandbox container")
    monkeypatch.setattr(volume_helper, "_RSYNC", rsync)
    monkeypatch.setattr(volume_helper.backup_archive, "MIN_OVERRIDE_FREE_BYTES", 1)

    snap_id = "a" * 32
    snap_root = staging / "snapshots" / snap_id
    meta = {
        "id": snap_id,
        "app": "denkzeug-test",
        "environment": "staging",
        "release": "v1.35.0",
        "created_at": "2026-04-15T03:00:00+00:00",
        "core": core_map,
        "dynamic": {},
        "postgres_image": "sha256:" + "1" * 64,
    }
    captured = volume_helper.cmd_capture(volumes, snap_root, meta, guard_space=guard_space)
    manifest = captured["manifest"]
    assert manifest["id"] == snap_id
    assert manifest["format"] == 2
    assert set(manifest["datasets"]) == backup_restore.CORE

    # Full package -> verify-restore -> apply round trip when `age` is available.
    age, age_keygen = shutil.which("age"), shutil.which("age-keygen")
    if age and age_keygen:
        monkeypatch.setattr(volume_helper, "_AGE", age)
        monkeypatch.setattr(volume_helper.backup_archive, "_AGE", age)
        keyfile = tmp_path / "age.key"
        subprocess.run(  # noqa: S603 -- age-keygen from test PATH
            [age_keygen, "-o", str(keyfile)], check=True, capture_output=True
        )
        recipient = subprocess.check_output(  # noqa: S603 -- age-keygen from test PATH
            [age_keygen, "-y", str(keyfile)], text=True
        ).strip()

        packaged = volume_helper.cmd_package(staging, archives, snap_id, recipient, guard_space=guard_space)
        assert packaged["published_direct"] is True
        archive_path = archives / f"denkzeug-{snap_id}.tar.gz.age"
        assert archive_path.is_file()
        assert archive_path.stat().st_size == packaged["size"]
        assert len(packaged["sha256"]) == 64

        # Discard staged snapshot and verify decrypt+extract from encrypted archive
        volume_helper.cmd_discard(staging, job_id=snap_id, prune_stale=False)
        assert not snap_root.exists()

        token = "b" * 32
        verified = volume_helper.cmd_verify_restore(
            staging, archive_path, token, keyfile.read_text(encoding="utf-8")
        )
        assert verified["manifest"]["id"] == snap_id
        restored_snap = staging / verified["snapshot_rel"]
        assert restored_snap.is_dir()

        chk = volume_helper.cmd_staging_check(staging, verified["snapshot_rel"])
        assert chk["exists"] is True

        # Mutate live volumes and verify cmd_apply restores original state + checksums
        (volumes / "workflows" / "extra.txt").write_text("should disappear", encoding="utf-8")
        (volumes / "workflows" / "workflows.txt").write_text("corrupted", encoding="utf-8")
        applied = volume_helper.cmd_apply(volumes, restored_snap)
        assert set(applied["restored"]) == backup_restore.CORE
        assert not (volumes / "workflows" / "extra.txt").exists()
        assert (volumes / "workflows" / "workflows.txt").read_text(encoding="utf-8") == "payload-workflows"
    else:
        # Still test cmd_apply directly even if age isn't installed locally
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
    assert volume_helper.extract_secret_key(keyfile) == secret
    assert volume_helper.extract_secret_key(secret) == secret
    with pytest.raises(backup_restore.Rejected, match="AGE-SECRET-KEY-1"):
        volume_helper.extract_secret_key("age1" + "q" * 58)
    with pytest.raises(backup_restore.Rejected):
        volume_helper.extract_secret_key("")


def test_discard_removes_staging_dirs_and_only_temporary_uploads(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    snaps = staging / "snapshots"
    snaps.mkdir(parents=True)
    archives = tmp_path / "archives"
    archives.mkdir()

    job_id = "c" * 32
    (snaps / job_id).mkdir()
    (snaps / "prepared-1234").mkdir()
    tmp_upload = archives / ".restore-upload-abc.tar.gz.age"
    tmp_upload.write_bytes(b"tmp")
    saved = archives / f"denkzeug-{job_id}.tar.gz.age"
    saved.write_bytes(b"keep")

    out = volume_helper.cmd_discard(
        staging,
        job_id=job_id,
        names=["prepared-1234"],
        prune_stale=False,
        archives_dir=archives,
        unlink_upload=tmp_upload.name,
    )
    assert set(out["removed"]) == {job_id, "prepared-1234"}
    assert not (snaps / job_id).exists()
    assert not (snaps / "prepared-1234").exists()
    assert not tmp_upload.exists()
    assert saved.exists()

    # Refuses to unlink saved archives via unlink_upload
    volume_helper.cmd_discard(
        staging,
        prune_stale=False,
        archives_dir=archives,
        unlink_upload=saved.name,
    )
    assert saved.exists()


def test_backup_tools_dockerfile_has_no_docker_cli() -> None:
    dockerfile = (Path(__file__).resolve().parents[1] / "services/backup/Dockerfile").read_text(
        encoding="utf-8"
    )
    assert "docker:29-cli" not in dockerfile
    assert "/usr/bin/docker" not in dockerfile
    assert "services.backup.volume_helper" in dockerfile


def test_cli_verify_restore_unlinks_key_file_even_on_error(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    key_file = tmp_path / "age.key"
    key_file.write_text("not-a-valid-key\n", encoding="utf-8")
    rc = volume_helper.main(
        [
            "verify-restore",
            "--staging",
            str(staging),
            "--archive",
            str(tmp_path / "missing.tar.gz.age"),
            "--token",
            "d" * 32,
            "--key-file",
            str(key_file),
        ]
    )
    assert rc == 1
    assert not key_file.exists()


def test_cli_inventory_outputs_valid_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    vols = tmp_path / "vols"
    (vols / "workflows").mkdir(parents=True)
    (vols / "workflows" / "a.py").write_text("x = 1\n", encoding="utf-8")
    staging = tmp_path / "staging"
    staging.mkdir()
    rc = volume_helper.main(["inventory", "--volumes", str(vols), "--staging", str(staging)])
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["ok"] is True
    assert parsed["datasets"][0]["name"] == "workflows"
    assert parsed["available_bytes"] > 0
