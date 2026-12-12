"""SQLite storage: chats, messages, runs and settings.

PocketBase-shaped in spirit (one file, no server), plain sqlite3 in practice.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypedDict

from nautionette.ids import new_id

from .auth_store import install as install_auth_schema
from .config import settings
from .db_telemetry import observed_lock
from .migrations import (
    add_agent_grouping,
    add_delegated_chat_tree,
    remove_dashboards,
    remove_internet_approval,
    remove_miniapps,
)
from .output_ids import publication_request_id
from .search_index import install as install_search_index
from .search_index import load_extension as load_search_extension
from .workflow_task_titles import repair_legacy_titles

_SCHEMA = """
CREATE TABLE IF NOT EXISTS mcp_cli_oauth (
    name TEXT PRIMARY KEY,
    config TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mcp_oauth_setups (
    name TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    profile TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS mcp_http_oauth (
    name TEXT PRIMARY KEY,
    profile TEXT NOT NULL,
    secret TEXT NOT NULL,
    status TEXT NOT NULL,
    expires_at REAL NOT NULL,
    retry_at REAL NOT NULL,
    revision TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mcp_oauth_tools (
    name TEXT PRIMARY KEY,
    server TEXT NOT NULL REFERENCES mcp_http_oauth(name) ON DELETE CASCADE,
    schema TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mcp_oauth_waits (
    id TEXT PRIMARY KEY,
    turn_id TEXT NOT NULL REFERENCES chat_turns(id) ON DELETE CASCADE,
    tool_call_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    server TEXT NOT NULL,
    deadline REAL NOT NULL,
    state TEXT NOT NULL,
    UNIQUE(turn_id, tool_call_id)
);
CREATE TABLE IF NOT EXISTS chats (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    agent_set TEXT NOT NULL DEFAULT 'default',
    model TEXT,
    tools TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    promoted_to TEXT
);
CREATE TABLE IF NOT EXISTS chat_drafts (
    chat_id TEXT PRIMARY KEY REFERENCES chats(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    mutation_id TEXT NOT NULL,
    content TEXT NOT NULL,
    attachment_ids TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    meta TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, created_at);
CREATE INDEX IF NOT EXISTS messages_created ON messages(created_at, id);
CREATE TABLE IF NOT EXISTS chat_images (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    message_id TEXT REFERENCES messages(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size INTEGER NOT NULL,
    data BLOB NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_images_chat ON chat_images(chat_id);
CREATE TABLE IF NOT EXISTS chat_outputs (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    current_revision INTEGER NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_outputs_chat ON chat_outputs(chat_id, updated_at);
CREATE TABLE IF NOT EXISTS chat_output_revisions (
    output_id TEXT NOT NULL REFERENCES chat_outputs(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    turn_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    manifest TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (output_id, revision),
    UNIQUE (turn_id, request_id)
);
CREATE TABLE IF NOT EXISTS chat_output_files (
    id TEXT PRIMARY KEY,
    output_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    role TEXT NOT NULL,
    size INTEGER NOT NULL,
    data BLOB,
    preview BLOB,
    object_key TEXT,
    preview_key TEXT,
    preview_size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    FOREIGN KEY (output_id, revision) REFERENCES chat_output_revisions(output_id, revision) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS chat_output_files_revision ON chat_output_files(output_id, revision);
-- An object is registered BEFORE contacting S3. Cascades enqueue deletion in
-- the same metadata transaction, so a crash or unavailable S3 cannot leak it.
CREATE TABLE IF NOT EXISTS output_storage_objects (
    key TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    kind TEXT NOT NULL,
    state TEXT NOT NULL,
    delete_after REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_output_uploads (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    payload TEXT NOT NULL,
    reserved_bytes INTEGER NOT NULL,
    expires_at REAL NOT NULL,
    UNIQUE(turn_id, request_id)
);
CREATE TABLE IF NOT EXISTS chat_output_upload_files (
    upload_id TEXT NOT NULL REFERENCES chat_output_uploads(id) ON DELETE CASCADE,
    object_key TEXT NOT NULL,
    PRIMARY KEY(upload_id, object_key)
);
CREATE TRIGGER IF NOT EXISTS output_upload_file_deleted AFTER DELETE ON chat_output_upload_files BEGIN
    UPDATE output_storage_objects SET state = 'delete' WHERE key = OLD.object_key;
END;
CREATE TABLE IF NOT EXISTS output_cleanup_plans (
    id TEXT PRIMARY KEY,
    items TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_calls (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    parent_turn_id TEXT NOT NULL,
    root_turn_id TEXT NOT NULL,
    parent_chat_id TEXT NOT NULL,
    child_chat_id TEXT,
    child_turn_id TEXT NOT NULL UNIQUE,
    target_agent_id TEXT NOT NULL,
    depth INTEGER NOT NULL,
    limits TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    error TEXT,
    UNIQUE(parent_turn_id, request_id)
);
CREATE INDEX IF NOT EXISTS agent_calls_root ON agent_calls(root_turn_id);
CREATE TABLE IF NOT EXISTS chat_turns (
    id TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    user_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    state TEXT NOT NULL DEFAULT 'running',
    steps TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS chat_turn_running ON chat_turns(chat_id) WHERE state = 'running';
CREATE INDEX IF NOT EXISTS chat_turn_user ON chat_turns(user_id);
-- Diagnostics join turns to events by chat. Without this index SQLite scans and
-- parses the entire event history while holding the shared database lock.
CREATE INDEX IF NOT EXISTS chat_turn_chat ON chat_turns(chat_id, id);
CREATE INDEX IF NOT EXISTS chat_turn_activity ON chat_turns(state, chat_id)
    WHERE state IN ('running', 'queued');
CREATE TABLE IF NOT EXISTS chat_turn_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    turn_id TEXT NOT NULL REFERENCES chat_turns(id) ON DELETE CASCADE,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_turn_events_turn ON chat_turn_events(turn_id, seq);
CREATE INDEX IF NOT EXISTS chat_turn_usage ON chat_turn_events(turn_id, seq)
    WHERE json_extract(payload, '$.type') IN ('usage','result');
-- Summaries need metadata, not streaming text or potentially huge tool results.
-- Keep these predicates aligned with routers/chat_inspection.py (plan-tested).
CREATE INDEX IF NOT EXISTS chat_turn_event_tools
    ON chat_turn_events(turn_id, json_extract(payload, '$.name'))
    WHERE json_extract(payload, '$.type') = 'tool';
CREATE INDEX IF NOT EXISTS chat_turn_event_tool_errors ON chat_turn_events(turn_id)
    WHERE json_extract(payload, '$.type') = 'tool_done' AND json_extract(payload, '$.error') = 1;
CREATE INDEX IF NOT EXISTS chat_turn_event_failures ON chat_turn_events(turn_id, seq)
    WHERE (json_extract(payload, '$.type') = 'error' OR
    (json_extract(payload, '$.type') = 'result' AND json_extract(payload, '$.ok') = 0) OR
    (json_extract(payload, '$.type') = 'done' AND
    COALESCE(json_extract(payload, '$.message.meta.error'), '') != ''));
CREATE TABLE IF NOT EXISTS cli_chats (
    chat_id TEXT PRIMARY KEY REFERENCES chats(id) ON DELETE CASCADE,
    device_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    runner_id TEXT NOT NULL,
    connected_until REAL NOT NULL,
    browser_enabled INTEGER NOT NULL DEFAULT 0,
    UNIQUE(device_id, session_id)
);
CREATE TABLE IF NOT EXISTS cli_turns (
    turn_id TEXT PRIMARY KEY REFERENCES chat_turns(id) ON DELETE CASCADE,
    runner_id TEXT,
    browser_prompt INTEGER NOT NULL DEFAULT 0,
    last_seq INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS cli_tool_calls (
    turn_id TEXT NOT NULL REFERENCES cli_turns(turn_id) ON DELETE CASCADE,
    call_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    result TEXT,
    PRIMARY KEY(turn_id, call_id)
);
-- Keep identity tombstones after chat deletion: a workflow retry must not replay side effects.
CREATE TABLE IF NOT EXISTS workflow_agent_tasks (
    key TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    prompt_hash TEXT NOT NULL,
    admitted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    workflow TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    run_id TEXT,
    trigger TEXT NOT NULL,
    input TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'started',
    result TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_workflow ON runs(workflow, created_at);
CREATE INDEX IF NOT EXISTS runs_workflow_id ON runs(workflow_id);
CREATE INDEX IF NOT EXISTS runs_created ON runs(created_at, workflow_id);
CREATE TABLE IF NOT EXISTS workflow_run_chats (
    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
    chat_id TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1,
    created_chat INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS workflow_run_chats_chat ON workflow_run_chats(chat_id);
-- Completion and delivery are separate durable obligations. Old terminal runs
-- are intentionally not backfilled: that would replay historical notifications.
CREATE TABLE IF NOT EXISTS run_deliveries (
    run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,
    state TEXT NOT NULL CHECK(state IN ('pending', 'delivered', 'skipped')),
    chat_id TEXT,
    message_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    retry_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS run_deliveries_pending ON run_deliveries(state, retry_at);
CREATE INDEX IF NOT EXISTS run_deliveries_chat ON run_deliveries(chat_id) WHERE state = 'delivered';
-- Server-originated messages enter native context only at the next safe turn
-- boundary. Keep the source identity when copying a branched conversation.
CREATE TABLE IF NOT EXISTS chat_context_messages (
    message_id TEXT PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    source_id TEXT NOT NULL,
    imported INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS workflow_calls (
    workflow_id TEXT NOT NULL,
    call_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    statistics TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (workflow_id, call_id)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS events_scope ON events(scope, id);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_profiles (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE,
    description TEXT NOT NULL DEFAULT '',
    config TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS hidden_agents (
    user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL REFERENCES agent_profiles(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, agent_id)
);
-- Not part of the shared agent profile or the model-facing agent API.
CREATE TABLE IF NOT EXISTS agent_dreams (
    agent_id TEXT PRIMARY KEY REFERENCES agent_profiles(id) ON DELETE CASCADE,
    environment TEXT,
    at TEXT,
    timezone TEXT,
    enabled_at REAL,
    schedule_revision INTEGER NOT NULL DEFAULT 0,
    revision INTEGER NOT NULL DEFAULT 0,
    dream TEXT NOT NULL DEFAULT '',
    updated_at REAL,
    last_window_end REAL,
    last_attempt_at REAL,
    last_status TEXT,
    last_error TEXT,
    last_run_id TEXT
);
CREATE TABLE IF NOT EXISTS pi_package_installations (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    allow_scripts INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    metadata TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pi_package_revisions (
    id TEXT PRIMARY KEY,
    installation_id TEXT NOT NULL REFERENCES pi_package_installations(id),
    filters TEXT NOT NULL DEFAULT '{}',
    configuration TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS workflow_settings (
    name TEXT PRIMARY KEY,
    disabled INTEGER NOT NULL DEFAULT 0,
    chat_mode TEXT NOT NULL DEFAULT 'same',
    chat_id TEXT,
    self_healing_enabled INTEGER NOT NULL DEFAULT 0,
    self_healing_max_attempts INTEGER NOT NULL DEFAULT 1,
    self_healing_model TEXT,
    self_healing_reasoning_effort TEXT
);
CREATE TABLE IF NOT EXISTS workflow_self_heal_attempts (
    id TEXT PRIMARY KEY,
    workflow TEXT NOT NULL,
    root_workflow_id TEXT NOT NULL,
    failed_workflow_id TEXT NOT NULL UNIQUE,
    attempt INTEGER NOT NULL,
    max_attempts INTEGER NOT NULL,
    chat_id TEXT,
    turn_id TEXT,
    retry_workflow_id TEXT,
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS workflow_self_heal_workflow ON workflow_self_heal_attempts(workflow, created_at);
CREATE INDEX IF NOT EXISTS workflow_self_heal_retry ON workflow_self_heal_attempts(retry_workflow_id);
CREATE INDEX IF NOT EXISTS workflow_self_heal_status ON workflow_self_heal_attempts(status);
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    repository_id INTEGER NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    default_branch TEXT NOT NULL,
    status TEXT NOT NULL,
    error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS project_worktree_activity (
    project_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    last_used_at REAL NOT NULL,
    PRIMARY KEY (project_id, chat_id)
);
CREATE TABLE IF NOT EXISTS project_leases (
    project_id TEXT NOT NULL REFERENCES projects(id),
    turn_id TEXT NOT NULL REFERENCES chat_turns(id) ON DELETE CASCADE,
    PRIMARY KEY (project_id, turn_id)
);
CREATE TABLE IF NOT EXISTS github_project_connections (
    id TEXT PRIMARY KEY,
    config TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS github_app_setups (
    state_hash TEXT PRIMARY KEY,
    browser_hash TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL,
    expires_at REAL NOT NULL,
    public_url TEXT NOT NULL,
    organization TEXT NOT NULL,
    config TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS github_issue_chats (
    thread_key TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS github_mentions (
    id TEXT PRIMARY KEY,
    connection_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    retry_at REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS github_webhook_deliveries (
    id TEXT PRIMARY KEY,
    received_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS model_health (
    model TEXT PRIMARY KEY,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_failed_at REAL,
    last_reason TEXT,
    updated_at REAL NOT NULL
);
"""

# Applied on every start; each one fails harmlessly once it is already in place.
_MIGRATIONS = (
    "ALTER TABLE runs ADD COLUMN statistics_version INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE workflow_run_chats ADD COLUMN root_workflow_id TEXT",
    "ALTER TABLE projects ADD COLUMN connection_id TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE pi_package_installations ADD COLUMN default_revision_id TEXT",
    "ALTER TABLE chat_turns ADD COLUMN context TEXT",
    "ALTER TABLE chat_turns ADD COLUMN timing TEXT",
    "ALTER TABLE chat_turns ADD COLUMN job TEXT",
    "ALTER TABLE chat_turns ADD COLUMN stop_requested INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE chat_turns ADD COLUMN started_at REAL",
    "ALTER TABLE chat_turns ADD COLUMN finished_at REAL",
    "ALTER TABLE chat_turns ADD COLUMN steered_into TEXT REFERENCES chat_turns(id) ON DELETE CASCADE",
    "ALTER TABLE chats ADD COLUMN pi_session_id TEXT",
    "ALTER TABLE chats ADD COLUMN parent_chat_id TEXT",
    "ALTER TABLE chats ADD COLUMN parent_chat_title TEXT",
    "ALTER TABLE chats ADD COLUMN queue_paused INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE chats ADD COLUMN timeout_exempt INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE chats ADD COLUMN model TEXT",
    "ALTER TABLE chats ADD COLUMN reasoning_effort TEXT",
    "ALTER TABLE chats ADD COLUMN agent_id TEXT",
    "ALTER TABLE agent_profiles ADD COLUMN allowed_subagents TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE chats ADD COLUMN agent_name TEXT",
    "ALTER TABLE chats ADD COLUMN system_prompt TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE agent_profiles ADD COLUMN image TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE chats ADD COLUMN packages TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE chats ADD COLUMN package_commands TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE chats ADD COLUMN tools TEXT",
    "ALTER TABLE chats ADD COLUMN tool_exposure TEXT",
    "ALTER TABLE chats ADD COLUMN project_ids TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE chats ADD COLUMN last_read_message_id TEXT",
    "ALTER TABLE chats ADD COLUMN marked_unread INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE chats ADD COLUMN read_revision INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE chats ADD COLUMN last_message_at REAL",
    "ALTER TABLE chats ADD COLUMN last_user_message_at REAL",
    "ALTER TABLE chats ADD COLUMN last_activity_at REAL",
    # Legacy titles have no provenance: protect them rather than guessing which were manual.
    "ALTER TABLE chats ADD COLUMN title_state TEXT NOT NULL DEFAULT 'manual'",
    "ALTER TABLE chats ADD COLUMN title_revision INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE chat_outputs ADD COLUMN next_revision INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE chat_output_files ADD COLUMN object_key TEXT",
    "ALTER TABLE chat_output_files ADD COLUMN preview_key TEXT",
    "ALTER TABLE chat_output_files ADD COLUMN preview_size INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE chat_output_files ADD COLUMN sha256 TEXT",
    "ALTER TABLE agent_profiles ADD COLUMN system INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE workflow_settings ADD COLUMN self_healing_enabled INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE workflow_settings ADD COLUMN self_healing_max_attempts INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE workflow_settings ADD COLUMN self_healing_model TEXT",
    "ALTER TABLE workflow_settings ADD COLUMN self_healing_reasoning_effort TEXT",
)

_EDITABLE_CHAT_COLUMNS = (
    "title",
    "agent_set",
    "model",
    "reasoning_effort",
    "tools",
    "tool_exposure",
    "project_ids",
    "agent_id",
    "agent_name",
    "agent_customized",
    "system_prompt",
    "packages",
    "timeout_exempt",
)
_EDITABLE_WORKFLOW_COLUMNS = (
    "disabled",
    "chat_mode",
    "chat_id",
    "self_healing_enabled",
    "self_healing_max_attempts",
    "self_healing_model",
    "self_healing_reasoning_effort",
)

WORKFLOW_DEFAULTS = {
    "disabled": False,
    "chat_mode": "same",
    "chat_id": None,
    "self_healing_enabled": False,
    "self_healing_max_attempts": 1,
    "self_healing_model": None,
    "self_healing_reasoning_effort": None,
}

# Only incoming, saved replies count as unread; queue edits and user messages do not.
_CHAT_UNREAD = """(marked_unread = 1 OR EXISTS (
    SELECT 1 FROM messages m WHERE m.chat_id = chats.id AND m.role = 'assistant'
    AND json_extract(m.meta, '$.workflow_activity') IS NULL
    AND m.rowid > COALESCE((SELECT rowid FROM messages WHERE id = chats.last_read_message_id), 0)
)) AS unread"""


def _dump_tools(tools: list[str] | None) -> str | None:
    """None means every tool the gateway federates; a list narrows it."""
    return None if tools is None else json.dumps(sorted(set(tools)))


class AgentActivityCounts(TypedDict):
    running: int
    queued: int


class ChatActivity(TypedDict):
    running: int
    queued: int
    agents: dict[str, AgentActivityCounts]


class WorkflowSelfHealingRecord(TypedDict):
    enabled: bool
    max_attempts: int
    model: str | None
    reasoning_effort: str | None


class WorkflowSettingsRecord(TypedDict):
    name: str
    disabled: bool
    chat_mode: str
    chat_id: str | None
    self_healing: WorkflowSelfHealingRecord


class ChatWorkflowAttempt(TypedDict):
    root_id: str
    attempt: int
    status: str
    healing: bool
    finishing: bool
    started_at: float
    ended_at: float | None


class ChatSnapshot(TypedDict):
    chat: dict[str, Any] | None
    messages: list[dict[str, Any]]
    active_turn: dict[str, Any] | None
    outputs: list[dict[str, Any]]


class EventRecord(TypedDict):
    id: int
    scope: str
    kind: str
    payload: dict[str, Any]
    created_at: float


class Database:
    def __init__(self, path: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        load_search_extension(self._conn)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        with self._lock:
            existing = (
                self._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'"
                ).fetchone()
                is not None
            )
            self._conn.executescript(_SCHEMA)
            self._conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES ('legacy_install_defaults', ?)",
                (json.dumps(existing),),
            )
            for statement in _MIGRATIONS:
                try:
                    self._conn.execute(statement)
                except sqlite3.OperationalError:
                    pass  # already applied
            self._conn.execute(
                "UPDATE chat_outputs SET next_revision = MAX(next_revision, "
                "COALESCE((SELECT MAX(revision) + 1 FROM chat_output_revisions "
                "WHERE output_id = chat_outputs.id), 1))"
            )
            # Old installations required a BLOB. Rebuild only that table so a
            # verified S3 migration can release bytes with NULL, not retain them.
            columns = self._conn.execute("PRAGMA table_info(chat_output_files)").fetchall()
            if any(column["name"] == "data" and column["notnull"] for column in columns):
                self._conn.execute("ALTER TABLE chat_output_files RENAME TO chat_output_files_legacy")
                self._conn.execute(
                    "CREATE TABLE chat_output_files (id TEXT PRIMARY KEY, output_id TEXT NOT NULL, "
                    "revision INTEGER NOT NULL, name TEXT NOT NULL, "
                    "mime_type TEXT NOT NULL, role TEXT NOT NULL, "
                    "size INTEGER NOT NULL, data BLOB, preview BLOB, object_key TEXT, preview_key TEXT, "
                    "preview_size INTEGER NOT NULL DEFAULT 0, sha256 TEXT, "
                    "FOREIGN KEY (output_id, revision) REFERENCES chat_output_revisions(output_id, revision) "
                    "ON DELETE CASCADE)"
                )
                self._conn.execute("INSERT INTO chat_output_files SELECT * FROM chat_output_files_legacy")
                self._conn.execute("DROP TABLE chat_output_files_legacy")
                self._conn.execute(
                    "CREATE INDEX chat_output_files_revision ON chat_output_files(output_id, revision)"
                )
            self._conn.executescript(
                "CREATE TRIGGER IF NOT EXISTS output_file_deleted AFTER DELETE ON chat_output_files BEGIN "
                "UPDATE output_storage_objects SET state = 'delete', delete_after = 0 "
                "WHERE key IN (OLD.object_key, OLD.preview_key); END;"
            )
            remove_miniapps(self._conn)
            remove_dashboards(self._conn)
            remove_internet_approval(self._conn)
            add_agent_grouping(
                self._conn, settings.agent_model or "openai/gpt-4o-mini", settings.default_agent_set
            )
            add_delegated_chat_tree(self._conn)
            repair_legacy_titles(self._conn)
            # Backfill only legacy rows, never overwrite live message timestamps on restart.
            self._conn.execute(
                "UPDATE chats SET last_message_at = COALESCE("
                "(SELECT MAX(created_at) FROM messages WHERE chat_id = chats.id), created_at) "
                "WHERE last_message_at IS NULL"
            )
            self._conn.execute(
                "UPDATE chats SET last_user_message_at = COALESCE("
                "(SELECT MAX(created_at) FROM messages WHERE chat_id = chats.id AND role = 'user'), "
                "created_at) WHERE last_user_message_at IS NULL"
            )
            # Saved messages are the best available activity boundaries for legacy chats.
            # Never seed from updated_at/last_message_at, which include live progress.
            self._conn.execute(
                "UPDATE chats SET last_activity_at = COALESCE("
                "(SELECT MAX(created_at) FROM messages WHERE chat_id = chats.id "
                "AND role IN ('user', 'assistant')), created_at) WHERE last_activity_at IS NULL"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS chats_activity ON chats(last_activity_at DESC, id)"
            )
            lease_columns = self._conn.execute("PRAGMA table_info(project_leases)").fetchall()
            if [column["name"] for column in lease_columns if column["pk"]] == ["project_id"]:
                self._conn.execute("ALTER TABLE project_leases RENAME TO project_leases_legacy")
                self._conn.execute(
                    "CREATE TABLE project_leases (project_id TEXT NOT NULL REFERENCES projects(id), "
                    "turn_id TEXT NOT NULL REFERENCES chat_turns(id) ON DELETE CASCADE, "
                    "PRIMARY KEY (project_id, turn_id))"
                )
                self._conn.execute("INSERT INTO project_leases SELECT * FROM project_leases_legacy")
                self._conn.execute("DROP TABLE project_leases_legacy")
            # Preserve the former singleton installation and its project bindings.
            legacy = self._conn.execute(
                "SELECT value FROM settings WHERE key = 'github_projects_app'"
            ).fetchone()
            if legacy:
                config = json.loads(legacy["value"])
                if config.get("app_id") and config.get("installation_id"):
                    connection_id = f"{config['app_id']}-{config['installation_id']}"
                    webhook = self._conn.execute(
                        "SELECT value FROM settings WHERE key = 'github_projects_webhook'"
                    ).fetchone()
                    if webhook:
                        config["webhook"] = json.loads(webhook["value"])
                    self._conn.execute(
                        "INSERT OR IGNORE INTO github_project_connections (id, config) VALUES (?,?)",
                        (connection_id, json.dumps(config)),
                    )
                    self._conn.execute(
                        "UPDATE projects SET connection_id = ? WHERE connection_id = ''", (connection_id,)
                    )
                    self._conn.execute(
                        "DELETE FROM settings WHERE key IN ('github_projects_app', 'github_projects_webhook')"
                    )
            install_search_index(self._conn)
            install_auth_schema(self._conn)
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS cli_pairings ("
                "device_hash TEXT PRIMARY KEY, code_hash TEXT NOT NULL UNIQUE, name TEXT NOT NULL, "
                "expires_at REAL NOT NULL, poll_after REAL NOT NULL DEFAULT 0, "
                "state TEXT NOT NULL DEFAULT 'pending', session_id TEXT, user_id TEXT, "
                "role TEXT, grants TEXT)"
            )
            self._conn.execute("CREATE INDEX IF NOT EXISTS cli_pairings_expiry ON cli_pairings(expires_at)")
            from .access import install_access_schema

            install_access_schema(self._conn)
            from .local_apps import install_schema as install_apps_schema

            install_apps_schema(self._conn)
            from .mcp_app_results import install_schema as install_mcp_app_schema

            install_mcp_app_schema(self._conn)
            dream_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(agent_dreams)")}
            for col in ("last_error", "last_run_id"):
                if col not in dream_columns:
                    self._conn.execute(f"ALTER TABLE agent_dreams ADD COLUMN {col} TEXT")  # noqa: S608
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS chat_turns_dream_window "
                "ON chat_turns(json_extract(job,'$.agent_id'), coalesce(finished_at, 1e99)) "
                "WHERE started_at IS NOT NULL AND steered_into IS NULL"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS chat_turns_steered ON chat_turns(steered_into, started_at) "
                "WHERE steered_into IS NOT NULL"
            )
            # Ownership is migrated above; recent diagnostic pages should seek
            # directly into this account's ordering, not sort every owned chat.
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS chats_owner_updated ON chats(owner_user_id, updated_at DESC, id)"
            )
            self._conn.commit()

    # ------------------------------------------------------------------ basics

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with observed_lock(self._lock, "execute"):
            cur = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return cur

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with observed_lock(self._lock, "query"):
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        """Serialize a complete operation and commit or roll it back atomically."""
        with observed_lock(self._lock, "transaction"), self._conn:
            # Acquire the SQLite write reservation BEFORE reading invariants.
            # A Python lock alone cannot serialize multiple backend processes;
            # bootstrap, one-time redemption and last-admin checks must do so.
            self._conn.execute("BEGIN IMMEDIATE")
            yield self._conn

    @contextmanager
    def read_snapshot(self) -> Generator[sqlite3.Connection]:
        """A consistent read across related projections without a write reservation."""
        with observed_lock(self._lock, "read_snapshot"):
            self._conn.execute("BEGIN")
            try:
                yield self._conn
            finally:
                self._conn.rollback()

    def compact(self) -> None:
        """Explicitly reclaim pages freed by legacy output migration/cleanup."""
        with observed_lock(self._lock, "compact"):
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._conn.execute("VACUUM")
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def list_chat_outputs(self, chat_id: str) -> list[dict[str, Any]]:
        return [
            json.loads(row["manifest"])
            for row in self.query(
                "SELECT r.manifest FROM chat_outputs o JOIN chat_output_revisions r "
                "ON r.output_id = o.id AND r.revision = o.current_revision "
                "WHERE o.chat_id = ? ORDER BY o.updated_at DESC, o.id",
                (chat_id,),
            )
        ]

    # ------------------------------------------------------------------- chats

    def create_chat(
        self,
        title: str,
        agent_set: str,
        model: str | None = None,
        tools: list[str] | None = None,
        reasoning_effort: str | None = None,
        project_ids: list[str] | None = None,
        agent_id: str | None = None,
        agent_name: str | None = None,
        packages: list[str] | None = None,
        timeout_exempt: bool = False,
        chat_id: str | None = None,
        system_prompt: str = "",
        agent_customized: bool = False,
        owner_user_id: str | None = None,
        tool_exposure: Mapping[str, object] | None = None,
        cli: tuple[str, str, str, float, bool] | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        chat_id = chat_id or new_id("ch")
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO chats (id, title, agent_set, model, tools, reasoning_effort,"
                " created_at, updated_at, title_state, project_ids, agent_id, agent_name, packages,"
                " last_message_at, last_user_message_at, last_activity_at, timeout_exempt,"
                " system_prompt, agent_customized, owner_user_id, tool_exposure)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    chat_id,
                    title,
                    agent_set,
                    model,
                    _dump_tools(tools),
                    reasoning_effort,
                    now,
                    now,
                    "provisional" if title in {"New chat", ""} else "manual",
                    json.dumps(project_ids or []),
                    agent_id,
                    agent_name,
                    json.dumps(packages or []),
                    now,
                    now,
                    now,
                    timeout_exempt,
                    system_prompt,
                    agent_customized,
                    owner_user_id,
                    json.dumps(tool_exposure) if tool_exposure is not None else None,
                ),
            )
            if cli is not None:
                conn.execute(
                    "INSERT INTO cli_chats (chat_id,device_id,session_id,runner_id,"
                    "connected_until,browser_enabled) VALUES (?,?,?,?,?,?)",
                    (chat_id, *cli),
                )
        chat = self.get_chat(chat_id)
        if chat is None:
            raise RuntimeError(f"Inserted chat {chat_id} could not be loaded")
        return chat

    def update_chat(self, chat_id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {k: v for k, v in fields.items() if k in _EDITABLE_CHAT_COLUMNS}
        if "tools" in allowed:
            allowed["tools"] = _dump_tools(allowed["tools"])
        if "tool_exposure" in allowed and allowed["tool_exposure"] is not None:
            allowed["tool_exposure"] = json.dumps(allowed["tool_exposure"])
        for key in ("project_ids", "packages"):
            if key in allowed:
                allowed[key] = json.dumps(allowed[key])
        if allowed:
            # Column names come from the tuple above, never from the caller.
            assignments = ", ".join(f"{key} = ?" for key in allowed)
            if "packages" in allowed or "agent_set" in allowed:
                assignments += ", package_commands = '[]'"
            if "title" in allowed:
                # Even renaming to the same text invalidates an in-flight title request.
                assignments += ", title_state = 'manual', title_revision = title_revision + 1"
            self.execute(
                f"UPDATE chats SET {assignments} WHERE id = ?",  # noqa: S608
                (*allowed.values(), chat_id),
            )
        return self.get_chat(chat_id)

    def get_chat(self, chat_id: str) -> dict[str, Any] | None:
        row = self.one(
            f"SELECT *, {_CHAT_UNREAD} FROM chats WHERE id = ?",  # noqa: S608
            (chat_id,),
        )
        if row:
            row["agent_customized"] = bool(row["agent_customized"])
            row["timeout_exempt"] = bool(row["timeout_exempt"])
            row["unread"] = bool(row["unread"])
            row["tools"] = json.loads(row["tools"]) if row.get("tools") else None
            row["tool_exposure"] = json.loads(row["tool_exposure"]) if row.get("tool_exposure") else None
            row["project_ids"] = json.loads(row["project_ids"])
            row["packages"] = json.loads(row["packages"])
            row["package_commands"] = json.loads(row["package_commands"])
            now = time.time()
            if runner := self.one(
                "SELECT r.browser_enabled, r.connected_until, k.revoked_at, k.expires_at, k.id "
                "FROM cli_chats r LEFT JOIN api_keys k ON k.id=r.device_id WHERE r.chat_id=?",
                (chat_id,),
            ):
                row["cli"] = {
                    "connected": bool(runner["id"])
                    and runner["connected_until"] > now
                    and runner["revoked_at"] is None
                    and (runner["expires_at"] is None or runner["expires_at"] > now),
                    "browser_enabled": bool(runner["browser_enabled"]),
                }
            workflow = self.workflow_chat_state(chat_id)
            if workflow:
                row["workflow_run"] = workflow
        return row

    def workflow_chat_state(self, chat_id: str) -> dict[str, Any] | None:
        return self.one(
            "SELECT workflow,workflow_id,attempt,status FROM ("
            "SELECT r.workflow,r.workflow_id,w.attempt,r.created_at,r.rowid AS position, CASE "
            "WHEN EXISTS (SELECT 1 FROM workflow_self_heal_attempts h "
            "WHERE h.failed_workflow_id=r.workflow_id "
            "AND h.status IN ('pending','healing')) THEN 'healing' "
            "WHEN d.state='pending' THEN 'finishing' ELSE r.status END AS status "
            "FROM workflow_run_chats w JOIN runs r ON r.id=w.run_id JOIN chats c ON c.id=w.chat_id "
            "AND c.owner_user_id IS r.owner_user_id LEFT JOIN run_deliveries d ON d.run_id=r.id "
            "WHERE w.chat_id=?) ORDER BY (status IN ('running','healing','finishing')) DESC, "
            "created_at DESC,position DESC LIMIT 1",
            (chat_id,),
        )

    _ARCHIVED_CHAT = (
        "EXISTS (SELECT 1 FROM hidden_agents h "
        "WHERE h.user_id=chats.owner_user_id AND h.agent_id=chats.agent_id)"
    )

    def archived_chat_count(self, owner_user_id: str) -> int:
        row = self.one(
            f"SELECT COUNT(*) AS total FROM chats WHERE owner_user_id=? AND {self._ARCHIVED_CHAT}",  # noqa: S608
            (owner_user_id,),
        )
        return int(row["total"]) if row else 0

    def list_chats(
        self,
        limit: int = 200,
        *,
        owner_user_id: str | None = None,
        archived: bool | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        # Background reconciliation and non-session API callers still see the
        # unfiltered chat list. Archive pages are a separate personal projection.
        if archived is not None and owner_user_id is None:
            raise ValueError("An archive view requires a chat owner")
        if archived:
            rows = self.query(
                f"SELECT *, {_CHAT_UNREAD} FROM chats WHERE owner_user_id=? AND {self._ARCHIVED_CHAT} "  # noqa: S608
                "ORDER BY last_activity_at DESC, id LIMIT ? OFFSET ?",
                (owner_user_id, limit, offset),
            )
        else:
            owner_clause = " WHERE owner_user_id = ?" if owner_user_id is not None else ""
            visible_clause = f" AND NOT {self._ARCHIVED_CHAT}" if archived is False else ""
            rows = self.query(
                # Keep older members of the selected families, but never add an
                # archived conversation back to the main list as family context.
                f"WITH RECURSIVE recent AS ("  # noqa: S608
                f"SELECT id FROM chats{owner_clause}{visible_clause} "
                "ORDER BY last_activity_at DESC, id LIMIT ?), "
                "ancestors(id) AS (SELECT id FROM recent UNION "
                "SELECT c.delegated_parent_chat_id FROM chats c JOIN ancestors a ON c.id = a.id "
                "WHERE c.delegated_parent_chat_id IS NOT NULL), "
                "family(id) AS (SELECT id FROM ancestors UNION "
                "SELECT c.id FROM chats c JOIN family f ON c.delegated_parent_chat_id = f.id) "
                f"SELECT *, {_CHAT_UNREAD} FROM chats WHERE id IN (SELECT id FROM family) "
                + ("AND owner_user_id = ? " if owner_user_id is not None else "")
                + visible_clause
                + " ORDER BY last_activity_at DESC, id",
                (owner_user_id, limit, owner_user_id) if owner_user_id is not None else (limit,),
            )
        if not rows:
            return rows
        placeholders = ", ".join("?" for _ in rows)
        # SQLite takes the bare columns from the row max() matched, so one pass
        # gives both the count and the newest message for every chat.
        summary_sql = (
            "SELECT chat_id, COUNT(*) AS n, MAX(created_at), role, content"  # noqa: S608
            f" FROM messages WHERE chat_id IN ({placeholders}) GROUP BY chat_id"
        )
        summaries = {
            summary["chat_id"]: summary for summary in self.query(summary_sql, [row["id"] for row in rows])
        }
        answering = {
            turn["chat_id"] for turn in self.query("SELECT chat_id FROM chat_turns WHERE state = 'running'")
        }
        answering.update(row["chat_id"] for row in self.active_workflow_chats())
        queued = {
            turn["chat_id"]: turn["n"]
            for turn in self.query(
                "SELECT chat_id, COUNT(*) AS n FROM chat_turns WHERE state = 'queued' GROUP BY chat_id"
            )
        }
        for row in rows:
            summary = summaries.get(row["id"])
            row["agent_customized"] = bool(row["agent_customized"])
            row["timeout_exempt"] = bool(row["timeout_exempt"])
            row["unread"] = bool(row["unread"])
            row["answering"] = row["id"] in answering
            row["queued_count"] = queued.get(row["id"], 0)
            row["tools"] = json.loads(row["tools"]) if row.get("tools") else None
            row["tool_exposure"] = json.loads(row["tool_exposure"]) if row.get("tool_exposure") else None
            row["project_ids"] = (
                json.loads(row["project_ids"])
                if isinstance(row.get("project_ids"), str)
                else (row.get("project_ids") or [])
            )
            row["packages"] = json.loads(row["packages"])
            row["package_commands"] = json.loads(row["package_commands"])
            row["message_count"] = summary["n"] if summary else 0
            row["last_message"] = (
                {"role": summary["role"], "preview": " ".join(summary["content"].split())[:120]}
                if summary
                else None
            )
        return rows

    def recent_agent_usage(self, owner_user_id: str) -> dict[str, int]:
        """Count user messages sent to each saved agent in the past seven days."""
        cutoff = time.time() - 7 * 24 * 60 * 60
        # Only accepted prompts have a turn; copied messages in a chat branch don't.
        # Prefer the recorded agent so changing a chat's agent doesn't reassign its history.
        return {
            row["agent_id"]: row["n"]
            for row in self.query(
                "SELECT agent_id, COUNT(*) AS n FROM ("
                "SELECT CASE WHEN json_type(t.job, '$.agent_id') IS NULL THEN c.agent_id "
                "ELSE json_extract(t.job, '$.agent_id') END AS agent_id "
                "FROM messages m JOIN chat_turns t ON t.user_id = m.id AND t.chat_id = m.chat_id "
                "JOIN chats c ON c.id = m.chat_id "
                "WHERE m.created_at >= ? AND m.role = 'user' AND c.owner_user_id = ? "
                "AND c.delegated_parent_chat_id IS NULL) "
                "WHERE agent_id IS NOT NULL GROUP BY agent_id",
                (cutoff, owner_user_id),
            )
        }

    def active_workflow_chats(self) -> list[dict[str, Any]]:
        return self.query(
            "SELECT DISTINCT w.chat_id,c.agent_id,c.owner_user_id FROM workflow_run_chats w "
            "JOIN runs r ON r.id=w.run_id "
            "JOIN chats c ON c.id=w.chat_id AND c.owner_user_id IS r.owner_user_id "
            "LEFT JOIN run_deliveries d ON d.run_id=r.id WHERE r.status='running' OR d.state='pending' OR "
            "EXISTS (SELECT 1 FROM workflow_self_heal_attempts h "
            "WHERE h.failed_workflow_id=r.workflow_id "
            "AND h.status IN ('pending','healing'))"
        )

    def chat_activity(self, *, owner_user_id: str | None = None) -> ChatActivity:
        """Count live turns across all chats, not just the recent sidebar page.

        Agent membership follows the saved selection, including customized chats.
        Unassigned chats belong to All only. Each running turn is one active agent; each queued turn is one
        waiting message, including paused queues. Steered/completed turns are not
        waiting, even when their user messages remain in history.
        """
        activity: ChatActivity = {"running": 0, "queued": 0, "agents": {}}
        for row in self.query(
            "SELECT c.agent_id, t.state, COUNT(*) AS n "
            "FROM chat_turns t JOIN chats c ON c.id = t.chat_id "
            "WHERE t.state IN ('running', 'queued') "
            + ("AND c.owner_user_id = ? " if owner_user_id is not None else "")
            + "GROUP BY c.agent_id, t.state",
            (owner_user_id,) if owner_user_id is not None else (),
        ):
            state = row["state"]
            if state == "running":
                activity["running"] += row["n"]
            elif state == "queued":
                activity["queued"] += row["n"]
            if row["agent_id"]:
                counts = activity["agents"].setdefault(row["agent_id"], {"running": 0, "queued": 0})
                if state == "running":
                    counts["running"] += row["n"]
                elif state == "queued":
                    counts["queued"] += row["n"]
        for row in self.active_workflow_chats():
            if owner_user_id is not None and row["owner_user_id"] != owner_user_id:
                continue
            activity["running"] += 1
            if row["agent_id"]:
                activity["agents"].setdefault(row["agent_id"], {"running": 0, "queued": 0})["running"] += 1
        return activity

    def set_chat_read_state(
        self,
        chat_id: str,
        *,
        unread: bool | None = None,
        message_id: str | None = None,
        revision: int | None = None,
        clear_manual: bool = False,
    ) -> bool:
        """Acknowledge only the reply actually displayed, never a concurrently arriving one.

        Manual changes advance a revision so in-flight acknowledgements cannot undo them.
        Read state never changes the chat's ordering timestamp.
        """
        with observed_lock(self._lock, "chat_read_state"), self._conn:
            if unread is not None:
                return bool(
                    self._conn.execute(
                        "UPDATE chats SET marked_unread = ?, read_revision = read_revision + 1, "
                        "last_read_message_id = CASE WHEN ? THEN last_read_message_id ELSE "
                        "(SELECT id FROM messages WHERE chat_id = ? AND role = 'assistant' "
                        "ORDER BY rowid DESC LIMIT 1) END WHERE id = ?",
                        (int(unread), int(unread), chat_id, chat_id),
                    ).rowcount
                )
            message = None
            if message_id is not None:
                message = self._conn.execute(
                    "SELECT rowid FROM messages WHERE id = ? AND chat_id = ? AND role = 'assistant'",
                    (message_id, chat_id),
                ).fetchone()
                if not message:
                    raise ValueError("message_id must identify an assistant reply in this chat")
            position = message["rowid"] if message else 0
            return bool(
                self._conn.execute(
                    "UPDATE chats SET last_read_message_id = CASE WHEN ? > "
                    "COALESCE((SELECT rowid FROM messages WHERE id = chats.last_read_message_id), 0) "
                    "THEN ? ELSE last_read_message_id END, "
                    "marked_unread = CASE WHEN ? THEN 0 ELSE marked_unread END "
                    "WHERE id = ? AND read_revision = ? AND ("
                    "? > COALESCE((SELECT rowid FROM messages WHERE id = chats.last_read_message_id), 0) "
                    "OR (? AND marked_unread = 1))",
                    (position, message_id, clear_manual, chat_id, revision, position, clear_manual),
                ).rowcount
            )

    def touch_chat(self, chat_id: str) -> None:
        self.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (time.time(), chat_id))

    def delete_chat(self, chat_id: str) -> None:
        self.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
        self.execute("DELETE FROM chats WHERE id = ?", (chat_id,))

    def add_message(
        self, chat_id: str, role: str, content: str, meta: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        now = time.time()
        message_id = new_id("msg")
        self.execute(
            "INSERT INTO messages (id, chat_id, role, content, meta, created_at) VALUES (?,?,?,?,?,?)",
            (message_id, chat_id, role, content, json.dumps(meta or {}), now),
        )
        self.execute(
            "UPDATE chats SET updated_at = ?, last_message_at = ?, "
            "last_user_message_at = CASE WHEN ? = 'user' THEN ? ELSE last_user_message_at END, "
            "last_activity_at = CASE WHEN ? IN ('user', 'assistant') THEN ? ELSE last_activity_at END "
            "WHERE id = ?",
            (now, now, role, now, role, now, chat_id),
        )
        return {
            "id": message_id,
            "chat_id": chat_id,
            "role": role,
            "content": content,
            "meta": meta or {},
            "created_at": now,
        }

    def list_messages(self, chat_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        rows = self.query(
            "SELECT * FROM messages WHERE chat_id = ? ORDER BY rowid ASC LIMIT ?",
            (chat_id, limit if limit is not None else -1),
        )
        cards = None
        attempts: dict[str, ChatWorkflowAttempt] | None = None
        for row in rows:
            row["meta"] = json.loads(row["meta"] or "{}")
            origin = row["meta"].get("origin")
            if (
                isinstance(origin, dict)
                and origin.get("kind") == "workflow"
                and origin.get("relation") in {"start", "activity", "progress", "result"}
                and isinstance(workflow_id := origin.get("workflow_id"), str)
            ):
                if attempts is None:
                    attempts = self.workflow_chat_attempts(chat_id)
                if attempt := attempts.get(workflow_id):
                    row["meta"]["workflow_attempt"] = attempt
            call = row["meta"].get("workflow_call")
            if not isinstance(call, dict):
                continue
            if cards is None:
                cards = self.workflow_call_states(chat_id)
            child, turn, repair = (call.pop(key, None) for key in ("chat_id", "turn_id", "repair_id"))
            child_state = cards[0].get(child)
            turn_state = cards[1].get((child, turn))
            repair_state = cards[2].get(repair)
            if child_state:
                call["chat_id"] = child
                if turn_state:
                    call["turn_id"] = turn
            if repair_state:
                call["state"] = {
                    "pending": "Queued",
                    "healing": "Running",
                    "completed": "Completed",
                    "skipped": "Skipped",
                }.get(repair_state, "Failed")
            elif turn_state:
                call["state"] = turn_state
            elif child and not child_state:
                call["state"] = "Unavailable"
        return rows

    def workflow_chat_attempts(self, chat_id: str) -> dict[str, ChatWorkflowAttempt]:
        # Fast or recovered runs may have a delivered result but no live chat
        # linkage. The delivery receipt is enough to group the existing result
        # under a run card, without inserting a retroactive start message.
        rows = self.query(
            "WITH links AS ("
            "SELECT run_id,chat_id,attempt,root_workflow_id FROM workflow_run_chats WHERE chat_id=? "
            "UNION ALL "
            "SELECT d.run_id,d.chat_id,1,NULL FROM run_deliveries d "
            "WHERE d.chat_id=? AND d.state='delivered' "
            "AND NOT EXISTS (SELECT 1 FROM workflow_run_chats w WHERE w.run_id=d.run_id)) "
            "SELECT r.workflow_id, COALESCE(w.root_workflow_id,h.root_workflow_id,r.workflow_id) AS root_id, "
            "w.attempt,r.status,r.created_at,r.updated_at,d.state='pending' AS finishing, "
            "EXISTS (SELECT 1 FROM workflow_self_heal_attempts repair "
            "WHERE repair.failed_workflow_id=r.workflow_id "
            "AND repair.status IN ('pending','healing')) AS healing "
            "FROM links w JOIN runs r ON r.id=w.run_id JOIN chats c ON c.id=w.chat_id "
            "AND c.owner_user_id IS r.owner_user_id LEFT JOIN run_deliveries d ON d.run_id=r.id "
            "LEFT JOIN workflow_self_heal_attempts h ON h.retry_workflow_id=r.workflow_id",
            (chat_id, chat_id),
        )
        return {
            row["workflow_id"]: {
                "root_id": row["root_id"],
                "attempt": row["attempt"],
                "status": row["status"],
                "healing": bool(row["healing"]),
                "finishing": bool(row["finishing"]),
                "started_at": row["created_at"],
                "ended_at": row["updated_at"] if row["status"] not in {"started", "running"} else None,
            }
            for row in rows
        }

    def workflow_call_states(
        self, chat_id: str
    ) -> tuple[dict[str, bool], dict[tuple[str, str], str], dict[str, str]]:
        children = self.query(
            "SELECT c.id,t.id AS turn_id,t.state, "
            "EXISTS (SELECT 1 FROM chat_turn_events e WHERE e.turn_id=t.id "
            "AND json_extract(e.payload,'$.type')='done' AND "
            "(COALESCE(json_extract(e.payload,'$.message.meta.error'),'')!='' OR "
            "json_extract(e.payload,'$.message.meta.interrupted') OR "
            "json_extract(e.payload,'$.message.meta.stopped'))) AS failed "
            "FROM chats p JOIN chats c ON c.delegated_parent_chat_id=p.id "
            "AND c.owner_user_id IS p.owner_user_id "
            "LEFT JOIN chat_turns t ON t.chat_id=c.id WHERE p.id=?",
            (chat_id,),
        )
        repairs = self.query(
            "SELECT h.id,h.status FROM workflow_self_heal_attempts h "
            "JOIN runs r ON r.workflow_id=h.failed_workflow_id "
            "JOIN workflow_run_chats w ON w.run_id=r.id WHERE w.chat_id=?",
            (chat_id,),
        )
        return (
            {row["id"]: True for row in children},
            {
                (row["id"], row["turn_id"]): "Failed"
                if row["failed"]
                else {
                    "running": "Running",
                    "queued": "Queued",
                    "steered": "Completed",
                    "completed": "Completed",
                }.get(row["state"], "Interrupted")
                for row in children
                if row["turn_id"]
            },
            {row["id"]: row["status"] for row in repairs},
        )

    # -------------------------------------------------------------------- runs

    def accept_chat_message(
        self,
        chat_id: str,
        text: str,
        message_id: str,
        project_ids: list[str] | None = None,
        *,
        queue: bool = False,
        attachment_ids: list[str] | None = None,
        sender: dict[str, Any] | None = None,
        origin: dict[str, Any] | None = None,
        cli_job: dict[str, Any] | None = None,
        cli_runner: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        with observed_lock(self._lock, "chat_accept"), self._conn:
            existing = self._conn.execute(
                "SELECT m.* FROM chat_turns t JOIN messages m ON m.id = t.user_id WHERE t.id = ?",
                (message_id,),
            ).fetchone()
            if existing:
                if existing["chat_id"] != chat_id or existing["content"] != text:
                    raise ValueError("message_id was already used for a different message")
                if (
                    project_ids is not None
                    and json.loads(existing["meta"]).get("project_ids", []) != project_ids
                ):
                    raise ValueError("message_id was already used with a different project selection")
                if [a["id"] for a in json.loads(existing["meta"]).get("attachments", [])] != (
                    attachment_ids or []
                ):
                    raise ValueError("message_id was already used with different attachments")
                return {**dict(existing), "meta": json.loads(existing["meta"])}, False
            attachments = []
            for image_id in attachment_ids or []:
                image = self._conn.execute(
                    "SELECT id, name, mime_type, size FROM chat_images "
                    "WHERE id = ? AND chat_id = ? AND message_id IS NULL",
                    (image_id, chat_id),
                ).fetchone()
                if not image:
                    raise ValueError("An attachment is missing or already attached to another message")
                attachments.append(dict(image))
            waiting = (
                queue
                and self._conn.execute(
                    "SELECT 1 FROM chat_turns WHERE chat_id = ? AND state IN ('running', 'queued') "
                    "UNION ALL SELECT 1 FROM chats WHERE id = ? AND queue_paused = 1",
                    (chat_id, chat_id),
                ).fetchone()
            )
            state = "queued" if waiting else "running"
            now = time.time()
            meta: dict[str, Any] = {"project_ids": project_ids} if project_ids else {}
            if sender:
                meta["sender_agent"] = sender
            if origin:
                meta["origin"] = origin
            if attachments:
                meta["attachments"] = attachments
            if waiting:
                meta["queued"] = True
            self._conn.execute(
                "INSERT INTO messages (id, chat_id, role, content, meta, created_at) VALUES (?,?,?,?,?,?)",
                (message_id, chat_id, "user", text, json.dumps(meta), now),
            )
            for image in attachments:
                self._conn.execute(
                    "UPDATE chat_images SET message_id = ? WHERE id = ?", (message_id, image["id"])
                )
            self._conn.execute(
                "INSERT INTO chat_turns (id, chat_id, user_id, state) VALUES (?,?,?,?)",
                (message_id, chat_id, message_id, state),
            )
            if cli_job is not None:
                self._conn.execute(
                    "UPDATE chat_turns SET job=? WHERE id=?", (json.dumps(cli_job), message_id)
                )
                self._conn.execute(
                    "INSERT INTO cli_turns (turn_id,runner_id,browser_prompt) VALUES (?,?,?)",
                    (message_id, cli_runner, cli_runner is None),
                )
            for project_id in project_ids or []:
                ready = self._conn.execute(
                    "SELECT id FROM projects WHERE id = ? AND status = 'ready'",
                    (project_id,),
                ).fetchone()
                if not ready:
                    raise ValueError("Selected project is not ready")
                self._conn.execute("INSERT INTO project_leases VALUES (?,?)", (project_id, message_id))
            if project_ids is not None:
                self._conn.execute(
                    "UPDATE chats SET project_ids = ? WHERE id = ?", (json.dumps(project_ids), chat_id)
                )
            self._conn.execute(
                "UPDATE chats SET updated_at = ?, last_message_at = ?, last_user_message_at = ?, "
                "last_activity_at = ? WHERE id = ?",
                (now, now, now, now, chat_id),
            )
            message = {
                "id": message_id,
                "chat_id": chat_id,
                "role": "user",
                "content": text,
                "meta": meta,
                "created_at": now,
            }
            self._conn.execute(
                "INSERT INTO chat_turn_events (turn_id, payload) VALUES (?,?)",
                (message_id, json.dumps({"type": "user_message", "message": message})),
            )
        return message, True

    def chat_snapshot(self, chat_id: str) -> ChatSnapshot:
        turn = self.one("SELECT * FROM chat_turns WHERE chat_id = ? AND state = 'running'", (chat_id,))
        if turn:
            job = json.loads(turn.pop("job") or "{}")
            turn["sender_agent"] = (
                {"id": job["agent_id"], "name": job.get("agent_name") or "Agent"}
                if job.get("agent_id")
                else None
            )
            request = self.one("SELECT meta FROM messages WHERE id = ?", (turn["user_id"],))
            turn["origin"] = job.get("origin") or json.loads((request or {}).get("meta") or "{}").get(
                "origin"
            )
            turn["steps"] = json.loads(turn["steps"])
            turn["chat_activity"] = True
            turn["context"] = json.loads(turn["context"]) if turn["context"] else None
            turn["timing"] = json.loads(turn["timing"]) if turn["timing"] else None
            tier = job.get("model_tier")
            turn["model_tier"] = (
                {"selection": tier["selection"]} if isinstance(tier, dict) and tier.get("selection") else None
            )
        return {
            "chat": self.get_chat(chat_id),
            "messages": self.list_messages(chat_id),
            "active_turn": turn,
            "outputs": self.list_chat_outputs(chat_id),
        }

    def next_chat_turn(self, chat_id: str) -> dict[str, Any] | None:
        with observed_lock(self._lock, "chat_dequeue"), self._conn:
            if self._conn.execute(
                "SELECT 1 FROM chats WHERE id = ? AND queue_paused = 1 "
                "UNION ALL SELECT 1 FROM chat_turns WHERE chat_id = ? AND state = 'running' "
                "UNION ALL SELECT 1 FROM cli_chats WHERE chat_id = ?",
                (chat_id, chat_id, chat_id),
            ).fetchone():
                return None
            turn = self._conn.execute(
                "SELECT * FROM chat_turns WHERE chat_id = ? AND state = 'queued' ORDER BY rowid LIMIT 1",
                (chat_id,),
            ).fetchone()
            if not turn or not turn["job"]:
                return None
            self._conn.execute("UPDATE chat_turns SET state = 'running' WHERE id = ?", (turn["id"],))
            self._conn.execute(
                "UPDATE messages SET meta = json_remove(meta, '$.queued'), "
                "rowid = (SELECT COALESCE(MAX(rowid), 0) + 1 FROM messages) WHERE id = ?",
                (turn["id"],),
            )
            return dict(turn)

    def consume_chat_input(
        self, turn_id: str, message_id: str, content: str = "", meta: dict[str, Any] | None = None
    ) -> bool:
        """Commit the preceding answer and its consumed input as one transcript boundary."""
        with observed_lock(self._lock, "chat_consume"), self._conn:
            changed = self._conn.execute(
                "UPDATE chat_turns SET state = 'steered', steered_into = ?, started_at = ? "
                "WHERE id = ? AND state = 'queued' "
                "AND chat_id = (SELECT chat_id FROM chat_turns WHERE id = ? AND state = 'running')",
                (turn_id, time.time(), message_id, turn_id),
            ).rowcount
            if changed:
                turn = self._conn.execute("SELECT * FROM chat_turns WHERE id = ?", (turn_id,)).fetchone()
                if content or (meta or {}).get("steps"):
                    self._append_chat_answer(turn, content, meta or {})
                # Inputs are inserted when queued, not when consumed. Move this one
                # after the preceding answer, leaving unconsumed inputs in the queue.
                self._conn.execute(
                    "UPDATE messages SET meta = json_remove(meta, '$.queued'), "
                    "rowid = (SELECT COALESCE(MAX(rowid), 0) + 1 FROM messages) WHERE id = ?",
                    (message_id,),
                )
                self._conn.execute(
                    "UPDATE chat_turns SET steps = '[]', status = '', timing = NULL WHERE id = ?", (turn_id,)
                )
                self._conn.execute("DELETE FROM project_leases WHERE turn_id = ?", (message_id,))
            return bool(changed)

    def stop_chat_turn(self, chat_id: str, turn_id: str) -> bool:
        with observed_lock(self._lock, "chat_stop"), self._conn:
            changed = self._conn.execute(
                "UPDATE chat_turns SET stop_requested = 1 WHERE id = ? AND chat_id = ? AND state = 'running'",
                (turn_id, chat_id),
            ).rowcount
            if changed:
                self._conn.execute("UPDATE chats SET queue_paused = 1 WHERE id = ?", (chat_id,))
            return bool(changed)

    def record_chat_progress(
        self,
        turn_id: str,
        event: dict[str, Any],
        steps: Sequence[Mapping[str, Any]],
        status: str,
        timing: dict[str, Any] | None = None,
        *,
        cli_sequence: int | None = None,
    ) -> bool:
        """Persist live activity for snapshots/filtering without advancing list order."""
        with observed_lock(self._lock, "chat_progress"), self._conn:
            if (
                cli_sequence is not None
                and not self._conn.execute(
                    "UPDATE cli_turns SET last_seq=? WHERE turn_id=? AND last_seq=? "
                    "AND EXISTS (SELECT 1 FROM chat_turns WHERE id=? AND state='running')",
                    (cli_sequence, turn_id, cli_sequence - 1, turn_id),
                ).rowcount
            ):
                return False
            if event.get("type") in {"usage", "result"} and "context" in event:
                self._conn.execute(
                    "UPDATE chat_turns SET context = ? WHERE id = ?",
                    (json.dumps(event["context"]), turn_id),
                )
            now = time.time()
            # The broker's start event distinguishes running work from queued or
            # rejected requests. Keep the first timestamp across retries.
            self._conn.execute(
                "UPDATE chat_turns SET steps = ?, status = ?, timing = COALESCE(?, timing), "
                "started_at = COALESCE(started_at, ?) WHERE id = ?",
                (
                    json.dumps(steps),
                    status,
                    json.dumps(timing) if timing is not None else None,
                    now if event.get("type") == "started" else None,
                    turn_id,
                ),
            )
            self._conn.execute(
                "INSERT INTO chat_turn_events (turn_id, payload) VALUES (?,?)",
                (turn_id, json.dumps(event)),
            )
            is_message = event.get("type") == "delta" and bool(event.get("text"))
            return bool(
                self._conn.execute(
                    "UPDATE chats SET updated_at = ?, "
                    "last_message_at = CASE WHEN ? THEN ? ELSE last_message_at END "
                    "WHERE id = (SELECT chat_id FROM chat_turns WHERE id = ? AND state = 'running')",
                    (now, is_message, now, turn_id),
                ).rowcount
            )

    def finish_chat_turn(
        self, turn_id: str, content: str, meta: dict[str, Any], *, cli_sequence: int | None = None
    ) -> None:
        with observed_lock(self._lock, "chat_finish"), self._conn:
            turn = self._conn.execute(
                "SELECT * FROM chat_turns WHERE id = ? AND state = 'running'", (turn_id,)
            ).fetchone()
            if not turn:
                return
            if (
                cli_sequence is not None
                and not self._conn.execute(
                    "UPDATE cli_turns SET last_seq=? WHERE turn_id=? AND last_seq=?",
                    (cli_sequence, turn_id, cli_sequence - 1),
                ).rowcount
            ):
                return
            message = self._append_chat_answer(turn, content, meta)
            self._conn.execute(
                "UPDATE chat_turns SET state = 'completed', finished_at = ? WHERE id = ?",
                (message["created_at"], turn_id),
            )
            # Only the full turn ending advances recency, not intermediate answer
            # segments saved while consuming queued/steering input.
            self._conn.execute(
                "UPDATE chats SET last_activity_at = ? WHERE id = ?",
                (message["created_at"], turn["chat_id"]),
            )
            self._conn.execute("DELETE FROM project_leases WHERE turn_id = ?", (turn_id,))
            self._conn.execute(
                "INSERT INTO chat_turn_events (turn_id, payload) VALUES (?,?)",
                (turn_id, json.dumps({"type": "done", "message": message})),
            )

    def _append_chat_answer(self, turn: Any, content: str, meta: dict[str, Any]) -> dict[str, Any]:
        """Append an answer segment inside the caller's locked transaction."""
        now = time.time()
        # Accepted jobs retain identity even if the profile is renamed or deleted.
        job = json.loads(turn["job"]) if turn["job"] else {}
        if job.get("agent_id"):
            meta = {
                **meta,
                "turn_id": turn["id"],
                "sender_agent": {"id": job["agent_id"], "name": job.get("agent_name") or "Agent"},
            }
        # A crash can happen after message acceptance but before job persistence.
        # Recovery must retain the caller recorded on that accepted request too.
        request = self._conn.execute("SELECT meta FROM messages WHERE id = ?", (turn["user_id"],)).fetchone()
        origin = job.get("origin") or json.loads(request["meta"] if request else "{}").get("origin")
        if origin:
            meta = {**meta, "origin": origin}
        # Keep the latest provider measurement through reloads and interrupted-turn recovery.
        meta = {**meta, "context": json.loads(turn["context"]) if turn["context"] else None}
        # Bind immutable output revisions to the answer segment which published
        # them. A later revision must not change an older response's downloads.
        calls = {
            publication_request_id(step["id"])
            for step in meta.get("steps", [])
            if step.get("kind") == "tool" and isinstance(step.get("id"), str)
        }
        outputs = [
            json.loads(row["manifest"])
            for row in self._conn.execute(
                "SELECT manifest, request_id FROM chat_output_revisions "
                "WHERE turn_id = ? ORDER BY created_at",
                (turn["id"],),
            )
            if row["request_id"] in calls
        ]
        if outputs:
            meta["outputs"] = outputs
        if "timing" not in meta and turn["timing"]:
            # Recovery retains the last measured checkpoint, never backend downtime.
            meta["timing"] = {**json.loads(turn["timing"]), "active": None, "partial": True}
        message = {
            "id": new_id("msg"),
            "chat_id": turn["chat_id"],
            "role": "assistant",
            "content": content,
            "meta": meta,
            "created_at": now,
        }
        self._conn.execute(
            "INSERT INTO messages (id, chat_id, role, content, meta, created_at) VALUES (?,?,?,?,?,?)",
            (message["id"], turn["chat_id"], "assistant", content, json.dumps(meta), now),
        )
        self._conn.execute(
            "UPDATE chats SET updated_at = ?, last_message_at = ? WHERE id = ?",
            (now, now, turn["chat_id"]),
        )
        return message

    def record_run(
        self,
        workflow: str,
        workflow_id: str,
        run_id: str | None,
        trigger: str,
        payload: dict[str, Any],
        *,
        created_at: float | None = None,
        owner_user_id: str | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        row_id = new_id("wfr")
        self.execute(
            "INSERT INTO runs (id, workflow, workflow_id, run_id, trigger, input, status, created_at,"
            " updated_at, statistics_version, owner_user_id) SELECT ?,?,?,?,?,?,?,?,?,1,?"
            " WHERE NOT EXISTS (SELECT 1 FROM runs WHERE workflow_id = ?)",
            (
                row_id,
                workflow,
                workflow_id,
                run_id,
                trigger,
                json.dumps(payload),
                "running",
                created_at if created_at is not None else now,
                now,
                owner_user_id,
                workflow_id,
            ),
        )
        row = self.one("SELECT * FROM runs WHERE workflow_id = ?", (workflow_id,))
        if row is None:
            raise RuntimeError(f"Inserted run {workflow_id} could not be loaded")
        return row

    def update_run(self, workflow_id: str, status: str, result: Any = None) -> None:
        self.execute(
            "UPDATE runs SET status = ?, result = ?, updated_at = ? WHERE workflow_id = ?",
            (status, json.dumps(result) if result is not None else None, time.time(), workflow_id),
        )

    def unfinished_runs(self) -> list[dict[str, Any]]:
        """Runs this process was following when it stopped."""
        return self.query("SELECT workflow, workflow_id FROM runs WHERE status = 'running'")

    # ---------------------------------------------------------------- settings

    def workflow_settings(self, name: str) -> WorkflowSettingsRecord:
        row = self.one("SELECT * FROM workflow_settings WHERE name = ?", (name,))
        if not row:
            default_chat_id = WORKFLOW_DEFAULTS["chat_id"]
            return {
                "name": name,
                "disabled": bool(WORKFLOW_DEFAULTS["disabled"]),
                "chat_mode": str(WORKFLOW_DEFAULTS["chat_mode"]),
                "chat_id": default_chat_id if isinstance(default_chat_id, str) else None,
                "self_healing": {
                    "enabled": False,
                    "max_attempts": 1,
                    "model": None,
                    "reasoning_effort": None,
                },
            }
        raw_max = row.get("self_healing_max_attempts")
        max_attempts = int(raw_max) if isinstance(raw_max, int) and raw_max >= 1 else 1
        return {
            "name": row["name"],
            "disabled": bool(row["disabled"]),
            "chat_mode": row["chat_mode"],
            "chat_id": row["chat_id"],
            "self_healing": {
                "enabled": bool(row.get("self_healing_enabled", 0)),
                "max_attempts": max_attempts,
                "model": row.get("self_healing_model"),
                "reasoning_effort": row.get("self_healing_reasoning_effort"),
            },
        }

    def set_workflow_settings(self, name: str, fields: Mapping[str, Any]) -> WorkflowSettingsRecord:
        flat: dict[str, Any] = dict(fields)
        if isinstance(flat.get("self_healing"), Mapping):
            sh = flat.pop("self_healing")
            if "enabled" in sh:
                flat["self_healing_enabled"] = sh["enabled"]
            if "max_attempts" in sh:
                flat["self_healing_max_attempts"] = sh["max_attempts"]
            if "model" in sh:
                flat["self_healing_model"] = sh["model"]
            if "reasoning_effort" in sh:
                flat["self_healing_reasoning_effort"] = sh["reasoning_effort"]
        allowed = {k: v for k, v in flat.items() if k in _EDITABLE_WORKFLOW_COLUMNS}
        if "disabled" in allowed:
            allowed["disabled"] = int(bool(allowed["disabled"]))
        if "self_healing_enabled" in allowed:
            allowed["self_healing_enabled"] = int(bool(allowed["self_healing_enabled"]))
        if allowed:
            # Column names come from the tuple above, never from the caller.
            assignments = ", ".join(f"{key} = excluded.{key}" for key in allowed)
            columns = ", ".join(allowed)
            placeholders = ", ".join("?" for _ in allowed)
            self.execute(
                f"INSERT INTO workflow_settings (name, {columns}) VALUES (?, {placeholders})"  # noqa: S608
                f" ON CONFLICT(name) DO UPDATE SET {assignments}",
                (name, *allowed.values()),
            )
        return self.workflow_settings(name)

    def forget_workflow(self, name: str) -> None:
        # Delete/recreate never transfers webhook or restricted API-key authority.
        from .api_keys import invalidate_workflow

        invalidate_workflow(name)
        self.execute("DELETE FROM workflow_settings WHERE name = ?", (name,))

    def list_runs(
        self,
        workflow: str | None = None,
        limit: int = 100,
        *,
        owner_user_id: str | None = None,
        before: tuple[float, str] | None = None,
        status: str = "",
        trigger: str = "",
        search: str = "",
        exclude_workflows: Iterable[str] = (),
        include_payloads: bool = True,
    ) -> list[dict[str, Any]]:
        predicates, values = [], []
        if workflow:
            predicates.append("workflow = ?")
            values.append(workflow)
        elif excluded := tuple(exclude_workflows):
            placeholders = ",".join("?" for _ in excluded)
            predicates.append(f"workflow NOT IN ({placeholders})")
            values.extend(excluded)
        if owner_user_id is not None:
            predicates.append("owner_user_id = ?")
            values.append(owner_user_id)
        if before:
            predicates.append("(created_at < ? OR (created_at = ? AND id < ?))")
            values.extend((before[0], before[0], before[1]))
        if status:
            predicates.append("status = ?")
            values.append(status)
        if trigger:
            predicates.append("trigger = ?")
            values.append(trigger)
        if search:
            predicates.append("instr(lower(workflow || ' ' || workflow_id), ?) > 0")
            values.append(search.lower())
        where = " WHERE " + " AND ".join(predicates) if predicates else ""
        columns = (
            "*" if include_payloads else "id, workflow_id, workflow, trigger, status, created_at, updated_at"
        )
        rows = self.query(
            f"SELECT {columns} FROM runs" + where + " ORDER BY created_at DESC, id DESC LIMIT ?",  # noqa: S608
            (*values, limit),
        )
        if include_payloads:
            for row in rows:
                row["input"] = json.loads(row["input"] or "{}")
                row["result"] = json.loads(row["result"]) if row["result"] else None
        return rows

    # ------------------------------------------------------------------ events

    def add_event(self, scope: str, kind: str, payload: Mapping[str, Any]) -> None:
        self.execute(
            "INSERT INTO events (scope, kind, payload, created_at) VALUES (?,?,?,?)",
            (scope, kind, json.dumps(dict(payload)), time.time()),
        )
        self.execute("DELETE FROM events WHERE id < (SELECT MAX(id) - 5000 FROM events)")

    def recent_events(self, limit: int = 100) -> list[EventRecord]:
        rows = self.query("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
        events: list[EventRecord] = [
            {
                "id": row["id"],
                "scope": row["scope"],
                "kind": row["kind"],
                "payload": json.loads(row["payload"]),
                "created_at": row["created_at"],
            }
            for row in reversed(rows)
        ]
        return events

    # ---------------------------------------------------------------- settings

    def set_setting(self, key: str, value: Any) -> None:
        self.execute(
            "INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value = ?",
            (key, json.dumps(value), json.dumps(value)),
        )

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM settings WHERE key = ?", (key,))
        return json.loads(row["value"]) if row else default

    def save_settings(self, values: Mapping[str, Any]) -> None:
        """Publish settings atomically; null resets except for explicit all-tool access."""
        with observed_lock(self._lock, "settings_save"), self._conn:
            for key, value in values.items():
                if value is None and key != "default_tools":
                    self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))
                else:
                    self._conn.execute(
                        "INSERT INTO settings (key, value) VALUES (?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (key, json.dumps(value)),
                    )

    def delete_agent(self, agent_id: str) -> None:
        """Keep existing chat snapshots; fall back to global defaults for new chats."""
        with observed_lock(self._lock, "agent_delete"), self._conn:
            self._conn.execute("DELETE FROM agent_profiles WHERE id = ?", (agent_id,))
            for row in self._conn.execute("SELECT id, allowed_subagents FROM agent_profiles").fetchall():
                allowed = json.loads(row["allowed_subagents"])
                if agent_id in allowed:
                    self._conn.execute(
                        "UPDATE agent_profiles SET allowed_subagents=? WHERE id=?",
                        (json.dumps([item for item in allowed if item != agent_id]), row["id"]),
                    )
            self._conn.execute(
                "DELETE FROM settings WHERE key = 'default_agent_id' AND value = ?", (json.dumps(agent_id),)
            )


db = Database(os.path.join(settings.data_dir, "nautionette.db"))
