"""Saved-profile workflow tasks use normal durable chats, not generic activity agents.

A stable activity key reconnects to the same turn after worker/backend restarts.
Credentials, worktrees, profile snapshots and deployment draining therefore use
exactly the interactive chat pipeline. Never replay a mutating agent on retry.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any

from fastapi import HTTPException

from . import agent_profiles, provenance, workflow_chats
from .db import db
from .routers.chats import new_chat, stop_chat, submit_message
from .schemas import ChatStopRequest


def task_ids(key: str) -> tuple[str, str]:
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{64}", key):
        raise HTTPException(422, "task key must be a SHA-256 activity identity")
    digest = hashlib.sha256(f"workflow-agent:{key}".encode()).hexdigest()
    return digest[:12], f"workflow-agent-{digest}"


async def start(
    key: str,
    agent_id: str,
    prompt: str,
    *,
    validate_only: bool = False,
    source: dict[str, Any] | None = None,
    recall_turn_id: str | None = None,
) -> dict[str, Any]:
    fresh_chat_id, turn_id = task_ids(key)
    chat_id = fresh_chat_id
    if not isinstance(agent_id, str) or not agent_id:
        raise HTTPException(422, "agent_id is required")
    if agent_profiles.is_system_agent(agent_id):
        raise HTTPException(422, "System agents are only available to their built-in tasks")
    if not isinstance(prompt, str) or not prompt.strip():
        raise HTTPException(422, "prompt is required")
    if validate_only:
        selected = agent_profiles.for_chat(agent_id)
        agent_profiles.normalize({key: selected[key] for key in agent_profiles.CONFIG_KEYS})
        return {
            "ok": True,
            "validated": True,
            "agent_id": selected["agent_id"],
            "agent_name": selected["agent_name"],
            "model": selected["model"],
            "project_ids": selected["project_ids"],
        }
    if not source or not source.get("run_id") or not source.get("activity_id"):
        raise HTTPException(422, "Workflow agent calls require execution provenance from the worker")
    expected = hashlib.sha256(f"{source['run_id']}:{source['activity_id']}".encode()).hexdigest()
    if key != expected:
        raise HTTPException(409, "Activity key does not match workflow caller identity")
    origin = await provenance.workflow_call(source)
    workflow_id = source["workflow_id"]
    from . import runs

    parent_id = await runs.prepare_call_chat(origin)
    owner_run = db.one(
        "SELECT owner_user_id FROM runs WHERE workflow_id=?", ((source or {}).get("workflow_id"),)
    )
    owner_user_id = owner_run["owner_user_id"] if owner_run else None
    if recall_turn_id:
        prior = db.one(
            "SELECT c.id, m.meta FROM chat_turns t JOIN messages m ON m.id=t.user_id "
            "JOIN chats c ON c.id=t.chat_id JOIN chats p ON p.id=c.delegated_parent_chat_id "
            "WHERE t.id=? AND t.id LIKE 'workflow-agent-%' AND t.state='completed' "
            "AND c.agent_id=? AND p.id=? AND p.owner_user_id IS ? AND c.owner_user_id IS p.owner_user_id",
            (recall_turn_id, agent_id, parent_id, owner_user_id),
        )
        previous = json.loads(prior["meta"]).get("origin", {}) if prior else {}
        if not prior or previous.get("kind") != "workflow" or previous.get("workflow") != source["workflow"]:
            raise HTTPException(
                409, "Recall requires a finished task of the same agent in this workflow chat"
            )
        chat_id = prior["id"]
        origin = {**origin, "relation": "recall"}
    message = db.one("SELECT meta FROM messages WHERE id = ? AND chat_id = ?", (turn_id, chat_id))
    saved_origin = json.loads(message["meta"]).get("origin") if message else None
    if saved_origin:
        if any(
            saved_origin.get(field) != source.get(field)
            for field in ("workflow", "workflow_id", "run_id", "activity_id")
        ):
            raise HTTPException(409, "Activity key already belongs to a different workflow caller")
        if saved_origin.get("relation") != origin["relation"]:
            raise HTTPException(409, "Activity key already belongs to a different call kind")
        origin = saved_origin
    elif parent_id:
        origin["chat_id"] = parent_id
    prompt_hash = hashlib.sha256(prompt.strip().encode()).hexdigest()
    db.execute(
        "INSERT OR IGNORE INTO workflow_agent_tasks (key, chat_id, agent_id, prompt_hash) VALUES (?,?,?,?)",
        (key, chat_id, agent_id, prompt_hash),
    )
    task = db.one("SELECT * FROM workflow_agent_tasks WHERE key = ?", (key,))
    if task is None:
        raise HTTPException(500, "Workflow agent task record missing")
    if task["agent_id"] != agent_id or task["prompt_hash"] != prompt_hash or task["chat_id"] != chat_id:
        raise HTTPException(409, "Activity key already belongs to a different agent request")
    chat = db.get_chat(chat_id)
    if not chat:
        if task["admitted"] or recall_turn_id:
            raise HTTPException(410, "Task chat was deleted; refusing to replay an agent's side effects")
        try:
            chat = await new_chat(
                {"agent_id": agent_id, "timeout_exempt": True},
                chat_id=chat_id,
                owner_user_id=owner_user_id,
                source_workflow=source["workflow"],
            )
        except sqlite3.IntegrityError:
            # Concurrent retries may race while resolving model capabilities.
            chat = db.get_chat(chat_id)
            if not chat:
                raise
    db.execute("UPDATE workflow_agent_tasks SET admitted = 1 WHERE key = ?", (key,))
    existing = db.one("SELECT content FROM messages WHERE id = ? AND chat_id = ?", (turn_id, chat_id))
    if chat["agent_id"] != agent_id or (existing and existing["content"] != prompt.strip()):
        raise HTTPException(409, "Activity key already belongs to a different agent request")
    turn = db.one("SELECT state, job FROM chat_turns WHERE id = ? AND chat_id = ?", (turn_id, chat_id))
    card: workflow_chats.CallCard = {
        "id": key,
        "kind": "recall" if recall_turn_id else "agent",
        "state": "Queued",
        "name": chat.get("agent_name") or "Agent",
        "agent_id": agent_id,
        "chat_id": chat_id,
        "summary": "Continues the original agent chat." if recall_turn_id else "Runs in a linked chat.",
    }
    if parent_id:
        workflow_chats.card(workflow_id, card, turn_id=turn_id)
    if turn and (turn["job"] or turn["state"] not in {"running", "queued"}):
        return status(key)
    try:
        await submit_message(chat_id, {"text": prompt, "message_id": turn_id}, origin=origin)
    except Exception:
        if parent_id and not db.one("SELECT 1 FROM chat_turns WHERE id=?", (turn_id,)):
            workflow_chats.card(
                workflow_id,
                {**card, "state": "Failed", "summary": "The agent task could not start. See run details."},
            )
        raise
    return status(key)


async def stop(key: str) -> dict[str, Any]:
    result = status(key)
    if "ok" not in result:
        await stop_chat(result["chat_id"], ChatStopRequest(turn_id=result["turn_id"]))
    return {"ok": True}


def status(key: str) -> dict[str, Any]:
    chat_id, turn_id = task_ids(key)
    task = db.one("SELECT admitted,chat_id FROM workflow_agent_tasks WHERE key = ?", (key,))
    if task:
        chat_id = task["chat_id"]
    if task and task["admitted"] and not db.get_chat(chat_id):
        raise HTTPException(410, "Task chat was deleted; refusing to replay an agent's side effects")
    turn = db.one("SELECT state FROM chat_turns WHERE id = ? AND chat_id = ?", (turn_id, chat_id))
    if not turn:
        raise HTTPException(404, "Workflow agent task not found")
    result = {"chat_id": chat_id, "turn_id": turn_id, "state": turn["state"]}
    if turn["state"] in {"running", "queued"}:
        return result
    # Read only the final done event, not an unbounded transcript of tool calls.
    row = db.one(
        "SELECT payload FROM chat_turn_events WHERE turn_id = ? "
        "AND json_extract(payload, '$.type') = 'done' ORDER BY seq DESC LIMIT 1",
        (turn_id,),
    )
    if not row:
        return {**result, "ok": False, "error": "Agent task ended without a final result"}
    message = json.loads(row["payload"]).get("message") or {}
    meta = message.get("meta") or {}
    interrupted = meta.get("interrupted") or meta.get("stopped")
    error = meta.get("error") or ("Agent task was stopped" if interrupted else None)
    return {**result, "ok": not bool(error), "text": message.get("content", ""), "error": error}
