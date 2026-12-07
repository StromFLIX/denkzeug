"""First-party Temporal workflows owned by Denkzeug itself.

System workflows run on the `.system` task queue, are hidden from Workflows and
All runs unless enabled in Settings, and keep strict per-owner data boundaries.
"""

from __future__ import annotations

import contextlib
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from . import access, dream_temporal, dream_workflow, dreams
from .clients import temporal
from .db import db
from .runtime import runtime
from .workflow_graph import definition_graph
from .workflow_inputs import validate_inputs

_DREAM_SOURCE_PATH = Path(__file__).with_name("dream_temporal.py")

_DREAM_MANIFEST: dict[str, Any] = {
    "name": dream_temporal.WORKFLOW,
    "title": "Agent dreaming",
    "description": "Nightly private reflection that updates an agent’s Dreams.md from recent chats.",
    "timeout_minutes": 15,
    "inputs": {
        "type": "object",
        "required": ["agent_id"],
        "properties": {
            "agent_id": {
                "type": "string",
                "title": "Agent",
                "description": "Saved agent you own whose Dreams.md should be refreshed.",
                "x_resource": {"kind": "agent"},
            }
        },
        "additionalProperties": False,
    },
}

_REGISTRY: dict[str, dict[str, Any]] = {
    dream_temporal.WORKFLOW: {
        "name": dream_temporal.WORKFLOW,
        "title": "Agent dreaming",
        "description": "Nightly private reflection that updates an agent’s Dreams.md from recent chats.",
        "manifest": _DREAM_MANIFEST,
        "source_path": _DREAM_SOURCE_PATH,
    }
}


def is_system(name: str) -> bool:
    return name in _REGISTRY


def names() -> frozenset[str]:
    return frozenset(_REGISTRY)


def show_enabled() -> bool:
    return bool(runtime("show_system_workflows"))


def _require_admin_user() -> str:
    who = access.principal()
    if who is None or who.service or who.role != "admin":
        raise HTTPException(404, "Workflow not found")
    return who.user_id


async def _dream_schedules(owner_user_id: str) -> tuple[list[dict[str, Any]], str]:
    rows = dreams.owned_schedules(owner_user_id)
    if not rows:
        return [], "available"
    status = "available"
    client = None
    try:
        client = await temporal.client()
    except Exception:  # noqa: BLE001 - show configured schedules even if Temporal is unreachable
        status = "unavailable"
    out: list[dict[str, Any]] = []
    for row in rows:
        schedule_id = dream_temporal.SCHEDULE_PREFIX + row["agent_id"]
        next_run = None
        paused = False
        if client is not None:
            with contextlib.suppress(Exception):
                desc = await client.get_schedule_handle(schedule_id).describe(
                    rpc_timeout=timedelta(seconds=5)
                )
                paused = bool(desc.schedule.state.paused)
                if desc.info.next_action_times:
                    next_run = desc.info.next_action_times[0].isoformat()
        out.append(
            {
                "id": schedule_id,
                "workflow": dream_temporal.WORKFLOW,
                "description": f"{row['agent_name']} · Every day at {row['at']}",
                "frequency": "daily",
                "at": row["at"],
                "timezone": row["timezone"],
                "paused": paused,
                "next_run": next_run,
                "input": {"agent_id": row["agent_id"]},
                "managed_by": "agent_dream",
            }
        )
    return out, status


async def list_workflows() -> list[dict[str, Any]]:
    who = access.principal()
    if who is None or who.service or who.role != "admin":
        return []
    schedules, _ = await _dream_schedules(who.user_id)
    out: list[dict[str, Any]] = []
    for entry in _REGISTRY.values():
        wf_schedules = schedules if entry["name"] == dream_temporal.WORKFLOW else []
        out.append(
            {
                "name": entry["name"],
                "title": entry["title"],
                "description": entry["description"],
                "system": True,
                "task_queue": dream_workflow.task_queue(),
                "manifest": entry["manifest"],
                "schedules": wf_schedules,
                "schedule": wf_schedules[0] if len(wf_schedules) == 1 else None,
                "settings": {"name": entry["name"], "disabled": False, "chat_mode": "same"},
            }
        )
    return out


async def get_workflow(name: str, *, compact: bool = False) -> dict[str, Any]:
    owner = _require_admin_user()
    entry = _REGISTRY.get(name)
    if entry is None:
        raise HTTPException(404, "Workflow not found")
    code = entry["source_path"].read_text(encoding="utf-8")
    schedules, schedule_status = (
        await _dream_schedules(owner) if name == dream_temporal.WORKFLOW else ([], "available")
    )
    return {
        "name": entry["name"],
        "title": entry["title"],
        "description": entry["description"],
        "system": True,
        "task_queue": dream_workflow.task_queue(),
        "manifest": entry["manifest"],
        "code": code,
        "graph": None if compact else definition_graph(code, name),
        "runs": [] if compact else db.list_runs(name, limit=25, owner_user_id=owner),
        "settings": {"name": entry["name"], "disabled": False, "chat_mode": "same"},
        "schedules": schedules,
        "schedule": schedules[0] if len(schedules) == 1 else None,
        "schedule_status": schedule_status,
    }


def input_options(
    name: str, field: str, query: str, selected: str, offset: int, limit: int
) -> dict[str, Any]:
    owner = _require_admin_user()
    if name != dream_temporal.WORKFLOW or field != "/agent_id":
        raise HTTPException(400, "This input is not a supported resource field")
    needle = query.casefold()
    rows = db.query(
        "SELECT a.id, a.name, a.description FROM agent_profiles a "
        "JOIN access_resources r ON r.kind='agent' AND r.resource_id=a.id "
        "WHERE r.owner_user_id=? AND (?='' OR instr(lower(a.name), ?)>0 OR instr(lower(a.description), ?)>0) "
        "ORDER BY a.name COLLATE NOCASE LIMIT ? OFFSET ?",
        (owner, needle, needle, needle, limit + 1, offset),
    )
    items = [
        {"value": row["id"], "label": row["name"], "detail": row["description"] or ""} for row in rows[:limit]
    ]
    exact = None
    if selected:
        found = db.one(
            "SELECT a.id, a.name, a.description FROM agent_profiles a "
            "JOIN access_resources r ON r.kind='agent' AND r.resource_id=a.id "
            "WHERE r.owner_user_id=? AND a.id=?",
            (owner, selected),
        )
        if found:
            exact = {"value": found["id"], "label": found["name"], "detail": found["description"] or ""}
    return {"items": items, "has_more": len(rows) > limit, "selected": exact}


async def start(name: str, payload: dict[str, Any], trigger: str) -> dict[str, Any]:
    _require_admin_user()
    entry = _REGISTRY.get(name)
    if entry is None:
        raise HTTPException(404, "Workflow not found")
    validate_inputs(name, entry["manifest"].get("inputs"), payload)
    if name == dream_temporal.WORKFLOW:
        return await dream_workflow.start_manual(payload["agent_id"])
    raise HTTPException(404, "Workflow not found")
