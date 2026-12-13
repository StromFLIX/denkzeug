"""Reusable chat configurations, separate from the container's agent set.

Missing config keys inherit the instance defaults. Explicit null means all MCP
tools or provider-default reasoning; empty lists mean no tools/projects. Chats
copy the resolved values rather than following a mutable profile at execution.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from . import pi_packages, projects
from .db import db
from .runtime import runtime
from .schemas import ToolExposurePolicy
from .system_agent_definitions import SYSTEM_AGENTS, SYSTEM_WORKFLOW_HEALER_ID, WORKFLOW_TOOL_NAMES

__all__ = ["SYSTEM_WORKFLOW_HEALER_ID", "WORKFLOW_TOOL_NAMES"]

CONFIG_KEYS = (
    "agent_set",
    "model",
    "reasoning_effort",
    "tools",
    "tool_exposure",
    "project_ids",
    "packages",
    "system_prompt",
)
SETTING_KEYS = {
    key: f"default_{key}" for key in CONFIG_KEYS if key not in {"packages", "system_prompt", "tool_exposure"}
}


def show_system_enabled() -> bool:
    return bool(runtime("show_system_agents"))


def is_system_agent(agent_id: str | None) -> bool:
    return agent_id in SYSTEM_AGENTS


def ensure_system_agents() -> None:
    """Seed built-in roles without overwriting existing profiles or colliding with their names."""
    existing = db.query("SELECT id FROM agent_profiles WHERE system = 1")
    missing = SYSTEM_AGENTS.keys() - {row["id"] for row in existing}
    if not missing:
        return
    # Reads can discover a missing built-in row, but seeding is deferred
    # while read-only (normal startup seeds these before serving requests).
    with db.optional_write() as admitted:
        if admitted:
            _seed_system_agents(missing)


def _seed_system_agents(missing: set[str]) -> None:
    with db.transaction() as conn:
        for agent_id in sorted(missing):
            if conn.execute("SELECT 1 FROM agent_profiles WHERE id = ?", (agent_id,)).fetchone():
                continue
            definition = SYSTEM_AGENTS[agent_id]
            name = definition.name
            suffix = 1
            while conn.execute("SELECT 1 FROM agent_profiles WHERE name = ?", (name,)).fetchone():
                suffix += 1
                name = f"{definition.name} (System {suffix})"
            config = {
                "tools": list(definition.tools),
                "project_ids": [],
                "packages": [],
                "system_prompt": definition.instructions,
            }
            now = time.time()
            conn.execute(
                "INSERT INTO agent_profiles "
                "(id, name, description, config, image, created_at, updated_at, allowed_subagents, system) "
                "VALUES (?,?,?,?,?,?,?,?,1)",
                (agent_id, name, definition.description, json.dumps(config), "", now, now, "[]"),
            )


def global_config() -> dict[str, Any]:
    return {
        **{key: runtime(setting) for key, setting in SETTING_KEYS.items()},
        "packages": [],
        "system_prompt": "",
        "tool_exposure": None,
    }


def resolve(config: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve only one level of inheritance; agents cannot inherit other agents."""
    base = global_config() if base is None else base
    result = {**base, **config}
    if result["model"] != base["model"] and "reasoning_effort" not in config:
        # An inherited effort belongs to the global model, not a different route.
        result["reasoning_effort"] = None
    return {key: list(value) if isinstance(value, list) else value for key, value in result.items()}


def normalize(config: Any) -> dict[str, Any]:
    """Validate explicit choices without turning empty selections into defaults."""
    if not isinstance(config, dict) or config.keys() - set(CONFIG_KEYS):
        raise HTTPException(
            422,
            "config must contain only agent_set, model, reasoning_effort, tools, "
            "tool_exposure, project_ids, packages, system_prompt",
        )
    result = dict(config)
    if "agent_set" in result:
        value = result["agent_set"]
        if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", value):
            raise HTTPException(422, "agent_set must name a container environment")
    if "model" in result:
        value = result["model"]
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            raise HTTPException(422, "model must be a non-empty model ID of at most 256 characters")
        result["model"] = value.strip()
    if "tools" in result:
        value = result["tools"]
        if value is not None:
            if (
                not isinstance(value, list)
                or len(value) > 2000
                or any(not isinstance(name, str) or not name.strip() or len(name) > 256 for name in value)
            ):
                raise HTTPException(422, "tools must be null (all tools) or a list of tool names")
            # Keep unavailable names pinned. A catalog outage must never expand access.
            result["tools"] = sorted(set(value))
    if "tool_exposure" in result and result["tool_exposure"] is not None:
        try:
            policy = ToolExposurePolicy.model_validate(result["tool_exposure"])
        except ValidationError as exc:
            raise HTTPException(422, "tool_exposure must specify direct or searchable modes") from exc
        result["tool_exposure"] = (
            policy.model_dump() if policy.default != "direct" or policy.groups or policy.tools else None
        )
    if "project_ids" in result:
        result["project_ids"] = projects.selection(result["project_ids"])
    if "packages" in result:
        result["packages"] = pi_packages.selection(result["packages"])
    if "system_prompt" in result:
        value = result["system_prompt"]
        if not isinstance(value, str) or len(value) > 32000:
            raise HTTPException(422, "system_prompt must be text of at most 32000 characters")
    return result


def same_config(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """Set-valued choices ignore order; package order and prompt whitespace matter."""
    for key in CONFIG_KEYS:
        a, b = left.get(key), right.get(key)
        if key in {"tools", "project_ids"} and isinstance(a, list) and isinstance(b, list):
            a, b = sorted(a), sorted(b)
        if a != b:
            return False
    return True


def resolve_profile(agent: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    if agent.get("model_source"):
        # The model is supplied by the triggering chat/agent, not global settings.
        base = {**(global_config() if base is None else base), "model": None, "reasoning_effort": None}
    return resolve(agent["config"], base)


def _hydrate_agent(row: dict[str, Any]) -> dict[str, Any]:
    definition = SYSTEM_AGENTS.get(row["id"])
    return {
        **row,
        "system": bool(row.get("system", 0)),
        "model_source": definition.model_source if definition else None,
        "config": json.loads(row["config"]),
        "allowed_subagents": json.loads(row["allowed_subagents"]),
    }


def list_agents(*, include_system: bool | None = None) -> list[dict[str, Any]]:
    ensure_system_agents()
    show_system = show_system_enabled() if include_system is None else include_system
    if show_system:
        rows = db.query("SELECT * FROM agent_profiles ORDER BY system ASC, name COLLATE NOCASE, id")
    else:
        rows = db.query("SELECT * FROM agent_profiles WHERE system = 0 ORDER BY name COLLATE NOCASE, id")
    return [_hydrate_agent(row) for row in rows]


def get_agent(agent_id: Any) -> dict[str, Any]:
    if not isinstance(agent_id, str) or not agent_id:
        raise HTTPException(422, "agent_id must identify a saved agent or be null for global defaults")
    if is_system_agent(agent_id):
        ensure_system_agents()
    row = db.one("SELECT * FROM agent_profiles WHERE id = ?", (agent_id,))
    if not row:
        raise HTTPException(404, "Agent not found; choose another agent or global defaults")
    return _hydrate_agent(row)


def for_chat(agent_id: Any, *, internal: bool = False) -> dict[str, Any]:
    agent = get_agent(agent_id) if agent_id is not None else None
    if agent and agent["system"] and (not internal or agent["model_source"]):
        raise HTTPException(422, "System agents are only available to their built-in tasks")
    return {
        "agent_id": agent["id"] if agent else None,
        "agent_name": agent["name"] if agent else None,
        **resolve(agent["config"] if agent else {}),
    }


def hidden_agent_ids(user_id: str) -> set[str]:
    return {
        str(row["agent_id"])
        for row in db.query("SELECT agent_id FROM hidden_agents WHERE user_id=?", (user_id,))
    }


def catalog_entries(*, include_system: bool | None = None) -> dict[str, Any]:
    base = global_config()
    agents = [
        {**agent, "resolved": resolve_profile(agent, base)}
        for agent in list_agents(include_system=include_system)
    ]
    default_id = runtime("default_agent_id")
    selected = next((agent for agent in agents if not agent["system"] and agent["id"] == default_id), None)
    return {
        "agents": agents,
        "default_agent_id": selected["id"] if selected else None,
        "global_chat_defaults": base,
        "chat_defaults": {
            "agent_id": selected["id"] if selected else None,
            "agent_name": selected["name"] if selected else None,
            **(selected["resolved"] if selected else base),
        },
    }
