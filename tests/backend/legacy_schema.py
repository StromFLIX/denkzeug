"""Helpers for fixtures that turn a current test DB into a pre-versioning DB."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from nautionette_backend.search_index import load_extension

if TYPE_CHECKING:
    from nautionette_backend.db import Database


def strip_schema_history(db: Database | sqlite3.Connection) -> None:
    """Undo post-baseline DDL before installing the fixture's legacy state.

    These fixtures seed through the current store. Dropping only the receipts
    would leave migrations applied to a schema that claims to be unversioned.
    """
    if isinstance(db, sqlite3.Connection):
        load_extension(db)  # SQLite validates existing vec0 triggers during ALTER TABLE.
    db.execute("ALTER TABLE chats DROP COLUMN source_workflow")
    db.execute("ALTER TABLE workflow_settings DROP COLUMN chat_list_name")
    db.execute("ALTER TABLE agent_profiles DROP COLUMN chat_list_name")
    db.execute("DROP TABLE cli_preferences")
    db.execute("ALTER TABLE cli_chats DROP COLUMN browser_selection")
    db.execute("ALTER TABLE cli_chats DROP COLUMN runtime_config")
    db.execute("DROP TABLE cli_launches")
    db.execute("DROP TABLE cli_listeners")
    db.execute("ALTER TABLE cli_chats DROP COLUMN device_name")
    db.execute("ALTER TABLE cli_chats DROP COLUMN last_seen_at")
    db.execute("DROP TABLE schema_migrations")
