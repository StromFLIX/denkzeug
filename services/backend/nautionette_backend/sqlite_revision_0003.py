"""Persist the last reported CLI settings and browser model selection."""

import sqlite3

from .sqlite_migrations import MigrationDefaults, execute_script


def upgrade(conn: sqlite3.Connection, _defaults: MigrationDefaults) -> None:
    execute_script(
        conn,
        """
        ALTER TABLE cli_chats ADD COLUMN runtime_config TEXT;
        ALTER TABLE cli_chats ADD COLUMN browser_selection TEXT;
        """,
    )
