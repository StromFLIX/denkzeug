"""SQLite storage: chats, messages, runs and settings.

PocketBase-shaped in spirit (one file, no server), plain sqlite3 in practice.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypedDict

from nautionette.ids import new_id

from .backup_admission import BackupAdmission
from .backup_write_fence import configured_admission, mutation, optional_write
from .config import settings
from .db_telemetry import observed_lock
from .output_ids import publication_request_id
from .sqlite_migrations import MigrationDefaults, migrate, open_database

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
    "chat_list_name",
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

# Delegated replies are for the calling agent, not the user's unread inbox.
# Explicit reminders still work per chat, including on delegated chats.
_CHAT_UNREAD = """(marked_unread = 1 OR (delegated_parent_chat_id IS NULL AND EXISTS (
    SELECT 1 FROM messages m WHERE m.chat_id = chats.id AND m.role = 'assistant'
    AND json_extract(m.meta, '$.workflow_activity') IS NULL
    AND m.rowid > COALESCE((SELECT rowid FROM messages WHERE id = chats.last_read_message_id), 0)
)))"""


def _dump_tools(tools: list[str] | None) -> str | None:
    """None means every tool the gateway federates; a list narrows it."""
    return None if tools is None else json.dumps(sorted(set(tools)))


class AgentActivityCounts(TypedDict):
    running: int
    queued: int
    unread: int


class ChatActivity(AgentActivityCounts):
    agents: dict[str, AgentActivityCounts]


class WorkflowSelfHealingRecord(TypedDict):
    enabled: bool
    max_attempts: int
    model: str | None
    reasoning_effort: str | None


class WorkflowSettingsRecord(TypedDict):
    name: str
    chat_list_name: str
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


@dataclass(frozen=True, slots=True)
class WriteResult:
    # Never let a cursor/connection escape its lease (e.g. through cursor.execute()).
    rowcount: int
    lastrowid: int | None


_READ_PRAGMAS = {"database_list", "data_version", "freelist_count", "foreign_key_check", "page_size"}


def _authorize_read(action: int, name: str | None, value: str | None, *_: str | None) -> int:
    # SQLite's query_only still permits ATTACH (which can create a file), and
    # guarded reads must not be able to disable query_only or checkpoint WAL.
    if action in {sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH}:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA and name != "table_info":
        if value is not None or name not in _READ_PRAGMAS:
            return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class Database:
    def __init__(self, path: str, *, backup_admission: BackupAdmission | None = None) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._backup_admission = backup_admission
        with self._mutation_lease():
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = open_database(path)
            try:
                self.schema_revision = migrate(
                    self._conn,
                    MigrationDefaults(
                        settings.agent_model or "openai/gpt-4o-mini", settings.default_agent_set
                    ),
                )
                self._conn.execute("PRAGMA query_only = ON")
            except BaseException:
                self._conn.close()
                raise

    def _mutation_lease(self) -> AbstractContextManager[Callable[[], None]]:
        return mutation(self._backup_admission)

    def optional_write(self) -> AbstractContextManager[bool]:
        """Admission for best-effort session touches and request metrics only."""
        return optional_write(self._backup_admission)

    @contextmanager
    def _write(self, operation: str) -> Generator[None]:
        with observed_lock(self._lock, operation), self._mutation_lease():
            self._conn.execute("PRAGMA query_only = OFF")
            try:
                with self._conn:
                    yield
            finally:
                self._conn.execute("PRAGMA query_only = ON")

    @contextmanager
    def _read(self, operation: str) -> Generator[None]:
        with observed_lock(self._lock, operation):
            self._conn.set_authorizer(_authorize_read)
            try:
                yield
            finally:
                self._conn.set_authorizer(None)

    # ------------------------------------------------------------------ basics

    def execute(self, sql: str, params: Iterable[Any] = ()) -> WriteResult:
        with self._write("execute"):
            cursor = self._conn.execute(sql, tuple(params))
            try:
                return WriteResult(cursor.rowcount, cursor.lastrowid)
            finally:
                cursor.close()

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self._read("query"):
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        """Serialize a complete operation and commit or roll it back atomically."""
        with self._write("transaction"):
            # Acquire the SQLite write reservation BEFORE reading invariants.
            # A Python lock alone cannot serialize multiple backend processes;
            # bootstrap, one-time redemption and last-admin checks must do so.
            self._conn.execute("BEGIN IMMEDIATE")
            yield self._conn

    @contextmanager
    def read_snapshot(self) -> Generator[sqlite3.Connection]:
        """A consistent read across related projections without a write reservation."""
        with self._read("read_snapshot"):
            self._conn.execute("BEGIN")
            try:
                yield self._conn
            finally:
                self._conn.rollback()

    def compact(self) -> None:
        """Explicitly reclaim pages freed by legacy output migration/cleanup."""
        with self._write("compact"):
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
        cli: tuple[str, str, str, float, bool, str | None] | None = None,
        source_workflow: str | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        chat_id = chat_id or new_id("ch")
        with self.transaction() as conn:
            if cli is not None:
                from .cli_preferences import require_enabled

                if owner_user_id is None:
                    raise ValueError("A CLI chat requires an account owner")
                require_enabled(owner_user_id, conn)
            conn.execute(
                "INSERT INTO chats (id, title, agent_set, model, tools, reasoning_effort,"
                " created_at, updated_at, title_state, project_ids, agent_id, agent_name, packages,"
                " last_message_at, last_user_message_at, last_activity_at, timeout_exempt,"
                " system_prompt, agent_customized, owner_user_id, tool_exposure, source_workflow)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
                    source_workflow,
                ),
            )
            if cli is not None:
                conn.execute(
                    "INSERT INTO cli_chats (chat_id,device_id,session_id,runner_id,"
                    "connected_until,browser_enabled,device_name,last_seen_at) VALUES (?,?,?,?,?,?,?,?)",
                    (chat_id, *cli, now),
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
            f"SELECT *, {_CHAT_UNREAD} AS unread FROM chats WHERE id = ?",  # noqa: S608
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
                "SELECT r.browser_enabled, r.connected_until, k.revoked_at, k.expires_at, k.id, "
                "COALESCE(r.device_name,k.name) AS name, r.session_id, r.runner_id, "
                "r.runtime_config, r.browser_selection, COALESCE(p.enabled,1) AS access_enabled "
                "FROM cli_chats r LEFT JOIN api_keys k ON k.id=r.device_id "
                "LEFT JOIN cli_preferences p ON p.user_id=k.owner_user_id WHERE r.chat_id=?",
                (chat_id,),
            ):
                report = json.loads(runner["runtime_config"] or "{}")
                selection = json.loads(runner["browser_selection"] or "{}")
                row["cli"] = {
                    "connected": bool(runner["id"])
                    and bool(runner["access_enabled"])
                    and runner["connected_until"] > now
                    and runner["revoked_at"] is None
                    and (runner["expires_at"] is None or runner["expires_at"] > now),
                    "browser_enabled": bool(runner["browser_enabled"]),
                    "device_name": runner["name"],
                    "session_id": runner["session_id"],
                    "runtime": report.get("settings"),
                    "runtime_current": report.get("runner_id") == runner["runner_id"],
                    "selection_pending": bool(selection.get("id")) and not selection.get("failed"),
                    "selection_error": bool(selection.get("failed")),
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
                f"SELECT *, {_CHAT_UNREAD} AS unread FROM chats WHERE owner_user_id=? "  # noqa: S608
                f"AND {self._ARCHIVED_CHAT} "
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
                f"SELECT *, {_CHAT_UNREAD} AS unread FROM chats WHERE id IN (SELECT id FROM family) "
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
        # Count exactly the files shown in the current Workspace revisions.
        # Use the same page IDs without fetching file data or full CLI settings.
        chat_ids = [row["id"] for row in rows]
        workspace_files = {
            item["chat_id"]: item["n"]
            for item in self.query(
                "SELECT o.chat_id, COUNT(*) AS n FROM chat_outputs o "  # noqa: S608
                "JOIN chat_output_files f ON f.output_id=o.id AND f.revision=o.current_revision "
                f"WHERE o.chat_id IN ({placeholders}) GROUP BY o.chat_id",
                chat_ids,
            )
        }
        cli_origins = {
            item["chat_id"]: {"server_host": item["server_host"], "device_host": item["device_host"]}
            for item in self.query(
                "SELECT chat_id,json_extract(runtime_config, '$.settings.server_host') AS server_host, "  # noqa: S608
                "COALESCE(NULLIF(json_extract(runtime_config, '$.settings.device_host'), ''),device_name) "
                "AS device_host "
                f"FROM cli_chats WHERE chat_id IN ({placeholders})",
                chat_ids,
            )
        }
        for row in rows:
            row["workspace_file_count"] = workspace_files.get(row["id"], 0)
            row["cli_origin"] = cli_origins.get(row["id"])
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
        """Count live turns and unread chats beyond the recent sidebar page.

        Agent membership follows the saved selection, including customized chats.
        Unassigned chats belong to All only. Each running turn is one active agent; each queued turn is one
        waiting message, including paused queues. Steered/completed turns are not
        waiting, even when their user messages remain in history. Unread counts
        exclude archived chats, which aren't reachable from the agent buttons.
        """
        activity: ChatActivity = {"running": 0, "queued": 0, "unread": 0, "agents": {}}

        def add_count(
            agent_id: str | None, metric: Literal["running", "queued", "unread"], count: int
        ) -> None:
            activity[metric] += count
            if agent_id:
                agent = activity["agents"].setdefault(agent_id, {"running": 0, "queued": 0, "unread": 0})
                agent[metric] += count

        owner_params = (owner_user_id,) if owner_user_id is not None else ()
        for row in self.query(
            "SELECT c.agent_id, t.state, COUNT(*) AS n "
            "FROM chat_turns t JOIN chats c ON c.id = t.chat_id "
            "WHERE t.state IN ('running', 'queued') "
            + ("AND c.owner_user_id = ? " if owner_user_id is not None else "")
            + "GROUP BY c.agent_id, t.state",
            owner_params,
        ):
            state = row["state"]
            if state == "running":
                add_count(row["agent_id"], "running", row["n"])
            elif state == "queued":
                add_count(row["agent_id"], "queued", row["n"])
        for row in self.active_workflow_chats():
            if owner_user_id is not None and row["owner_user_id"] != owner_user_id:
                continue
            add_count(row["agent_id"], "running", 1)
        for row in self.query(
            f"SELECT agent_id, COUNT(*) AS n FROM chats WHERE NOT {self._ARCHIVED_CHAT} "  # noqa: S608
            + ("AND owner_user_id = ? " if owner_user_id is not None else "")
            + f"AND {_CHAT_UNREAD} GROUP BY agent_id",
            owner_params,
        ):
            add_count(row["agent_id"], "unread", row["n"])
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
        with self._write("chat_read_state"):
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
        cli_browser_runner: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        with self._write("chat_accept"):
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
            if cli_browser_runner is not None:
                # Reserve the write transaction before checking the runner and
                # queued setting. A browser message cannot race a setting change.
                self._conn.execute("BEGIN IMMEDIATE")
                if not self._conn.execute(
                    "SELECT 1 FROM cli_chats r JOIN api_keys k ON k.id=r.device_id "
                    "WHERE r.chat_id=? AND r.runner_id=? AND r.browser_enabled=1 AND r.connected_until>? "
                    "AND k.revoked_at IS NULL AND (k.expires_at IS NULL OR k.expires_at>?) "
                    "AND NOT EXISTS (SELECT 1 FROM cli_preferences p "
                    "WHERE p.user_id=k.owner_user_id AND p.enabled=0) "
                    "AND (r.browser_selection IS NULL OR json_extract(r.browser_selection, '$.failed')=1)",
                    (chat_id, cli_browser_runner, time.time(), time.time()),
                ).fetchone():
                    raise ValueError("The CLI disconnected or has a pending settings change")
            elif cli_runner is not None:
                self._conn.execute("BEGIN IMMEDIATE")
                if not self._conn.execute(
                    "SELECT 1 FROM cli_chats r JOIN chats c ON c.id=r.chat_id "
                    "WHERE r.chat_id=? AND r.runner_id=? AND r.connected_until>? "
                    "AND NOT EXISTS (SELECT 1 FROM cli_preferences p "
                    "WHERE p.user_id=c.owner_user_id AND p.enabled=0)",
                    (chat_id, cli_runner, time.time()),
                ).fetchone():
                    raise ValueError("The CLI disconnected")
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
        with self._write("chat_dequeue"):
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
        with self._write("chat_consume"):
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
        with self._write("chat_stop"):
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
        with self._write("chat_progress"):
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

    def record_chat_model_diagnostic(self, turn_id: str, diagnostic: Mapping[str, object]) -> None:
        """Record an attempt independently of traces and without overwriting live steps."""
        with self._write("chat_model_diagnostic"):
            self._conn.execute(
                "INSERT INTO chat_turn_events (turn_id, payload) SELECT id, ? FROM chat_turns "
                "WHERE id = ? AND state = 'running'",
                (
                    json.dumps(
                        {"type": "model_diagnostic", "source": "cli-model", "model_diagnostic": diagnostic}
                    ),
                    turn_id,
                ),
            )

    def finish_chat_turn(
        self, turn_id: str, content: str, meta: dict[str, Any], *, cli_sequence: int | None = None
    ) -> None:
        with self._write("chat_finish"):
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
                "chat_list_name": "",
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
            "chat_list_name": row["chat_list_name"],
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
        with self._write("settings_save"):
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
        with self._write("agent_delete"):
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


db = Database(os.path.join(settings.data_dir, "nautionette.db"), backup_admission=configured_admission())
