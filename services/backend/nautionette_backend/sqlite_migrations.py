"""Run the backend SQLite migration chain before serving requests."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MigrationDefaults:
    agent_model: str
    agent_set: str


@dataclass(frozen=True, slots=True)
class Revision:
    number: int
    name: str
    checksum: str
    upgrade: Callable[[sqlite3.Connection, MigrationDefaults], None]
    rebuild_parent_tables: bool = False


# Append a new entry for each revision; never replace a shipped checksum.
_PINNED_CHECKSUMS = (
    "66301d4bf125dc7c25be0a2b923b7ff4d65859a3702b50457385e4351af6b9e5",
    "3f153ec26745c23bdcfe3637af1411f0092258993af60a63e9a3b3f9f04d27e3",
    "d1f1c3cc46dc33d60293b6b34a40f48e2d65e1ce12422c23a79ce7fc70161bd2",
    "cb1e1347718376457b48f0f779af93fe927838ce8ab922dbefde410282860dd0",
    "643db053c40cdfdafd71a91c57dc9e6da84194a3c118fdfa4cfb9ac8c2d1057c",
)


def schema_target() -> int:
    return len(_PINNED_CHECKSUMS)


def open_database(path: str | Path) -> sqlite3.Connection:
    """Configure both live and rehearsal connections identically."""
    from .access import human_id
    from .search_index import load_extension

    conn = sqlite3.connect(path, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        load_extension(conn)  # SQLite validates existing vec0 triggers during ALTER TABLE.
        conn.create_function("access_user_id", 0, human_id)
    except BaseException:
        conn.close()
        raise
    return conn


def revisions() -> tuple[Revision, ...]:
    from . import (
        sqlite_revision_0001,
        sqlite_revision_0002,
        sqlite_revision_0003,
        sqlite_revision_0004,
        sqlite_revision_0005,
    )

    definitions = (
        (sqlite_revision_0001, "reconcile pre-versioning backend schema", True),
        (sqlite_revision_0002, "CLI runner presence and session requests", False),
        (sqlite_revision_0003, "CLI session configuration", False),
        (sqlite_revision_0004, "Account CLI preferences", False),
        (sqlite_revision_0005, "Chat list metadata", False),
    )
    chain: list[Revision] = []
    for index, (module, name, rebuild) in enumerate(definitions):
        checksum = hashlib.sha256(Path(module.__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        if checksum != _PINNED_CHECKSUMS[index]:
            raise RuntimeError(f"Backend SQLite revision {index + 1} does not match its pinned checksum")
        chain.append(Revision(index + 1, name, checksum, module.upgrade, rebuild))
    return tuple(chain)


def execute_script(conn: sqlite3.Connection, script: str) -> None:
    """Execute complete statements (including triggers) without an implicit commit."""
    statement = ""
    for chunk in script.splitlines(keepends=True):
        statement += chunk
        if sqlite3.complete_statement(statement):
            conn.execute(statement)
            statement = ""
    if statement.strip():
        raise ValueError("Incomplete migration SQL statement")


def _guard_transaction(action: int, *_: str | None) -> int:
    # Reject commits (including executescript's implicit commit), rollbacks,
    # and nested BEGINs while revision code owns neither the lock nor the receipt.
    return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_TRANSACTION else sqlite3.SQLITE_OK


@contextmanager
def write_transaction(conn: sqlite3.Connection, *, rebuild_parent_tables: bool = False) -> Generator[None]:
    if conn.in_transaction:
        raise RuntimeError("Migration requires an idle SQLite connection")
    foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    if rebuild_parent_tables:
        conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        if rebuild_parent_tables and foreign_keys:
            conn.execute("PRAGMA foreign_keys=ON")


def _history(conn: sqlite3.Connection, chain: tuple[Revision, ...]) -> int:
    has_history = conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='schema_migrations'"
    ).fetchone()
    if not has_history:
        return 0
    rows = conn.execute("SELECT version, name, checksum FROM schema_migrations ORDER BY version").fetchall()
    if not rows:
        raise RuntimeError("Backend SQLite migration history is empty")
    for index, row in enumerate(rows):
        version = row[0]
        if index >= len(chain):
            raise RuntimeError(f"Backend SQLite revision {version} is newer than this build supports")
        expected = chain[index]
        if tuple(row) != (expected.number, expected.name, expected.checksum):
            raise RuntimeError(f"Backend SQLite migration history mismatch at revision {expected.number}")
    return len(rows)


def migrate(conn: sqlite3.Connection, defaults: MigrationDefaults) -> int:
    chain = revisions()
    if len(chain) != schema_target() or tuple(revision.number for revision in chain) != tuple(
        range(1, schema_target() + 1)
    ):
        raise RuntimeError("Backend SQLite migration definitions must be consecutive and start at 1")
    target = chain[-1].number
    if conn.in_transaction:
        raise RuntimeError("Migration requires an idle SQLite connection")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    # Already current installations need no schema writes or backfill scans.
    current = _history(conn, chain)
    if current != target:
        log.info("Backend SQLite upgrade required: current=%d target=%d", current, target)
    for revision in chain[current:]:
        with write_transaction(conn, rebuild_parent_tables=revision.rebuild_parent_tables):
            # Another process may have upgraded between our read and the writer lock.
            if _history(conn, chain) >= revision.number:
                continue
            log.info("Applying backend SQLite revision %d: %s", revision.number, revision.name)
            conn.set_authorizer(_guard_transaction)
            try:
                revision.upgrade(conn, defaults)
            finally:
                conn.set_authorizer(None)
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise RuntimeError(f"Backend SQLite revision {revision.number} failed foreign-key validation")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, name TEXT NOT NULL, checksum TEXT NOT NULL, "
                "applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            conn.execute(
                "INSERT INTO schema_migrations (version, name, checksum) VALUES (?, ?, ?)",
                (revision.number, revision.name, revision.checksum),
            )
    # No request should be served from a connection without FK enforcement or WAL.
    mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    if mode not in {"wal", "memory"} or not conn.execute("PRAGMA foreign_keys").fetchone()[0]:
        raise RuntimeError("Backend SQLite requires WAL and foreign-key enforcement")
    log.info("Backend SQLite schema ready: current=%d target=%d", target, target)
    return target
