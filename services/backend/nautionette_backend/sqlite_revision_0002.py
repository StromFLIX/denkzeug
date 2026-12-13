"""Track named CLI runners and short-lived browser session requests."""

import sqlite3

from .sqlite_migrations import MigrationDefaults, execute_script


def upgrade(conn: sqlite3.Connection, _defaults: MigrationDefaults) -> None:
    execute_script(
        conn,
        """
        ALTER TABLE cli_chats ADD COLUMN device_name TEXT;
        ALTER TABLE cli_chats ADD COLUMN last_seen_at REAL;
        CREATE TABLE cli_listeners (
            device_id TEXT PRIMARY KEY REFERENCES api_keys(id) ON DELETE CASCADE,
            runner_id TEXT NOT NULL,
            name TEXT NOT NULL,
            last_seen_at REAL NOT NULL,
            connected_until REAL NOT NULL,
            available INTEGER NOT NULL
        );
        CREATE TABLE cli_launches (
            id TEXT PRIMARY KEY,
            device_id TEXT NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
            listener_id TEXT NOT NULL,
            agent_id TEXT,
            expires_at REAL NOT NULL,
            state TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','claimed','ready','failed')),
            chat_id TEXT REFERENCES chats(id) ON DELETE SET NULL
        );
        CREATE INDEX cli_launches_device ON cli_launches(device_id, listener_id, state);
        CREATE INDEX cli_launches_expiry ON cli_launches(expires_at);
        """,
    )
