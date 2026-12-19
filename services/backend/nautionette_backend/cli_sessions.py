"""Durable, engine-neutral external chat runner state. No broker or worktree access."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import HTTPException
from nautionette.ids import new_id
from pydantic import BaseModel, ConfigDict, Field

from . import access, account_streams, agent_profiles, backup_runtime
from .agent import Timeline
from .background import is_draining, spawn
from .backup_write_fence import background_writer
from .chat_titles import refine_chat_title, schedule_initial_title
from .db import db
from .events import bus
from .model_diagnostics import ModelDiagnostic, failure_text
from .runtime import runtime
from .security import Principal

LEASE_SECONDS = 20
RECOVERY_SECONDS = 90
MAX_ANSWER_CHARS = 512_000
LOCAL_TOOLS = frozenset({"read", "write", "edit", "bash", "powershell", "grep", "find", "ls"})


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Connect(Form):
    session_id: UUID
    runner_id: UUID
    agent_id: str | None = Field(default=None, max_length=128)
    resume: bool = False
    browser: bool = False
    device_name: str | None = Field(default=None, min_length=1, max_length=100)


class Prompt(Form):
    id: UUID
    text: str = Field(min_length=1, max_length=128_000)


class Event(Form):
    seq: int = Field(ge=1, le=4096)
    type: Literal["delta", "tool", "tool_done", "finish"]
    text: str = Field(default="", max_length=24_000)
    call_id: str = Field(default="", max_length=256)
    name: str = Field(default="", max_length=160)
    args: dict[Annotated[str, Field(max_length=32)], Annotated[str, Field(max_length=2000)] | int] | None = (
        Field(default=None, max_length=8)
    )
    error: bool = False
    interrupted: bool = False


class Events(Form):
    events: list[Event] = Field(min_length=1, max_length=16)


def profiles(who: Principal) -> list[dict[str, Any]]:
    return [
        a for a in agent_profiles.list_agents(include_system=False) if access.allowed("agent", a["id"], who)
    ]


def profile(who: Principal, agent_id: str | None) -> dict[str, Any]:
    if agent_id is not None:
        access.require_resource("agent", agent_id, who)
    elif who.role != "admin":
        raise HTTPException(403, "Select an agent shared with your account")
    return agent_profiles.for_chat(agent_id)


def owned_chat(chat_id: str, who: Principal) -> dict[str, Any]:
    access.require_chat(chat_id, who)
    chat = db.get_chat(chat_id)
    if chat is None:
        raise HTTPException(404, "Chat not found")
    return chat


def connect(who: Principal, body: Connect) -> tuple[str, dict[str, Any]]:
    if is_draining():
        raise HTTPException(503, "Denkzeug is restarting; reconnect shortly")
    session_id, runner_id = str(body.session_id), str(body.runner_id)
    if not who.token_id:
        raise HTTPException(403, "A CLI device key is required")
    existing = db.one(
        "SELECT chat_id FROM cli_chats WHERE device_id=? AND session_id=?", (who.token_id, session_id)
    )
    if existing:
        chat_id = str(existing["chat_id"])
        chat = owned_chat(chat_id, who)
        if body.agent_id and body.agent_id != chat.get("agent_id"):
            raise HTTPException(409, "Resume using the original agent, or start a new session")
        config = profile(who, chat.get("agent_id"))
        with db.transaction() as conn:
            changed = conn.execute(
                "UPDATE cli_chats SET runner_id=?,connected_until=?,browser_enabled=?, "
                "device_name=COALESCE(?,device_name),last_seen_at=? WHERE chat_id=? AND "
                "(runner_id=? OR (connected_until<=? AND NOT EXISTS "
                "(SELECT 1 FROM chat_turns WHERE chat_id=? AND state='running')))",
                (
                    runner_id,
                    time.time() + LEASE_SECONDS,
                    body.browser,
                    body.device_name,
                    time.time(),
                    chat_id,
                    runner_id,
                    time.time(),
                    chat_id,
                ),
            ).rowcount
        if not changed:
            raise HTTPException(409, "Another CLI process owns this chat; stop its turn before taking over")
    else:
        if body.resume:
            raise HTTPException(404, "No chat for this session and device key; use the original key")
        launch = db.one(
            "SELECT q.agent_id,q.state,q.expires_at,r.connected_until FROM cli_launches q "
            "LEFT JOIN cli_listeners r ON r.device_id=q.device_id AND r.runner_id=q.listener_id "
            "WHERE q.id=? AND q.device_id=?",
            (body.session_id.hex, who.token_id),
        )
        if launch is not None and (
            not body.browser
            or launch["state"] != "claimed"
            or launch["agent_id"] != body.agent_id
            or launch["expires_at"] <= time.time()
            or (launch["connected_until"] or 0) <= time.time()
        ):
            raise HTTPException(409, "The browser request for this CLI session is no longer active")
        agent_id = body.agent_id
        if agent_id is None and launch is None:
            candidates = profiles(who)
            default = runtime("default_agent_id")
            agent_id = next((a["id"] for a in candidates if a["id"] == default), None)
            if who.role != "admin" and agent_id is None and candidates:
                agent_id = candidates[0]["id"]
        config = profile(who, agent_id)
        selected = config.get("tools")
        chat_id = new_id("ch")
        db.create_chat(
            "New chat",
            "default",
            chat_id=chat_id,
            owner_user_id=who.user_id,
            model=config.get("model"),
            reasoning_effort=config.get("reasoning_effort"),
            agent_id=config["agent_id"],
            agent_name=config["agent_name"],
            system_prompt=config.get("system_prompt") or "",
            tools=access.member_tools(selected, who.user_id) if who.role != "admin" else selected,
            cli=(
                who.token_id,
                session_id,
                runner_id,
                time.time() + LEASE_SECONDS,
                body.browser,
                body.device_name,
            ),
        )
        bus.publish("chat.created", {"chat_id": chat_id, "title": "New chat"})
    return chat_id, config


def device(who: Principal, chat_id: str, runner_id: str, *, renew: bool = False) -> dict[str, Any]:
    if not who.token_id or not account_streams.live(who):
        raise HTTPException(401, "The CLI device key is no longer active")
    row = db.one(
        "SELECT r.runner_id,r.connected_until,c.agent_id FROM cli_chats r JOIN chats c ON c.id=r.chat_id "
        "WHERE c.id=? AND c.owner_user_id=? AND r.device_id=?",
        (chat_id, who.user_id, who.token_id),
    )
    if not row:
        raise HTTPException(404, "CLI chat not found")
    if row["runner_id"] != runner_id:
        raise HTTPException(409, "This process no longer owns the CLI chat")
    config = profile(who, row["agent_id"])
    if renew:
        renewed = db.execute(
            "UPDATE cli_chats SET connected_until=?,last_seen_at=? WHERE chat_id=? AND runner_id=?",
            (time.time() + LEASE_SECONDS, time.time(), chat_id, runner_id),
        ).rowcount
        if not renewed:
            raise HTTPException(409, "This process no longer owns the CLI chat")
    elif row["connected_until"] <= time.time():
        raise HTTPException(409, "Reconnect the CLI first")
    return config


def key_inactive(turn_id: str, *, conn: sqlite3.Connection | None = None) -> bool:
    """Revalidate the originating key even inside hosted delegated operations."""
    sql = (
        "SELECT 1 FROM cli_turns ct JOIN chat_turns t ON t.id=ct.turn_id "
        "JOIN cli_chats c ON c.chat_id=t.chat_id LEFT JOIN api_keys k ON k.id=c.device_id "
        "WHERE ct.turn_id IN (?,(SELECT root_turn_id FROM agent_calls WHERE child_turn_id=?)) "
        "AND (k.id IS NULL OR k.revoked_at IS NOT NULL OR k.expires_at<=?)"
    )
    params = (turn_id, turn_id, time.time())
    return (conn.execute(sql, params).fetchone() if conn is not None else db.one(sql, params)) is not None


def active(who: Principal, chat_id: str, runner_id: str, turn_id: str) -> dict[str, Any]:
    config = device(who, chat_id, runner_id)
    if not db.one(
        "SELECT 1 FROM cli_turns r JOIN chat_turns t ON t.id=r.turn_id "
        "WHERE t.id=? AND t.chat_id=? AND r.runner_id=? AND t.state='running' AND t.stop_requested=0",
        (turn_id, chat_id, runner_id),
    ):
        raise HTTPException(409, "There is no active CLI turn, or it was stopped")
    return config


def accept(
    chat_id: str, text: str, turn_id: str, runner_id: str | None, config: dict[str, Any]
) -> dict[str, Any]:
    backup_runtime.require_open()
    if is_draining():
        raise HTTPException(503, "Denkzeug is restarting; retry shortly")
    text = text.strip()
    if not text or len(text) > 128_000:
        raise HTTPException(422, "Enter a text prompt of 1–128000 characters")
    job = {key: config.get(key) for key in ("agent_id", "agent_name", "model", "tools")}
    who = access.principal()
    if who and who.role != "admin":
        job["tools"] = access.member_tools(job["tools"], who.user_id)
    try:
        message, created = db.accept_chat_message(chat_id, text, turn_id, cli_job=job, cli_runner=runner_id)
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(409, "This CLI chat is busy, or the message ID is already in use") from exc
    if created:
        schedule_initial_title(chat_id, turn_id, text, job["model"] or runtime("default_model"))
        db.record_chat_progress(
            turn_id, {"type": "started", "source": "cli"}, [], "Waiting for CLI" if runner_id is None else ""
        )
        bus.publish("chat.message", {"chat_id": chat_id})
    return {"message": message, "turn_id": turn_id, "created": created}


def browser_prompt(chat_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    info = db.one(
        "SELECT r.connected_until, r.browser_enabled, k.revoked_at, k.expires_at FROM cli_chats r "
        "JOIN api_keys k ON k.id=r.device_id "
        "JOIN chats c ON c.id=r.chat_id AND c.owner_user_id=k.owner_user_id "
        "WHERE r.chat_id=?",
        (chat_id,),
    )
    if (
        not info
        or info["connected_until"] <= time.time()
        or info["revoked_at"] is not None
        or (info["expires_at"] and info["expires_at"] <= time.time())
    ):
        raise HTTPException(409, "The CLI is offline. Reconnect it or continue in a hosted branch")
    if not info["browser_enabled"]:
        raise HTTPException(409, "This terminal did not enable browser prompts")
    who = access.principal()
    if not who or not who.session_id or who.token_id or who.service:
        raise HTTPException(403, "Only a signed-in chat owner may send a prompt to a CLI")
    if payload.get("attachment_ids") or payload.get("project_ids"):
        raise HTTPException(422, "CLI chats accept browser text only; open files from the terminal")
    text = payload.get("text")
    turn_id = payload.get("message_id") or new_id("trn", 32)
    if (
        not isinstance(text, str)
        or not isinstance(turn_id, str)
        or not 1 <= len(turn_id) <= 128
        or not all(c.isascii() and (c.isalnum() or c in "-_") for c in turn_id)
    ):
        raise HTTPException(422, "Invalid CLI prompt")
    chat = owned_chat(chat_id, who)
    return accept(chat_id, text, turn_id, None, profile(who, chat.get("agent_id")))


def poll(chat_id: str, runner_id: str, *, idle: bool) -> dict[str, Any]:
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT t.id, t.stop_requested, m.content, r.runner_id, r.browser_prompt FROM chat_turns t "
            "JOIN cli_turns r ON r.turn_id=t.id JOIN messages m ON m.id=t.user_id "
            "WHERE t.chat_id=? AND t.state='running'",
            (chat_id,),
        ).fetchone()
        if row is None:
            return {}
        if idle and row["runner_id"] == runner_id and (row["stop_requested"] or not row["browser_prompt"]):
            # A local admission response may be lost; an idle process may reconcile
            # that turn without executing it. Never replay a local prompt from SQL.
            return {"unstarted": row["id"]}
        if row["stop_requested"]:
            return {"stop": row["id"]} if row["runner_id"] == runner_id else {}
        if idle and row["browser_prompt"] and row["runner_id"] in (None, runner_id):
            if backup_runtime.blocked() and row["runner_id"] is None:
                return {}
            # Same runner can fetch again after a lost response. An active/unsynced
            # client never requests an idle prompt; new processes cannot take over.
            conn.execute("UPDATE cli_turns SET runner_id=? WHERE turn_id=?", (runner_id, row["id"]))
            return {"prompt": {"turn_id": row["id"], "text": row["content"]}}
        return {}


def timeline(turn_id: str) -> Timeline:
    story = Timeline()
    row = db.one("SELECT steps FROM chat_turns WHERE id=?", (turn_id,))
    story.steps = json.loads(row["steps"]) if row else []
    return story


def finish(
    turn_id: str,
    *,
    seq: int | None = None,
    interrupted: bool = False,
    error: bool = False,
    disconnected: bool = False,
) -> None:
    story = timeline(turn_id)
    story.stop_tools()
    diagnostic = None
    if error and not (interrupted or disconnected):
        # A later successful model response invalidates any earlier failure in
        # the same turn (e.g. if Pi retried before sending its final event).
        row = db.one(
            "SELECT payload FROM chat_turn_events WHERE turn_id=? "
            "AND json_extract(payload, '$.source')='cli-model' "
            "AND json_extract(payload, '$.type') IN ('model_diagnostic', 'usage') ORDER BY seq DESC LIMIT 1",
            (turn_id,),
        )
        if row:
            diagnostic = cast("ModelDiagnostic | None", json.loads(row["payload"]).get("model_diagnostic"))
        if diagnostic is not None:
            diagnostic["tools_started"] = diagnostic["tools_started"] or bool(story.tools)
    failure = (
        "The CLI disconnected before completion was confirmed. No commands were replayed."
        if disconnected
        else "Stopped before the CLI turn completed."
        if interrupted
        else failure_text(diagnostic)
        if diagnostic is not None
        else "The CLI reported a failed turn."
        if error
        else None
    )
    db.finish_chat_turn(
        turn_id,
        story.text or failure or "(no answer)",
        {
            "steps": story.steps,
            "tools": story.tools,
            "chat_activity": True,
            "error": failure,
            "interrupted": interrupted,
            **({"model_diagnostic": diagnostic} if diagnostic is not None else {}),
        },
        cli_sequence=seq,
    )


def ingest(chat_id: str, runner_id: str, turn_id: str, body: Events) -> int:
    row = db.one(
        "SELECT r.last_seq,t.state,t.stop_requested,json_extract(t.job, '$.model') AS model "
        "FROM cli_turns r JOIN chat_turns t ON t.id=r.turn_id "
        "WHERE r.turn_id=? AND t.chat_id=? AND r.runner_id=?",
        (turn_id, chat_id, runner_id),
    )
    if not row:
        raise HTTPException(404, "CLI turn not found")
    ack = int(row["last_seq"])
    story = timeline(turn_id)
    remaining = MAX_ANSWER_CHARS - sum(len(step["text"]) for step in story.steps if step["kind"] == "text")
    for item in body.events:
        if item.seq <= ack:
            continue
        if item.seq != ack + 1 or row["state"] != "running":
            raise HTTPException(409, "CLI event sequence is out of sync")
        if item.type == "finish":
            interrupted = item.interrupted or bool(row["stop_requested"])
            finish(turn_id, seq=item.seq, interrupted=interrupted, error=item.error)
            ok = not (item.error or interrupted)
            bus.publish("chat.answered", {"chat_id": chat_id, "ok": ok})
            if ok:
                spawn(
                    refine_chat_title(chat_id, row["model"] or runtime("default_model")),
                    name=f"chat-title-refine-{chat_id}",
                    backup_work=True,
                )
            return item.seq
        event: dict[str, Any] = {"type": item.type, "source": "cli"}
        if item.type == "delta":
            text = item.text[: max(0, remaining)]
            remaining -= len(text)
            story.add_text(text)
            event["text"] = text
        elif item.name in LOCAL_TOOLS and item.call_id:
            event.update(id=f"local:{item.call_id}", name=item.name)
            if item.type == "tool":
                if item.args:
                    event["args"] = item.args
                story.start_tool(event)
            else:
                event.update(error=item.error, result=item.text)
                story.finish_tool(event)
        else:
            raise HTTPException(422, "Only known local tool events may be reported by the CLI")
        if not db.record_chat_progress(turn_id, event, story.steps, "", cli_sequence=item.seq):
            raise HTTPException(409, "CLI turn advanced; retry from its last acknowledged event")
        ack = item.seq
    return ack


def stopped(chat_id: str, turn_id: str) -> None:
    row = db.one(
        "SELECT r.runner_id, c.connected_until FROM cli_turns r JOIN chat_turns t ON t.id=r.turn_id "
        "JOIN cli_chats c ON c.chat_id=t.chat_id WHERE t.chat_id=? AND t.id=?",
        (chat_id, turn_id),
    )
    if row and (row["runner_id"] is None or row["connected_until"] <= time.time() or key_inactive(turn_id)):
        finish(turn_id, interrupted=True)
        bus.publish("chat.answered", {"chat_id": chat_id, "ok": False})


def disconnect(chat_id: str, runner_id: str) -> None:
    db.execute(
        "UPDATE cli_chats SET connected_until=0,last_seen_at=? WHERE chat_id=? AND runner_id=?",
        (time.time(), chat_id, runner_id),
    )
    interrupted = db.one("SELECT id FROM chat_turns WHERE chat_id=? AND state='running'", (chat_id,))
    if interrupted:
        finish(interrupted["id"], interrupted=True, disconnected=True)
        bus.publish("chat.answered", {"chat_id": chat_id, "ok": False})


@background_writer
async def _reap_once() -> None:
    now = time.time()
    for row in db.query(
        "SELECT t.id,t.chat_id FROM chat_turns t JOIN cli_chats c ON c.chat_id=t.chat_id "
        "LEFT JOIN api_keys k ON k.id=c.device_id WHERE t.state='running' AND "
        "(c.connected_until<=? OR k.id IS NULL OR k.revoked_at IS NOT NULL OR k.expires_at<=?)",
        (now - RECOVERY_SECONDS, now),
    ):
        finish(row["id"], interrupted=True, disconnected=True)
        bus.publish("chat.answered", {"chat_id": row["chat_id"], "ok": False})


async def reap() -> None:
    while True:
        await asyncio.sleep(5)
        await _reap_once()
