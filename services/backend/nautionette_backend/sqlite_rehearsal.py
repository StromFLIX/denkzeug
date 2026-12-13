"""Verify an upgrade on a disposable SQLite backup, never on the source."""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from .config import settings
from .sqlite_migrations import MigrationDefaults, migrate, open_database


def backup(source: Path, destination: Path) -> None:
    # The SQLite backup API includes committed WAL data; copying the main file
    # directly can miss it. A read-only source URI also fails on typos.
    with (
        closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as origin,
        closing(sqlite3.connect(destination)) as copy,
    ):
        origin.backup(copy)


def rehearse(source: Path, defaults: MigrationDefaults) -> int:
    with TemporaryDirectory(prefix="denkzeug-sqlite-rehearsal-") as directory:
        snapshot = Path(directory) / "snapshot.db"
        backup(source, snapshot)
        with closing(open_database(snapshot)) as conn:
            revision = migrate(conn, defaults)
            if [tuple(row) for row in conn.execute("PRAGMA quick_check")] != [("ok",)]:
                raise RuntimeError("Backend SQLite rehearsal failed quick_check")
            if conn.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise RuntimeError("Backend SQLite rehearsal failed foreign-key validation")
        return revision


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Existing backend nautionette.db (opened read-only)")
    args = parser.parse_args()
    revision = rehearse(
        args.source,
        MigrationDefaults(settings.agent_model or "openai/gpt-4o-mini", settings.default_agent_set),
    )
    print(json.dumps({"status": "ok", "sqlite_schema_revision": revision, "source_modified": False}))


if __name__ == "__main__":
    main()
