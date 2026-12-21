"""Durable, engine-neutral external chat runner state. No broker or worktree access."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from typing import Annotated, Any, Literal, cast
from uuid import UUID, uuid4

from fastapi import HTTPException
from nautionette.ids import CHAT_ID_PATTERN, new_id
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import access, account_streams, agent_profiles, backup_runtime, chat_attachments, cli_preferences
from .agent import Timeline
from .background import is_draining, spawn
from .backup_write_fence import background_writer
from .chat_titles import refine_chat_title, schedule_initial_title
from .db import db
from .events import bus
from .model_diagnostics import ModelDiagnostic, failure_text
from .runtime import runtime
from .schemas import ChatCliRuntime, CliEffort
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


ChatReference = Annotated[str, Field(pattern=CHAT_ID_PATTERN)]


class SessionReference(Form):
    session_id: UUID


class Prompt(Form):
    id: UUID
    text: str = Field(min_length=1, max_length=128_000)


class Selection(Form):
    model: str = Field(min_length=1, max_length=256)
    reasoning: CliEffort


class SelectionResult(Form):
    id: UUID
    applied: bool


class Heartbeat(Form):
    settings: ChatCliRuntime | None = None
    selection_result: SelectionResult | None = None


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


def session_reference(who: Principal, chat_id: str) -> SessionReference:
    # Older local installs don't record a chat ID. Resolve it without acquiring
    # a runner lease, and only for the original credential and chat owner.
    if not who.token_id:
        raise HTTPException(403, "A CLI device key is required")
    cli_preferences.require_enabled(who.user_id)
    row = db.one(
        "SELECT cli_chats.session_id FROM cli_chats JOIN chats ON chats.id=cli_chats.chat_id "
        "WHERE cli_chats.chat_id=? AND cli_chats.device_id=? AND chats.owner_user_id=?",
        (chat_id, who.token_id, who.user_id),
    )
    if row is None:
        raise HTTPException(404, "No CLI session for this chat and device key")
    return SessionReference(session_id=UUID(row["session_id"]))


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
            cli_preferences.require_enabled(who.user_id, conn)
            changed = conn.execute(
                "UPDATE cli_chats SET runner_id=?,connected_until=?,browser_enabled=?, "
                "device_name=COALESCE(device_name,?),last_seen_at=?,browser_selection=NULL "
                "WHERE chat_id=? AND "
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
            preferred = cli_preferences.get(who.user_id).default_agent_id
            by_id = {a["id"] for a in candidates}
            agent_id = preferred if preferred in by_id else runtime("default_agent_id")
            if agent_id not in by_id:
                agent_id = None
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
    cli_preferences.require_enabled(who.user_id)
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
            "UPDATE cli_chats SET connected_until=?,last_seen_at=? WHERE chat_id=? AND runner_id=? "
            "AND NOT EXISTS (SELECT 1 FROM cli_preferences WHERE user_id=? AND enabled=0)",
            (time.time() + LEASE_SECONDS, time.time(), chat_id, runner_id, who.user_id),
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
        "AND (k.id IS NULL OR k.revoked_at IS NOT NULL OR k.expires_at<=? "
        "OR EXISTS (SELECT 1 FROM cli_preferences p WHERE p.user_id=k.owner_user_id AND p.enabled=0))"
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
    chat_id: str,
    text: str,
    turn_id: str,
    runner_id: str | None,
    config: dict[str, Any],
    *,
    attachments: list[str] | None = None,
    browser_runner: str | None = None,
) -> dict[str, Any]:
    backup_runtime.require_open()
    if is_draining():
        raise HTTPException(503, "Denkzeug is restarting; retry shortly")
    text = text.strip()
    if (not text and not attachments) or len(text) > 128_000:
        raise HTTPException(422, "Enter a prompt of up to 128000 characters or attach an image")
    job = {key: config.get(key) for key in ("agent_id", "agent_name", "model", "tools")}
    who = access.principal()
    if who and who.role != "admin":
        job["tools"] = access.member_tools(job["tools"], who.user_id)
    try:
        message, created = db.accept_chat_message(
            chat_id,
            text,
            turn_id,
            attachment_ids=attachments,
            cli_job=job,
            cli_runner=runner_id,
            cli_browser_runner=browser_runner,
        )
    except (ValueError, sqlite3.IntegrityError) as exc:
        raise HTTPException(
            409, "The CLI is busy or unavailable, or the message ID is already in use"
        ) from exc
    if created:
        schedule_initial_title(chat_id, turn_id, text or "Image", job["model"] or runtime("default_model"))
        db.record_chat_progress(
            turn_id, {"type": "started", "source": "cli"}, [], "Waiting for CLI" if runner_id is None else ""
        )
        bus.publish("chat.message", {"chat_id": chat_id})
    return {"message": message, "turn_id": turn_id, "created": created}


def browser_connection(chat_id: str) -> tuple[Principal, dict[str, Any]]:
    who = access.principal()
    if not who or not who.session_id or who.token_id or who.service:
        raise HTTPException(403, "Only a signed-in chat owner may control a CLI")
    access.require_chat(chat_id, who)
    cli_preferences.require_enabled(who.user_id)
    info = db.one(
        "SELECT r.runner_id, r.connected_until, r.browser_enabled, r.runtime_config, "
        "k.revoked_at, k.expires_at FROM cli_chats r "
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
    return who, info


def current_settings(info: dict[str, Any]) -> ChatCliRuntime | None:
    report = json.loads(info["runtime_config"] or "{}")
    if report.get("runner_id") != info["runner_id"]:
        return None
    return ChatCliRuntime.model_validate(report["settings"])


def select_settings(chat_id: str, payload: object) -> None:
    backup_runtime.require_open()
    try:
        selection = Selection.model_validate(payload)
    except ValidationError as exc:
        raise HTTPException(422, "Select a CLI model and reasoning level") from exc
    _, info = browser_connection(chat_id)
    settings = current_settings(info)
    if not settings:
        raise HTTPException(409, "Update and reconnect the CLI to change settings from the browser")
    model = next((model for model in settings.models if model.id == selection.model), None)
    if model is None or selection.reasoning not in model.efforts:
        raise HTTPException(422, "That model or reasoning level is not available on this CLI")
    request = json.dumps({**selection.model_dump(), "id": str(uuid4())})
    changed = db.execute(
        "UPDATE cli_chats SET browser_selection=? WHERE chat_id=? AND runner_id=? "
        "AND connected_until>? AND browser_enabled=1 "
        "AND (browser_selection IS NULL OR json_extract(browser_selection, '$.failed')=1) "
        "AND NOT EXISTS (SELECT 1 FROM chat_turns WHERE chat_id=? AND state='running')",
        (request, chat_id, info["runner_id"], time.time(), chat_id),
    ).rowcount
    if not changed:
        raise HTTPException(409, "Wait for the CLI to finish its current turn or settings change")


def browser_prompt(chat_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    who, info = browser_connection(chat_id)
    if payload.get("project_ids"):
        raise HTTPException(422, "Hosted projects are not mounted on the CLI")
    attachments = chat_attachments.attachment_ids(payload.get("attachment_ids", []))
    if attachments:
        settings = current_settings(info)
        if not settings or not any(model.id == settings.model and model.images for model in settings.models):
            raise HTTPException(422, "Images require an updated CLI using an image-capable model")
        for image_id in attachments:
            attachment = db.one(
                "SELECT mime_type FROM chat_images WHERE id=? AND chat_id=?", (image_id, chat_id)
            )
            if not attachment or not chat_attachments.is_image(attachment):
                raise HTTPException(422, "Only images uploaded to this chat can be sent to the CLI")
    text = payload.get("text", "")
    turn_id = payload.get("message_id") or new_id("trn", 32)
    if (
        not isinstance(text, str)
        or not isinstance(turn_id, str)
        or not 1 <= len(turn_id) <= 128
        or not all(c.isascii() and (c.isalnum() or c in "-_") for c in turn_id)
    ):
        raise HTTPException(422, "Invalid CLI prompt")
    chat = owned_chat(chat_id, who)
    return accept(
        chat_id,
        text,
        turn_id,
        None,
        profile(who, chat.get("agent_id")),
        attachments=attachments,
        browser_runner=info["runner_id"],
    )


def poll(chat_id: str, runner_id: str, *, idle: bool, heartbeat: Heartbeat | None = None) -> dict[str, Any]:
    with db.transaction() as conn:
        runner = conn.execute(
            "SELECT r.runtime_config, r.browser_enabled, r.browser_selection FROM cli_chats r "
            "JOIN api_keys k ON k.id=r.device_id WHERE r.chat_id=? AND r.runner_id=? "
            "AND NOT EXISTS (SELECT 1 FROM cli_preferences WHERE user_id=k.owner_user_id AND enabled=0)",
            (chat_id, runner_id),
        ).fetchone()
        if not runner:
            raise HTTPException(409, "This process no longer owns the CLI chat")
        selection = json.loads(runner["browser_selection"] or "{}")
        if heartbeat:
            if heartbeat.settings is not None:
                report = json.dumps({"runner_id": runner_id, "settings": heartbeat.settings.model_dump()})
                if report != runner["runtime_config"]:
                    conn.execute("UPDATE cli_chats SET runtime_config=? WHERE chat_id=?", (report, chat_id))
            result = heartbeat.selection_result
            if result and selection.get("id") == str(result.id) and not selection.get("failed"):
                selection = {} if result.applied else {**selection, "failed": True}
                conn.execute(
                    "UPDATE cli_chats SET browser_selection=? WHERE chat_id=?",
                    (json.dumps(selection) if selection else None, chat_id),
                )
        row = conn.execute(
            "SELECT t.id, t.stop_requested, m.content, m.meta, r.runner_id, r.browser_prompt "
            "FROM chat_turns t "
            "JOIN cli_turns r ON r.turn_id=t.id JOIN messages m ON m.id=t.user_id "
            "WHERE t.chat_id=? AND t.state='running'",
            (chat_id,),
        ).fetchone()
        if row is None:
            if heartbeat and idle and runner["browser_enabled"] and selection and not selection.get("failed"):
                return {"selection": selection}
            return {}
        if idle and row["runner_id"] == runner_id and (row["stop_requested"] or not row["browser_prompt"]):
            # A local admission response may be lost; an idle process may reconcile
            # that turn without executing it. Never replay a local prompt from SQL.
            return {"unstarted": row["id"]}
        if row["stop_requested"]:
            return {"stop": row["id"]} if row["runner_id"] == runner_id else {}
        if (
            idle
            and runner["browser_enabled"]
            and row["browser_prompt"]
            and row["runner_id"] in (None, runner_id)
        ):
            if backup_runtime.blocked() and row["runner_id"] is None:
                return {}
            # Same runner can fetch again after a lost response. An active/unsynced
            # client never requests an idle prompt; new processes cannot take over.
            attachments = json.loads(row["meta"]).get("attachments", [])
            if attachments and heartbeat is None:
                return {}  # Never silently strip images for legacy clients.
            conn.execute("UPDATE cli_turns SET runner_id=? WHERE turn_id=?", (runner_id, row["id"]))
            prompt: dict[str, Any] = {"turn_id": row["id"], "text": row["content"]}
        else:
            return {}
    if attachments:
        try:
            prompt["images"] = chat_attachments.load_attachments(chat_id, attachments)["images"]
        except ValueError:
            finish(prompt["turn_id"], error=True)
            return {}
    return {"prompt": prompt}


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
        "(c.connected_until<=? OR k.id IS NULL OR k.revoked_at IS NOT NULL OR k.expires_at<=? "
        "OR EXISTS (SELECT 1 FROM cli_preferences p WHERE p.user_id=k.owner_user_id AND p.enabled=0))",
        (now - RECOVERY_SECONDS, now),
    ):
        finish(row["id"], interrupted=True, disconnected=True)
        bus.publish("chat.answered", {"chat_id": row["chat_id"], "ok": False})


async def reap() -> None:
    while True:
        await asyncio.sleep(5)
        await _reap_once()
