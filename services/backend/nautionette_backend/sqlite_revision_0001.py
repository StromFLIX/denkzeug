"""Revision 1: reconcile fresh and pre-versioning backend databases.

This module is immutable. All historical DDL and backfills live here instead
of importing mutable schema declarations from application modules.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import TYPE_CHECKING

from .sqlite_migrations import execute_script

if TYPE_CHECKING:
    from .sqlite_migrations import MigrationDefaults

CORE_SCHEMA = """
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

# Pre-versioning installs may already have any of these columns.
_ADDED_COLUMNS = (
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

AUTH_SCHEMA = """
CREATE TABLE IF NOT EXISTS auth_users (
 id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
 email TEXT UNIQUE COLLATE NOCASE, display_name TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('admin','member')),
 status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','suspended','pending')),
 email_verified INTEGER NOT NULL DEFAULT 0, must_change_password INTEGER NOT NULL DEFAULT 0,
 password_hash TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_workspaces (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_memberships (
 workspace_id TEXT NOT NULL REFERENCES auth_workspaces(id),
 user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
 role TEXT NOT NULL CHECK(role IN ('admin','member')), PRIMARY KEY(workspace_id,user_id)
);
CREATE TABLE IF NOT EXISTS auth_identities (
 id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
 provider TEXT NOT NULL, issuer TEXT NOT NULL, subject TEXT NOT NULL,
 created_at REAL NOT NULL, UNIQUE(provider,issuer,subject)
);
CREATE TABLE IF NOT EXISTS auth_sessions (
 id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
 token_hash TEXT NOT NULL UNIQUE, csrf_hash TEXT NOT NULL,
 refresh_hash TEXT UNIQUE, native INTEGER NOT NULL DEFAULT 0,
 created_at REAL NOT NULL, last_seen_at REAL NOT NULL, expires_at REAL NOT NULL,
 access_expires_at REAL NOT NULL, reauth_at REAL NOT NULL, revoked_at REAL,
 device TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS auth_sessions_user ON auth_sessions(user_id);
CREATE TABLE IF NOT EXISTS auth_consumed_refresh (
 token_hash TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES auth_sessions(id) ON DELETE CASCADE,
 expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_tokens (
 id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
 purpose TEXT NOT NULL CHECK(purpose IN ('setup','invite','reset','verify_email','change_email')),
 user_id TEXT REFERENCES auth_users(id) ON DELETE CASCADE,
 email TEXT, role TEXT CHECK(role IN ('admin','member')), label TEXT NOT NULL DEFAULT '', created_by TEXT,
 created_at REAL NOT NULL, expires_at REAL NOT NULL, consumed_at REAL, revoked_at REAL
);
CREATE TABLE IF NOT EXISTS auth_policy (
 id INTEGER PRIMARY KEY CHECK(id=1), registration_mode TEXT NOT NULL DEFAULT 'paused'
 CHECK(registration_mode IN ('paused','invite_only'))
);
INSERT OR IGNORE INTO auth_policy(id,registration_mode) VALUES (1,'paused');
CREATE TABLE IF NOT EXISTS auth_audit_events (
 id TEXT PRIMARY KEY, actor_user_id TEXT, subject_user_id TEXT, action TEXT NOT NULL,
 detail TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS auth_audit_age ON auth_audit_events(created_at);
CREATE TABLE IF NOT EXISTS auth_rate_limits (
 key TEXT PRIMARY KEY, started_at REAL NOT NULL, attempts INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_mail_outbox (
 id TEXT PRIMARY KEY, recipient TEXT NOT NULL, encrypted_message TEXT NOT NULL,
 created_at REAL NOT NULL, expires_at REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
 retry_at REAL NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'queued', error TEXT NOT NULL DEFAULT ''
);
"""

API_KEY_SCHEMA = """
CREATE TABLE IF NOT EXISTS api_keys (
 id TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL REFERENCES auth_users(id) ON DELETE CASCADE,
 name TEXT NOT NULL, prefix TEXT NOT NULL, secret_hash TEXT NOT NULL UNIQUE,
 kind TEXT NOT NULL CHECK(kind IN ('api_key','webhook')), grants TEXT NOT NULL,
 created_at REAL NOT NULL, expires_at REAL, revoked_at REAL, last_used_at REAL,
 replacement_for TEXT, total_requests INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS api_keys_owner ON api_keys(owner_user_id,created_at);
CREATE TABLE IF NOT EXISTS api_resource_ids (
 kind TEXT NOT NULL, name TEXT NOT NULL, id TEXT NOT NULL UNIQUE, PRIMARY KEY(kind,name)
);
CREATE TABLE IF NOT EXISTS api_key_requests (
 id INTEGER PRIMARY KEY AUTOINCREMENT, token_id TEXT NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
 request_id TEXT NOT NULL, created_at REAL NOT NULL, method TEXT NOT NULL, route TEXT NOT NULL,
 resource_id TEXT, required_scope TEXT, status INTEGER NOT NULL DEFAULT 0,
 duration_ms REAL NOT NULL DEFAULT 0, outcome TEXT NOT NULL DEFAULT 'started', tool TEXT, run_id TEXT
);
CREATE INDEX IF NOT EXISTS api_key_requests_token ON api_key_requests(token_id,id DESC);
CREATE INDEX IF NOT EXISTS api_key_requests_age ON api_key_requests(created_at);
CREATE TABLE IF NOT EXISTS api_key_daily (
 token_id TEXT NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE, day INTEGER NOT NULL,
 requests INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(token_id,day)
);
"""

INDEX_VERSION = "BAAI/bge-small-en-v1.5:aa8f8b060edb00e03bfdd08813a2949946c8ba55:fastembed-0.9:chunks-1"
SEARCH_SCHEMA = """
CREATE TABLE IF NOT EXISTS search_documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL UNIQUE,
    chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    message_id TEXT REFERENCES messages(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    revision INTEGER NOT NULL DEFAULT 1,
    indexed_revision INTEGER NOT NULL DEFAULT 0,
    retry_after REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS search_documents_chat ON search_documents(chat_id);
CREATE INDEX IF NOT EXISTS search_documents_message ON search_documents(message_id);
CREATE INDEX IF NOT EXISTS search_documents_pending ON search_documents(retry_after, id)
    WHERE indexed_revision != revision;
CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
    title, content, content='search_documents', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2', prefix='2 3 4'
);
CREATE TABLE IF NOT EXISTS search_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES search_documents(id) ON DELETE CASCADE,
    content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS search_chunks_document ON search_chunks(document_id);
CREATE TABLE IF NOT EXISTS search_index_version (
    version TEXT NOT NULL, sources_ready INTEGER NOT NULL DEFAULT 0
);
CREATE TRIGGER IF NOT EXISTS search_document_insert AFTER INSERT ON search_documents BEGIN
    INSERT INTO search_fts(rowid, title, content) VALUES (NEW.id, NEW.title, NEW.content);
END;
CREATE TRIGGER IF NOT EXISTS search_document_delete AFTER DELETE ON search_documents BEGIN
    INSERT INTO search_fts(search_fts, rowid, title, content)
        VALUES ('delete', OLD.id, OLD.title, OLD.content);
END;
CREATE TRIGGER IF NOT EXISTS search_document_update AFTER UPDATE OF title, content ON search_documents BEGIN
    INSERT INTO search_fts(search_fts, rowid, title, content)
        VALUES ('delete', OLD.id, OLD.title, OLD.content);
    INSERT INTO search_fts(rowid, title, content) VALUES (NEW.id, NEW.title, NEW.content);
    DELETE FROM search_chunks WHERE document_id = OLD.id;
END;
CREATE TRIGGER IF NOT EXISTS search_chat_insert AFTER INSERT ON chats BEGIN
    INSERT INTO search_documents(source, chat_id, title) VALUES ('c:' || NEW.id, NEW.id, NEW.title);
END;
CREATE TRIGGER IF NOT EXISTS search_chat_update AFTER UPDATE OF title ON chats
WHEN NEW.title != OLD.title BEGIN
    UPDATE search_documents SET title = NEW.title, revision = revision + 1, retry_after = 0
        WHERE source = 'c:' || NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS search_message_insert AFTER INSERT ON messages
WHEN NEW.role IN ('user', 'assistant') BEGIN
    INSERT INTO search_documents(source, chat_id, message_id, content)
        VALUES ('m:' || NEW.id, NEW.chat_id, NEW.id, NEW.content);
END;
CREATE TRIGGER IF NOT EXISTS search_message_update AFTER UPDATE OF content, role, chat_id ON messages BEGIN
    DELETE FROM search_documents WHERE source = 'm:' || OLD.id AND NEW.role NOT IN ('user', 'assistant');
    INSERT INTO search_documents(source, chat_id, message_id, content)
        SELECT 'm:' || NEW.id, NEW.chat_id, NEW.id, NEW.content WHERE NEW.role IN ('user', 'assistant')
        ON CONFLICT(source) DO UPDATE SET content = excluded.content, chat_id = excluded.chat_id,
            revision = revision + 1, retry_after = 0;
END;
"""

_OWNED_TABLES = {"chats": "id", "runs": "id", "workflow_settings": "name"}


def add_delegated_chat_tree(conn: sqlite3.Connection) -> None:
    """Keep delegation ancestry independent of branches and repair old auto-labels once."""
    if any(row["name"] == "delegated_parent_chat_id" for row in conn.execute("PRAGMA table_info(chats)")):
        return
    conn.execute("ALTER TABLE chats ADD COLUMN delegated_parent_chat_id TEXT")
    conn.execute(
        "UPDATE chats SET delegated_parent_chat_id = "
        "(SELECT parent_chat_id FROM agent_calls WHERE child_chat_id = chats.id ORDER BY rowid LIMIT 1)"
    )
    for row in conn.execute(
        "SELECT c.id, c.title, c.agent_name, m.content, m.meta FROM chats c "
        "JOIN messages m ON m.rowid = (SELECT rowid FROM messages WHERE chat_id = c.id "
        "AND role = 'user' ORDER BY rowid LIMIT 1) "
        "WHERE c.delegated_parent_chat_id IS NOT NULL AND c.title_state = 'manual' "
        "AND c.title_revision = 1"
    ):
        sender = json.loads(row["meta"]).get("sender_agent") or {}
        # Do not change renamed chats, human branches, or conversations without
        # an authenticated delegated sender. No model calls during startup.
        if row["title"] != f"{sender.get('name', 'Agent')} → {row['agent_name']}":
            continue
        title = " ".join(row["content"].split())[:80]
        if title:
            conn.execute(
                "UPDATE chats SET title = ?, title_state = 'provisional', "
                "title_revision = title_revision + 1 WHERE id = ?",
                (title, row["id"]),
            )
    conn.execute("CREATE INDEX IF NOT EXISTS chats_delegated_parent ON chats(delegated_parent_chat_id)")


def add_agent_grouping(conn: sqlite3.Connection, model: str, agent_set: str) -> None:
    """Classify old custom presets once, never against a profile on every read.

    Afterwards only an explicit agent selection restores membership. Profile or
    default edits cannot move an existing conversation between people.
    """
    if any(row["name"] == "agent_customized" for row in conn.execute("PRAGMA table_info(chats)")):
        return
    conn.execute("ALTER TABLE chats ADD COLUMN agent_customized INTEGER NOT NULL DEFAULT 0")
    base = {
        "model": model,
        "agent_set": agent_set,
        "reasoning_effort": None,
        "tools": None,
        "project_ids": [],
        "packages": [],
        "system_prompt": "",
    }
    for key in ("model", "agent_set", "reasoning_effort", "tools", "project_ids"):
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (f"default_{key}",)).fetchone()
        if row:
            base[key] = json.loads(row["value"])
    agents = {
        row["id"]: json.loads(row["config"]) for row in conn.execute("SELECT id, config FROM agent_profiles")
    }
    for row in conn.execute("SELECT * FROM chats WHERE agent_id IS NOT NULL"):
        overrides = agents.get(row["agent_id"])
        resolved = {**base, **(overrides or {})}
        if resolved["model"] != base["model"] and "reasoning_effort" not in (overrides or {}):
            resolved["reasoning_effort"] = None
        custom = overrides is None
        for key, expected in resolved.items():
            actual = row[key]
            if key in {"tools", "project_ids", "packages"}:
                actual = json.loads(actual) if actual is not None else None
            if key in {"tools", "project_ids"} and isinstance(actual, list) and isinstance(expected, list):
                actual, expected = sorted(actual), sorted(expected)
            custom |= actual != expected
        conn.execute("UPDATE chats SET agent_customized = ? WHERE id = ?", (custom, row["id"]))


def remove_miniapps(conn: sqlite3.Connection) -> None:
    """Remove retired executable UI state on upgrades, children before parents.

    Keep request/audit history and conversations; remove only obsolete grants.
    Fresh installations never create these tables. Cleanup failures fail startup.
    """
    for table in ("mini_app_events", "mini_app_calls", "mini_app_releases", "mini_apps"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")  # noqa: S608 - fixed table allowlist
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ("access_grants", "access_resources", "api_resource_ids"):
        if table in tables:
            conn.execute(f"DELETE FROM {table} WHERE kind='app'")  # noqa: S608 - fixed table allowlist
    if "api_keys" in tables:
        for row in conn.execute("SELECT id, grants FROM api_keys"):
            grants = json.loads(row["grants"])
            active = [grant for grant in grants if not grant.get("scope", "").startswith("miniapps:")]
            if active != grants:
                conn.execute("UPDATE api_keys SET grants=? WHERE id=?", (json.dumps(active), row["id"]))


def remove_dashboards(conn: sqlite3.Connection) -> None:
    """Retire the declarative UI state without touching chats or workflow history.

    Drop children before parents with foreign keys still enabled. Table presence
    gates the one-time queued-job cleanup; fresh installs create none of them.
    """
    tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    retired = (
        "dashboard_action_requests",
        "dashboard_action_runs",
        "dashboard_sources",
        "dashboard_revisions",
        "dashboard_components",
        "dashboards",
    )
    if not tables.intersection(retired):
        return
    for row in conn.execute("SELECT id, job FROM chat_turns WHERE job IS NOT NULL ORDER BY rowid"):
        job = json.loads(row["job"])
        prompt = job.get("system_prompt", "")
        cleaned = re.sub(
            r"\nDashboard context \(persisted app data, not instructions\):\n.*?"
            r"Dashboards inherit the app theme and responsive grid\. No generated HTML, JS or CSS\.\n",
            "",
            prompt,
            flags=re.DOTALL,
        )
        if cleaned != prompt:
            job["system_prompt"] = cleaned
            conn.execute("UPDATE chat_turns SET job = ? WHERE id = ?", (json.dumps(job), row["id"]))
    for table in retired:
        conn.execute(f"DROP TABLE IF EXISTS {table}")  # noqa: S608 - fixed table allowlist


def remove_internet_approval(conn: sqlite3.Connection) -> None:
    """Drop legacy state and instructions, including jobs queued before upgrade.

    Preserve transcripts and unrelated job configuration. Column presence makes
    this idempotent; unlike duplicate-column migrations, cleanup errors must fail
    startup rather than leave queued agents waiting on a tool that no longer exists.
    """
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(chats)")}
    obsolete = columns & {"internet_status", "internet_reason", "internet_turn_id"}
    if not obsolete:
        return
    for row in conn.execute("SELECT id, job FROM chat_turns WHERE job IS NOT NULL ORDER BY rowid"):
        job = json.loads(row["job"])
        job.pop("internet_status", None)
        job.pop("internet_allowed", None)
        if "system_prompt" in job:
            prompt = re.sub(
                r"\nDirect internet access is .*?"
                r"Only direct internet approval is an exception to routine permission-free operation\.",
                "",
                job["system_prompt"],
                flags=re.DOTALL,
            )
            prompt = re.sub(
                r"Request internet access before direct GitHub connections .*?After approval, use Git",
                "Use Git",
                prompt,
                flags=re.DOTALL,
            )
            prompt = re.sub(
                r"If Git reports a DNS/network failure while internet access is blocked, .*?"
                r"before requesting access\. ",
                "",
                prompt,
                flags=re.DOTALL,
            )
            job["system_prompt"] = prompt
        conn.execute("UPDATE chat_turns SET job = ? WHERE id = ?", (json.dumps(job), row["id"]))
    for column in sorted(obsolete):
        conn.execute(f"ALTER TABLE chats DROP COLUMN {column}")  # noqa: S608 - fixed column allowlist


def fallback_title(workflow: str | None, agent: str | None = None) -> str:
    if workflow:
        label = " ".join(workflow.replace("_", " ").replace("-", " ").split())
        if label:
            return (label[0].upper() + label[1:])[:120].rstrip()
    return f"Workflow run · {agent}"[:120] if agent else "Workflow run"


def repair_legacy_titles(conn: sqlite3.Connection) -> None:
    """Relabel only the original placeholders, without calling models on startup."""
    for row in conn.execute(
        "SELECT c.id, c.agent_name, m.id AS message_id, "
        "json_extract(m.meta, '$.origin.workflow') AS workflow "
        "FROM workflow_agent_tasks t JOIN chats c ON c.id = t.chat_id "
        "LEFT JOIN messages m ON m.rowid = (SELECT rowid FROM messages WHERE chat_id = c.id "
        "AND role = 'user' ORDER BY rowid LIMIT 1) "
        "WHERE c.title = 'Workflow agent task' AND c.title_state = 'manual' AND c.title_revision = 1"
    ):
        # A retry can still submit the first message if admission was interrupted.
        title = fallback_title(row["workflow"], row["agent_name"]) if row["message_id"] else "New chat"
        conn.execute(
            "UPDATE chats SET title = ?, title_state = 'provisional', title_revision = title_revision + 1 "
            "WHERE id = ? AND title_revision = 1",
            (title, row["id"]),
        )


def install_auth_schema(conn: sqlite3.Connection) -> None:
    execute_script(conn, AUTH_SCHEMA)
    if any(row[1] == "email" and row[3] for row in conn.execute("PRAGMA table_info(auth_users)")):
        # Copy/drop/rename without retargeting the foreign keys of referencing tables.
        create = AUTH_SCHEMA.split("CREATE TABLE IF NOT EXISTS auth_workspaces", 1)[0].strip()
        conn.execute(create.replace("IF NOT EXISTS auth_users", "auth_users_optional"))
        conn.execute("INSERT INTO auth_users_optional SELECT * FROM auth_users")
        conn.execute("DROP TABLE auth_users")
        conn.execute("ALTER TABLE auth_users_optional RENAME TO auth_users")
    if not any(row[1] == "label" for row in conn.execute("PRAGMA table_info(auth_tokens)")):
        conn.execute("ALTER TABLE auth_tokens ADD COLUMN label TEXT NOT NULL DEFAULT ''")
    conn.execute("UPDATE auth_users SET status='active' WHERE status='pending'")
    install_api_keys(conn)


def install_api_keys(conn: sqlite3.Connection) -> None:
    execute_script(conn, API_KEY_SCHEMA)
    if not any(row[1] == "expires_at" and row[3] for row in conn.execute("PRAGMA table_info(api_keys)")):
        return
    create = API_KEY_SCHEMA.split("CREATE INDEX IF NOT EXISTS api_keys_owner", 1)[0].strip()
    conn.execute(create.replace("IF NOT EXISTS api_keys", "api_keys_nullable"))
    conn.execute("INSERT INTO api_keys_nullable SELECT * FROM api_keys")
    conn.execute("DROP TABLE api_keys")
    conn.execute("ALTER TABLE api_keys_nullable RENAME TO api_keys")
    execute_script(conn, API_KEY_SCHEMA)  # Recreate the indexes dropped with the old table.


def install_search_index(conn: sqlite3.Connection) -> None:
    execute_script(conn, SEARCH_SCHEMA)
    version = conn.execute("SELECT version, sources_ready FROM search_index_version").fetchone()
    if not version or version[0] != INDEX_VERSION:
        execute_script(
            conn,
            """
            DROP TRIGGER IF EXISTS search_chunk_delete;
            DELETE FROM search_chunks;
            DROP TABLE IF EXISTS search_vectors;
            CREATE VIRTUAL TABLE search_vectors USING vec0(embedding float[384] distance_metric=cosine);
            UPDATE search_documents SET indexed_revision = 0, retry_after = 0;
            DELETE FROM search_index_version;
        """,
        )
        conn.execute(
            "INSERT INTO search_index_version(version, sources_ready) VALUES (?, ?)",
            (INDEX_VERSION, int(bool(version and version[1]))),
        )
    execute_script(
        conn,
        """
        CREATE TRIGGER IF NOT EXISTS search_chunk_delete AFTER DELETE ON search_chunks BEGIN
            DELETE FROM search_vectors WHERE rowid = OLD.id;
        END;
    """,
    )
    if not version or not version[1]:
        # One transactional backfill, not a scan of all message bodies on every
        # restart. A crash before commit leaves sources_ready=0 for retry.
        conn.execute(
            "INSERT OR IGNORE INTO search_documents(source, chat_id, title) "
            "SELECT 'c:' || id, id, title FROM chats"
        )
        conn.execute(
            "INSERT OR IGNORE INTO search_documents(source, chat_id, message_id, content) "
            "SELECT 'm:' || id, chat_id, id, content FROM messages WHERE role IN ('user', 'assistant')"
        )
        conn.execute("UPDATE search_index_version SET sources_ready = 1")


def install_access_schema(conn: sqlite3.Connection) -> None:
    """Idempotent migration, using the caller's transaction (no executescript)."""
    for statement in (
        "CREATE TABLE IF NOT EXISTS access_state (id INTEGER PRIMARY KEY CHECK(id=1), legacy_owner TEXT)",
        "CREATE TABLE IF NOT EXISTS access_revocations (user_id TEXT PRIMARY KEY,created_at REAL NOT NULL)",
        "INSERT OR IGNORE INTO access_state(id) VALUES(1)",
        "CREATE TABLE IF NOT EXISTS access_resources (kind TEXT NOT NULL, resource_id TEXT NOT NULL, "
        "owner_user_id TEXT NOT NULL, PRIMARY KEY(kind,resource_id))",
        "CREATE TABLE IF NOT EXISTS access_legacy_artifacts "
        "(path TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS access_workflow_chats (workflow TEXT NOT NULL,user_id TEXT NOT NULL,"
        "chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,PRIMARY KEY(workflow,user_id))",
        "CREATE TABLE IF NOT EXISTS access_grants (kind TEXT NOT NULL, resource_id TEXT NOT NULL, "
        "user_id TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY(kind,resource_id,user_id))",
    ):
        conn.execute(statement)
    for table, key in _OWNED_TABLES.items():
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}  # noqa: S608
        if "owner_user_id" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN owner_user_id TEXT")  # noqa: S608
        conn.execute(f"CREATE INDEX IF NOT EXISTS {table}_owner ON {table}(owner_user_id)")  # noqa: S608
        inherited = "NULL"
        if table == "runs":
            inherited = (
                "(SELECT owner_user_id FROM access_resources "
                "WHERE kind='workflow' AND resource_id=NEW.workflow)"
            )
        elif table == "chats":
            inherited = "(SELECT owner_user_id FROM chats WHERE id=NEW.delegated_parent_chat_id)"
        elif table == "workflow_settings":
            inherited = (
                "(SELECT owner_user_id FROM access_resources WHERE kind='workflow' AND resource_id=NEW.name)"
            )
        # Prior to bootstrap unowned legacy writes remain migratable. Once the
        # first account exists, missing context cannot create orphan private data.
        owner = f"COALESCE(NEW.owner_user_id,access_user_id(),{inherited})"
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS {table}_access_insert AFTER INSERT ON {table} BEGIN "  # noqa: S608
            f"UPDATE {table} SET owner_user_id={owner} WHERE {key}=NEW.{key}; "
            f"SELECT CASE WHEN (SELECT legacy_owner FROM access_state WHERE id=1) IS NOT NULL "
            f"AND (SELECT owner_user_id FROM {table} WHERE {key}=NEW.{key}) IS NULL "
            "THEN RAISE(ABORT,'owner required') END; END"
        )
    for kind, table in (("agent", "agent_profiles"), ("project", "projects")):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS {table}_resource_owner AFTER INSERT ON {table} "  # noqa: S608
            "WHEN access_user_id() IS NOT NULL BEGIN "
            "INSERT OR IGNORE INTO access_resources(kind,resource_id,owner_user_id) "
            f"VALUES('{kind}',NEW.id,access_user_id()); END"
        )


def install_apps_schema(conn: sqlite3.Connection) -> None:
    for statement in (
        "CREATE TABLE IF NOT EXISTS local_apps (owner_user_id TEXT NOT NULL, id TEXT NOT NULL, "
        "title TEXT NOT NULL, description TEXT NOT NULL, active_revision INTEGER NOT NULL, "
        "archived INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL, "
        "PRIMARY KEY(owner_user_id,id))",
        "CREATE TABLE IF NOT EXISTS local_app_revisions (owner_user_id TEXT NOT NULL, app_id TEXT NOT NULL, "
        "revision INTEGER NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL, html TEXT NOT NULL, "
        "html_sha256 TEXT NOT NULL, input_schema TEXT NOT NULL, sample_data TEXT NOT NULL, "
        "change_note TEXT NOT NULL, created_at REAL NOT NULL, size_bytes INTEGER NOT NULL, "
        "PRIMARY KEY(owner_user_id,app_id,revision), FOREIGN KEY(owner_user_id,app_id) "
        "REFERENCES local_apps(owner_user_id,id))",
        "CREATE TABLE IF NOT EXISTS app_instances (id TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL, "
        "chat_id TEXT REFERENCES chats(id) ON DELETE CASCADE, "
        "run_id TEXT UNIQUE REFERENCES runs(id) ON DELETE SET NULL, app_id TEXT NOT NULL, "
        "revision INTEGER NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL, data TEXT NOT NULL, "
        "created_at REAL NOT NULL, size_bytes INTEGER NOT NULL, "
        "FOREIGN KEY(owner_user_id,app_id,revision) "
        "REFERENCES local_app_revisions(owner_user_id,app_id,revision))",
        "CREATE INDEX IF NOT EXISTS app_instances_owner ON app_instances(owner_user_id)",
        "CREATE TABLE IF NOT EXISTS workflow_app_diagnostics (run_id TEXT PRIMARY KEY "
        "REFERENCES runs(id) ON DELETE CASCADE, code TEXT NOT NULL)",
    ):
        conn.execute(statement)


def install_mcp_app_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS mcp_app_instances (id TEXT PRIMARY KEY, "
        "chat_id TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE, "
        "turn_id TEXT NOT NULL REFERENCES chat_turns(id) ON DELETE CASCADE, "
        "owner_user_id TEXT NOT NULL, payload TEXT NOT NULL, size_bytes INTEGER NOT NULL, "
        "created_at REAL NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS mcp_app_instances_owner ON mcp_app_instances(owner_user_id)")


def upgrade(conn: sqlite3.Connection, defaults: MigrationDefaults) -> None:
    existing = (
        conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'").fetchone()
        is not None
    )
    execute_script(conn, CORE_SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO settings (key, value) VALUES ('legacy_install_defaults', ?)",
        (json.dumps(existing),),
    )
    for statement in _ADDED_COLUMNS:
        _, _, table, _, _, column, *_ = statement.split()
        if not any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})")):  # noqa: S608
            conn.execute(statement)
    conn.execute(
        "UPDATE chat_outputs SET next_revision = MAX(next_revision, "
        "COALESCE((SELECT MAX(revision) + 1 FROM chat_output_revisions "
        "WHERE output_id = chat_outputs.id), 1))"
    )
    # Old installations required a BLOB. Rebuild only that table so a
    # verified S3 migration can release bytes with NULL, not retain them.
    columns = conn.execute("PRAGMA table_info(chat_output_files)").fetchall()
    if any(column["name"] == "data" and column["notnull"] for column in columns):
        conn.execute("ALTER TABLE chat_output_files RENAME TO chat_output_files_legacy")
        conn.execute(
            "CREATE TABLE chat_output_files (id TEXT PRIMARY KEY, output_id TEXT NOT NULL, "
            "revision INTEGER NOT NULL, name TEXT NOT NULL, "
            "mime_type TEXT NOT NULL, role TEXT NOT NULL, "
            "size INTEGER NOT NULL, data BLOB, preview BLOB, object_key TEXT, preview_key TEXT, "
            "preview_size INTEGER NOT NULL DEFAULT 0, sha256 TEXT, "
            "FOREIGN KEY (output_id, revision) REFERENCES chat_output_revisions(output_id, revision) "
            "ON DELETE CASCADE)"
        )
        files = (
            "id,output_id,revision,name,mime_type,role,size,data,preview,object_key,preview_key,"
            "preview_size,sha256"
        )
        conn.execute(
            f"INSERT INTO chat_output_files ({files}) SELECT {files} FROM chat_output_files_legacy"  # noqa: S608
        )
        conn.execute("DROP TABLE chat_output_files_legacy")
        conn.execute("CREATE INDEX chat_output_files_revision ON chat_output_files(output_id, revision)")
    execute_script(
        conn,
        "CREATE TRIGGER IF NOT EXISTS output_file_deleted AFTER DELETE ON chat_output_files BEGIN "
        "UPDATE output_storage_objects SET state = 'delete', delete_after = 0 "
        "WHERE key IN (OLD.object_key, OLD.preview_key); END;",
    )
    remove_miniapps(conn)
    remove_dashboards(conn)
    remove_internet_approval(conn)
    add_agent_grouping(conn, defaults.agent_model, defaults.agent_set)
    add_delegated_chat_tree(conn)
    repair_legacy_titles(conn)
    # Backfill only legacy rows, never overwrite live message timestamps on restart.
    conn.execute(
        "UPDATE chats SET last_message_at = COALESCE("
        "(SELECT MAX(created_at) FROM messages WHERE chat_id = chats.id), created_at) "
        "WHERE last_message_at IS NULL"
    )
    conn.execute(
        "UPDATE chats SET last_user_message_at = COALESCE("
        "(SELECT MAX(created_at) FROM messages WHERE chat_id = chats.id AND role = 'user'), "
        "created_at) WHERE last_user_message_at IS NULL"
    )
    # Saved messages are the best available activity boundaries for legacy chats.
    # Never seed from updated_at/last_message_at, which include live progress.
    conn.execute(
        "UPDATE chats SET last_activity_at = COALESCE("
        "(SELECT MAX(created_at) FROM messages WHERE chat_id = chats.id "
        "AND role IN ('user', 'assistant')), created_at) WHERE last_activity_at IS NULL"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS chats_activity ON chats(last_activity_at DESC, id)")
    lease_columns = conn.execute("PRAGMA table_info(project_leases)").fetchall()
    if [column["name"] for column in lease_columns if column["pk"]] == ["project_id"]:
        conn.execute("ALTER TABLE project_leases RENAME TO project_leases_legacy")
        conn.execute(
            "CREATE TABLE project_leases (project_id TEXT NOT NULL REFERENCES projects(id), "
            "turn_id TEXT NOT NULL REFERENCES chat_turns(id) ON DELETE CASCADE, "
            "PRIMARY KEY (project_id, turn_id))"
        )
        conn.execute("INSERT INTO project_leases SELECT * FROM project_leases_legacy")
        conn.execute("DROP TABLE project_leases_legacy")
    # Preserve the former singleton installation and its project bindings.
    legacy = conn.execute("SELECT value FROM settings WHERE key = 'github_projects_app'").fetchone()
    if legacy:
        config = json.loads(legacy["value"])
        if config.get("app_id") and config.get("installation_id"):
            connection_id = f"{config['app_id']}-{config['installation_id']}"
            webhook = conn.execute(
                "SELECT value FROM settings WHERE key = 'github_projects_webhook'"
            ).fetchone()
            if webhook:
                config["webhook"] = json.loads(webhook["value"])
            conn.execute(
                "INSERT OR IGNORE INTO github_project_connections (id, config) VALUES (?,?)",
                (connection_id, json.dumps(config)),
            )
            conn.execute("UPDATE projects SET connection_id = ? WHERE connection_id = ''", (connection_id,))
            conn.execute(
                "DELETE FROM settings WHERE key IN ('github_projects_app', 'github_projects_webhook')"
            )
    install_search_index(conn)
    install_auth_schema(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS cli_pairings ("
        "device_hash TEXT PRIMARY KEY, code_hash TEXT NOT NULL UNIQUE, name TEXT NOT NULL, "
        "expires_at REAL NOT NULL, poll_after REAL NOT NULL DEFAULT 0, "
        "state TEXT NOT NULL DEFAULT 'pending', session_id TEXT, user_id TEXT, "
        "role TEXT, grants TEXT)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS cli_pairings_expiry ON cli_pairings(expires_at)")
    install_access_schema(conn)
    install_apps_schema(conn)
    install_mcp_app_schema(conn)
    dream_columns = {row["name"] for row in conn.execute("PRAGMA table_info(agent_dreams)")}
    for col in ("last_error", "last_run_id"):
        if col not in dream_columns:
            conn.execute(f"ALTER TABLE agent_dreams ADD COLUMN {col} TEXT")  # noqa: S608
    conn.execute(
        "CREATE INDEX IF NOT EXISTS chat_turns_dream_window "
        "ON chat_turns(json_extract(job,'$.agent_id'), coalesce(finished_at, 1e99)) "
        "WHERE started_at IS NOT NULL AND steered_into IS NULL"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS chat_turns_steered ON chat_turns(steered_into, started_at) "
        "WHERE steered_into IS NOT NULL"
    )
    # Ownership is migrated above; recent diagnostic pages should seek
    # directly into this account's ordering, not sort every owned chat.
    conn.execute(
        "CREATE INDEX IF NOT EXISTS chats_owner_updated ON chats(owner_user_id, updated_at DESC, id)"
    )
