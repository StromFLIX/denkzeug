"""Upgrade contracts against real released schemas and an interrupted table rebuild."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Barrier

import pytest
from nautionette_backend import sqlite_migrations as migrations
from nautionette_backend.db import Database
from nautionette_backend.sqlite_rehearsal import rehearse
from nautionette_backend.sqlite_revision_0001 import AUTH_SCHEMA, CORE_SCHEMA

REPO = Path(__file__).resolve().parents[2]
DEFAULTS = migrations.MigrationDefaults("openai/gpt-4o-mini", "default")
# Last released schema at cutover and a direct upgrade skipping several releases.
RELEASES = {
    "v1.39.0": "fa10a6b4a27bb80787ef012f224ad302daf586b0",
    "v1.16.0": "84eb93e8546ae2189f7cad14982e387bcf865e6c",
}


def schema(conn: sqlite3.Connection) -> dict[tuple[str, str], object]:
    result: dict[tuple[str, str], object] = {}
    for kind, name, sql in conn.execute("SELECT type,name,sql FROM sqlite_schema WHERE sql IS NOT NULL"):
        if kind == "table":
            # ADD COLUMN can take a different path to the same logical schema.
            result[kind, name] = (
                sorted(
                    tuple(r)
                    for r in conn.execute(
                        'SELECT name,type,"notnull",dflt_value,pk,hidden FROM pragma_table_xinfo(?)', (name,)
                    )
                ),
                sorted(
                    tuple(r)[2:] for r in conn.execute("SELECT * FROM pragma_foreign_key_list(?)", (name,))
                ),
                sorted(tuple(r)[1:] for r in conn.execute("SELECT * FROM pragma_index_list(?)", (name,))),
            )
        else:
            result[kind, name] = " ".join(sql.split())
    return result


@pytest.mark.parametrize("release", RELEASES)
def test_released_schema_upgrades_and_matches_fresh_install(tmp_path: Path, release: str) -> None:
    # Use release code to build the database instead of deriving it from today's DDL.
    archive = tmp_path / "source.tar"
    with archive.open("wb") as stream:
        subprocess.run(  # noqa: S603 - fixed git command and pinned commits
            [  # noqa: S607
                "git",
                "archive",
                RELEASES[release],
                "services/backend/nautionette_backend",
                "libs/nautionette/src",
            ],
            cwd=REPO,
            stdout=stream,
            check=True,
        )

    source = tmp_path / "source"
    with tarfile.open(archive) as tar:
        tar.extractall(source, filter="data")
    data = tmp_path / "old-data"
    subprocess.run(  # noqa: S603 - fixed Python interpreter and seed script
        [
            sys.executable,
            "-c",
            """
from nautionette_backend.db import db
chat = db.create_chat('Migration rehearsal', 'default')
db.add_message(chat['id'], 'user', 'preserved rehearsal transcript')
""",
        ],
        cwd=source,
        env={
            **os.environ,
            "DATA_DIR": str(data),
            "PYTHONPATH": os.pathsep.join(
                str(source / folder) for folder in ("services/backend", "libs/nautionette/src")
            ),
        },
        check=True,
    )
    path = data / "nautionette.db"
    assert rehearse(path, DEFAULTS) == migrations.schema_target()
    with closing(sqlite3.connect(path)) as source_db:
        assert not source_db.execute("SELECT 1 FROM sqlite_schema WHERE name='schema_migrations'").fetchone()
    upgraded = Database(str(path))
    fresh = Database(str(tmp_path / "fresh.db"))
    with closing(upgraded._conn) as db, closing(fresh._conn) as empty:
        assert schema(db) == schema(empty)
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert (
            db.execute(
                "SELECT content FROM search_documents WHERE search_documents.id IN ("
                "SELECT rowid FROM search_fts WHERE search_fts MATCH 'rehearsal') AND message_id IS NOT NULL"
            ).fetchone()[0]
            == "preserved rehearsal transcript"
        )
        assert db.execute("SELECT count(*) FROM search_vectors").fetchone()[0] == 0


def test_failed_rebuild_and_backfill_are_atomic_and_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "legacy.db"
    with closing(migrations.open_database(path)) as legacy:
        legacy.executescript(
            CORE_SCHEMA + AUTH_SCHEMA.replace("email TEXT UNIQUE", "email TEXT NOT NULL UNIQUE")
        )
        legacy.executescript("""
INSERT INTO auth_users(id,username,email,display_name,role,created_at,updated_at)
VALUES('owner','owner','owner@example.test','Owner','admin',1,1);
INSERT INTO auth_sessions(id,user_id,token_hash,csrf_hash,created_at,last_seen_at,
                          expires_at,access_expires_at,reauth_at)
VALUES('session','owner','session-hash','csrf-hash',1,1,9999999999,9999999999,1);
INSERT INTO chats(id,title,created_at,updated_at) VALUES('old','Legacy chat',1,1);
INSERT INTO messages(id,chat_id,role,content,created_at) VALUES('msg','old','user','preserved transcript',2);
""")
        original = schema(legacy)
    chain = migrations.revisions()

    def fail(conn: sqlite3.Connection, defaults: migrations.MigrationDefaults) -> None:
        chain[0].upgrade(conn, defaults)
        assert conn.execute("SELECT count(*) FROM search_documents").fetchone()[0] == 2
        # Fault after the real rebuild/backfill; an accidental helper commit must be rejected too.
        conn.executescript("SELECT 1;")

    with monkeypatch.context() as injected:
        injected.setattr(migrations, "revisions", lambda: (replace(chain[0], upgrade=fail), *chain[1:]))
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            Database(str(path))
    with closing(migrations.open_database(path)) as legacy:
        assert schema(legacy) == original
        assert (
            legacy.execute("SELECT token_hash FROM auth_sessions WHERE id='session'").fetchone()[0]
            == "session-hash"
        )
    with closing(Database(str(path))._conn) as migrated:
        assert (
            migrated.execute("SELECT token_hash FROM auth_sessions WHERE id='session'").fetchone()[0]
            == "session-hash"
        )
        assert (
            migrated.execute(
                "SELECT [notnull] FROM pragma_table_info('auth_users') WHERE name='email'"
            ).fetchone()[0]
            == 0
        )
        assert migrated.execute("SELECT count(*) FROM search_documents").fetchone()[0] == 2
        assert migrated.execute("PRAGMA foreign_key_check").fetchall() == []
        assert (
            migrated.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
            == migrations.schema_target()
        )


def test_two_writers_make_one_receipt_and_restart_does_not_reapply(tmp_path: Path) -> None:
    path = tmp_path / "shared.db"
    start = Barrier(2, timeout=5)

    def open_at_once() -> int:
        with closing(migrations.open_database(path)) as conn:
            start.wait()
            return migrations.migrate(conn, DEFAULTS)

    with ThreadPoolExecutor(max_workers=2) as pool:
        actions = [pool.submit(open_at_once) for _ in range(2)]
        assert [action.result(timeout=35) for action in actions] == [migrations.schema_target()] * 2
    with closing(migrations.open_database(path)) as conn:
        assert migrations.migrate(conn, DEFAULTS) == migrations.schema_target()
        assert conn.total_changes == 0


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE schema_migrations SET checksum='edited' WHERE version=1",
        "INSERT INTO schema_migrations(version,name,checksum) VALUES(999,'future','unknown')",
    ],
)
def test_invalid_history_refuses_startup(tmp_path: Path, change: str) -> None:
    path = str(tmp_path / "history.db")
    database = Database(path)
    with closing(database._conn):
        database.execute(change)
    with pytest.raises(RuntimeError, match="history mismatch|newer than"):
        Database(path)
