"""Durable workflow activity in normal conversations, separate from model turns."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from typing import Literal, TypedDict

from nautionette.ids import new_id

from .db import db
from .events import bus
from .runtime import runtime

CallKind = Literal["agent", "recall", "repair"]


class CallCard(TypedDict):
    id: str
    kind: CallKind
    state: str
    name: str
    agent_id: str | None
    chat_id: str | None
    summary: str


def destination(
    conn: sqlite3.Connection,
    name: str,
    owner: str | None,
    title: str,
    agent_set: str,
    model: str,
    now: float,
) -> tuple[str, bool]:
    """The historical same/new policy, shared by start and legacy result delivery."""
    config = conn.execute("SELECT * FROM workflow_settings WHERE name = ?", (name,)).fetchone()
    same = config is None or config["chat_mode"] == "same"
    private = (
        conn.execute(
            "SELECT a.chat_id FROM access_workflow_chats a JOIN chats c ON c.id=a.chat_id "
            "WHERE a.workflow=? AND a.user_id=? AND c.owner_user_id=?",
            (name, owner, owner),
        ).fetchone()
        if same and owner
        else None
    )
    candidate = private["chat_id"] if private else config["chat_id"] if config and same else None
    if (
        candidate
        and conn.execute(
            "SELECT 1 FROM chats WHERE id=? AND owner_user_id IS ?", (candidate, owner)
        ).fetchone()
    ):
        return str(candidate), False
    chat_id = new_id("ch")
    suffix = "" if same else time.strftime(" %d %b %H:%M")
    conn.execute(
        "INSERT INTO chats (id,title,agent_set,model,created_at,updated_at,last_message_at,"
        "last_user_message_at,last_activity_at,title_state,owner_user_id,source_workflow) "
        "VALUES (?,?,?,?,?,?,?,?,?,'manual',?,?)",
        (chat_id, (title + suffix)[:120], agent_set, model, now, now, now, now, now, owner, name),
    )
    if same:
        resource = conn.execute(
            "SELECT owner_user_id FROM access_resources WHERE kind='workflow' AND resource_id=?",
            (name,),
        ).fetchone()
        if (not resource or resource["owner_user_id"] == owner) and (
            not config or config["owner_user_id"] == owner
        ):
            conn.execute(
                "INSERT INTO workflow_settings (name,chat_id,owner_user_id) VALUES (?,?,?) "
                "ON CONFLICT(name) DO UPDATE SET chat_id=excluded.chat_id",
                (name, chat_id, owner),
            )
        if owner:
            conn.execute(
                "INSERT INTO access_workflow_chats VALUES (?,?,?) ON CONFLICT(workflow,user_id) "
                "DO UPDATE SET chat_id=excluded.chat_id",
                (name, owner, chat_id),
            )
    return chat_id, True


def _event_id(run_id: str, key: str) -> str:
    return hashlib.sha256(f"workflow-activity:{run_id}:{key}".encode()).hexdigest()


def _event(
    conn: sqlite3.Connection,
    run_id: str,
    chat_id: str,
    key: str,
    content: str,
    meta: dict[str, object],
    now: float,
) -> None:
    message_id = _event_id(run_id, key)
    conn.execute(
        "INSERT INTO messages (id,chat_id,role,content,meta,created_at) VALUES (?,?,'assistant',?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET content=excluded.content,meta=excluded.meta "
        "WHERE messages.chat_id=excluded.chat_id "
        "AND (messages.meta!=excluded.meta OR messages.content!=excluded.content)",
        (message_id, chat_id, content, json.dumps({**meta, "workflow_activity": run_id}), now),
    )


def ensure(workflow_id: str, *, title: str | None = None, retry_of: str | None = None) -> str | None:
    """Pin the destination once; an explicitly deleted chat is never resurrected."""
    now = time.time()
    agent_set, model = runtime("default_agent_set"), runtime("default_model")
    with db.transaction() as conn:
        run = conn.execute("SELECT * FROM runs WHERE workflow_id=?", (workflow_id,)).fetchone()
        if not run:
            return None
        existing = conn.execute(
            "SELECT c.id FROM workflow_run_chats w LEFT JOIN chats c ON c.id=w.chat_id "
            "AND c.owner_user_id IS ? WHERE w.run_id=?",
            (run["owner_user_id"], run["id"]),
        ).fetchone()
        if existing:
            return str(existing["id"]) if existing["id"] else None
        if run["status"] != "running":
            return None
        previous = (
            conn.execute(
                "SELECT w.chat_id,w.attempt,c.id AS live_chat, "
                "COALESCE(w.root_workflow_id,h.root_workflow_id,r.workflow_id) AS root_id FROM runs r "
                "JOIN workflow_run_chats w ON w.run_id=r.id "
                "LEFT JOIN workflow_self_heal_attempts h ON h.retry_workflow_id=r.workflow_id "
                "LEFT JOIN chats c ON c.id=w.chat_id AND c.owner_user_id IS r.owner_user_id "
                "WHERE r.workflow_id=? AND r.workflow=? AND r.owner_user_id IS ?",
                (retry_of, run["workflow"], run["owner_user_id"]),
            ).fetchone()
            if retry_of
            else None
        )
        if previous:
            chat_id, created = str(previous["chat_id"]), False
        else:
            chat_id, created = destination(
                conn,
                run["workflow"],
                run["owner_user_id"],
                title or run["workflow"],
                agent_set,
                model,
                now,
            )
        attempt = int(previous["attempt"]) + 1 if previous else 1
        conn.execute(
            "INSERT INTO workflow_run_chats (run_id,chat_id,attempt,created_chat,root_workflow_id) "
            "VALUES (?,?,?,?,?)",
            (run["id"], chat_id, attempt, created, previous["root_id"] if previous else workflow_id),
        )
        if previous and not previous["live_chat"]:
            return None
        conn.execute("UPDATE chats SET last_activity_at=? WHERE id=?", (now, chat_id))
        _event(
            conn,
            run["id"],
            chat_id,
            "start",
            "The workflow started." if attempt == 1 else "The workflow is retrying after self-healing.",
            {
                "origin": {
                    "kind": "workflow",
                    "relation": "start",
                    "workflow": run["workflow"],
                    "workflow_id": workflow_id,
                    "trigger": run["trigger"],
                    "attempt": attempt,
                },
            },
            now,
        )
    bus.publish("chat.updated", {"chat_id": chat_id})
    return chat_id


def parent(workflow_id: str) -> str | None:
    row = db.one(
        "SELECT c.id AS chat_id FROM workflow_run_chats w JOIN runs r ON r.id=w.run_id "
        "JOIN chats c ON c.id=w.chat_id AND c.owner_user_id IS r.owner_user_id WHERE r.workflow_id=?",
        (workflow_id,),
    )
    return str(row["chat_id"]) if row else None


def card(
    workflow_id: str, value: CallCard, *, turn_id: str | None = None, repair_id: str | None = None
) -> None:
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT r.id,r.workflow,c.id AS parent_id,w.attempt,c.owner_user_id FROM runs r "
            "JOIN workflow_run_chats w ON w.run_id=r.id JOIN chats c ON c.id=w.chat_id "
            "AND c.owner_user_id IS r.owner_user_id LEFT JOIN run_deliveries d ON d.run_id=r.id "
            "WHERE r.workflow_id=? AND coalesce(d.state, '') != 'skipped'",
            (workflow_id,),
        ).fetchone()
        if not row:
            return
        child = value["chat_id"]
        if child:
            linked = conn.execute(
                "UPDATE chats SET delegated_parent_chat_id=? WHERE id=? AND id!=? "
                "AND owner_user_id IS ? AND (delegated_parent_chat_id IS NULL OR delegated_parent_chat_id=?)",
                (row["parent_id"], child, row["parent_id"], row["owner_user_id"], row["parent_id"]),
            ).rowcount
            if not linked:
                value = {**value, "chat_id": None}
                turn_id = None
        _event(
            conn,
            row["id"],
            row["parent_id"],
            value["id"],
            "",
            {
                "workflow_call": {**value, "turn_id": turn_id, "repair_id": repair_id},
                "origin": {
                    "kind": "workflow",
                    "relation": "activity",
                    "workflow": row["workflow"],
                    "workflow_id": workflow_id,
                    "attempt": row["attempt"],
                },
            },
            time.time(),
        )
    bus.publish("chat.updated", {"chat_id": row["parent_id"]})


def progress(workflow_id: str, temporal_run_id: str, markdown: str) -> None:
    """Store one bounded, replaceable draft per attempt; never add it to agent context."""
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT r.id,r.workflow,r.trigger,w.attempt,c.id AS chat_id FROM runs r "
            "JOIN workflow_run_chats w ON w.run_id=r.id JOIN chats c ON c.id=w.chat_id "
            "AND c.owner_user_id IS r.owner_user_id "
            "WHERE r.workflow_id=? AND r.run_id=? AND r.status='running'",
            (workflow_id, temporal_run_id),
        ).fetchone()
        if not row:
            return
        _event(
            conn,
            row["id"],
            row["chat_id"],
            "progress",
            markdown,
            {
                "origin": {
                    "kind": "workflow",
                    "relation": "progress",
                    "workflow": row["workflow"],
                    "workflow_id": workflow_id,
                    "trigger": row["trigger"],
                    "attempt": row["attempt"],
                }
            },
            time.time(),
        )


def clear_progress(conn: sqlite3.Connection, run_id: str) -> None:
    conn.execute("DELETE FROM messages WHERE id=?", (_event_id(run_id, "progress"),))


def status_changed(workflow_id: str) -> None:
    chat_id = parent(workflow_id)
    if chat_id:
        bus.publish("chat.updated", {"chat_id": chat_id})
    elif row := db.one(
        "SELECT r.owner_user_id FROM runs r JOIN workflow_run_chats w ON w.run_id=r.id WHERE r.workflow_id=?",
        (workflow_id,),
    ):
        if row["owner_user_id"]:
            bus.publish("chat.updated", {"user_id": row["owner_user_id"]})


def silence(conn: sqlite3.Connection, run_id: str) -> None:
    """Remove a silent run's transient activity, not any prior chat history."""
    row = conn.execute("SELECT chat_id,attempt FROM workflow_run_chats WHERE run_id=?", (run_id,)).fetchone()
    if not row:
        return
    chat_id = row["chat_id"]
    conn.execute(
        "DELETE FROM messages WHERE chat_id=? AND json_extract(meta,'$.workflow_activity')=? "
        "AND (?=1 OR json_extract(meta,'$.origin.relation')!='start')",
        (chat_id, run_id, row["attempt"]),
    )
    config = conn.execute(
        "SELECT 1 FROM workflow_run_chats WHERE chat_id=? AND created_chat=1", (chat_id,)
    ).fetchone()
    if (
        config
        and not conn.execute(
            "SELECT 1 FROM messages WHERE chat_id=? "
            "UNION ALL SELECT 1 FROM chats WHERE delegated_parent_chat_id=? "
            "UNION ALL SELECT 1 FROM workflow_run_chats w JOIN runs r ON r.id=w.run_id "
            "WHERE w.chat_id=? AND r.status='running'",
            (chat_id, chat_id, chat_id),
        ).fetchone()
    ):
        conn.execute("UPDATE workflow_settings SET chat_id=NULL WHERE chat_id=?", (chat_id,))
        conn.execute("DELETE FROM chats WHERE id=?", (chat_id,))
