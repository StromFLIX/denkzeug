import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from scripts import backup_restore, backup_seal


@pytest.fixture
def sources(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, backup_seal.Dataset]:
    # Unit-test the sealer independently of the root-owned host and Docker.
    monkeypatch.setattr(backup_restore, "private", backup_restore.directory)
    monkeypatch.setattr(backup_restore, "check_postgres_shutdown", lambda *_: None)
    monkeypatch.setattr(backup_seal.os, "sync", lambda: None)

    def transfer(source: Path, target: Path) -> None:
        shutil.copytree(source, target, symlinks=True, dirs_exist_ok=True)

    def copy_other(*args: str, timeout: int) -> str:
        source, target = (Path(arg) for arg in args[-2:])
        shutil.copytree(source, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("nautionette.db*"))
        return ""

    monkeypatch.setattr(backup_seal, "transfer", transfer)
    monkeypatch.setattr(backup_restore, "command", copy_other)
    records: dict[str, backup_seal.Dataset] = {}
    for name in backup_restore.CORE:
        volume = f"fixture_{name}"
        path = tmp_path / "engine" / volume / "_data"
        path.mkdir(parents=True)
        (path / "fixture").write_text(name)
        records[name] = {"name": volume, "mountpoint": path, "labels": {}}
    pg = records["postgres-data"]["mountpoint"]
    for name in ("pg_wal", "pg_tblspc", "global"):
        (pg / name).mkdir()
    (pg / "PG_VERSION").write_text("17\n")
    (pg / "global" / "pg_control").write_bytes(b"not a real cluster; native verification is mocked")
    return records


def test_sealed_point_has_complete_inventory_and_includes_committed_wal(tmp_path, sources):
    root = tmp_path / ("a" * 32)
    source = sources["backend-data"]["mountpoint"] / "nautionette.db"
    checks = []
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE demo (payload TEXT)")
        conn.execute("INSERT INTO demo VALUES ('from WAL')")
        conn.commit()
        assert source.with_name("nautionette.db-wal").stat().st_size > 0
        backup_seal.seal(
            root,
            project="fixture",
            environment="development",
            release="v1.2.3",
            core=sources,
            dynamic={},
            postgres_image="sha256:" + "0" * 64,
            verify_fence=lambda: checks.append(True),
        )
    assert checks == [True, True]
    manifest = backup_restore.verify(root)
    assert set(manifest["datasets"]) == backup_restore.CORE
    database = root / "datasets/backend-data/nautionette.db"
    assert not database.with_name("nautionette.db-wal").exists()
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("SELECT payload FROM demo").fetchall() == [("from WAL",)]


def test_seal_discards_point_if_fence_is_lost(tmp_path, sources):
    root = tmp_path / ("b" * 32)
    with closing(sqlite3.connect(sources["backend-data"]["mountpoint"] / "nautionette.db")) as conn:
        conn.execute("CREATE TABLE demo (payload TEXT)")
    checked = False

    def verify() -> None:
        nonlocal checked
        if checked:
            raise backup_restore.Rejected("fence lost")
        checked = True

    with pytest.raises(backup_restore.Rejected, match="fence lost"):
        backup_seal.seal(
            root,
            project="fixture",
            environment="development",
            release="v1.2.3",
            core=sources,
            dynamic={},
            postgres_image="sha256:" + "0" * 64,
            verify_fence=verify,
        )
    assert not root.exists()
