"""Store chat list labels and the workflow that created a conversation."""

import sqlite3

from .sqlite_migrations import MigrationDefaults


def upgrade(conn: sqlite3.Connection, defaults: MigrationDefaults) -> None:
    conn.execute("ALTER TABLE agent_profiles ADD COLUMN chat_list_name TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE workflow_settings ADD COLUMN chat_list_name TEXT NOT NULL DEFAULT ''")
    conn.execute("ALTER TABLE chats ADD COLUMN source_workflow TEXT")
    # A run using an existing chat is not its origin. Restore only known creators.
    conn.execute("""
        UPDATE chats SET source_workflow = (
            SELECT r.workflow FROM workflow_run_chats w JOIN runs r ON r.id = w.run_id
            WHERE w.chat_id = chats.id AND w.created_chat = 1 AND r.owner_user_id IS chats.owner_user_id
            ORDER BY r.created_at, r.id LIMIT 1
        )
        WHERE id IN (SELECT chat_id FROM workflow_run_chats WHERE created_chat = 1)
        """)
