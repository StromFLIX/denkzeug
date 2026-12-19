"""Store account-scoped CLI preferences."""

import sqlite3

from .sqlite_migrations import MigrationDefaults


def upgrade(conn: sqlite3.Connection, defaults: MigrationDefaults) -> None:
    conn.execute("""
        CREATE TABLE cli_preferences (
            user_id TEXT PRIMARY KEY REFERENCES auth_users(id) ON DELETE CASCADE,
            enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
            default_agent_id TEXT REFERENCES agent_profiles(id) ON DELETE SET NULL,
            browser_prompts INTEGER NOT NULL CHECK(browser_prompts IN (0,1)),
            share_tool_details INTEGER NOT NULL CHECK(share_tool_details IN (0,1))
        )
        """)
