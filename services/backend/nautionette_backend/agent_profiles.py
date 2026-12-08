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

from . import pi_packages, projects
from .db import db
from .runtime import runtime

CONFIG_KEYS = ("agent_set", "model", "reasoning_effort", "tools", "project_ids", "packages", "system_prompt")
SETTING_KEYS = {key: f"default_{key}" for key in CONFIG_KEYS if key not in {"packages", "system_prompt"}}

SYSTEM_WORKFLOW_HEALER_ID = "agt_system_workflow_healer"
WORKFLOW_TOOL_NAMES: tuple[str, ...] = (
    "workflows_delete_workflow",
    "workflows_list_runs",
    "workflows_list_workflows",
    "workflows_read_run",
    "workflows_read_workflow",
    "workflows_run_workflow",
    "workflows_validate_workflow",
    "workflows_write_workflow",
)
SYSTEM_WORKFLOW_HEALER_PROMPT = (
    "You are Denkzeug's built-in Workflow Self-Healer system agent.\n"
    "Your job is to diagnose failed workflow runs, identify the root cause, and repair the workflow "
    "definition using only the workflow tools.\n\n"
    "Procedure:\n"
    "1. Call workflows_read_run on the failed run ID to inspect activity errors and history; "
    "use compact=false if you need the recorded inputs and outputs.\n"
    "2. Call workflows_read_workflow to inspect the current workflow definition and manifest.\n"
    "3. Identify the root cause precisely.\n"
    "4. If the failure is fixable in the workflow definition, make a surgical fix, verify it with "
    "workflows_validate_workflow, and deploy it with workflows_write_workflow.\n"
    "5. Never delete the workflow, and do not manually call workflows_run_workflow to retry it — "
    "Denkzeug automatically retries the workflow with its original inputs once you finish.\n"
    "6. Conclude with a concise summary of the root cause and the exact change you made (or explain "
    "clearly if the failure is external and cannot be fixed in workflow code)."
)


def show_system_enabled() -> bool:
    return bool(runtime("show_system_agents"))


def is_system_agent(agent_id: str | None) -> bool:
    return agent_id == SYSTEM_WORKFLOW_HEALER_ID


def ensure_system_agents() -> None:
    """Seed built-in system agents idempotently without overwriting user edits."""
    existing = db.one("SELECT id FROM agent_profiles WHERE id = ?", (SYSTEM_WORKFLOW_HEALER_ID,))
    if existing:
        return
    now = time.time()
    config = {
        "tools": list(WORKFLOW_TOOL_NAMES),
        "project_ids": [],
        "packages": [],
        "system_prompt": SYSTEM_WORKFLOW_HEALER_PROMPT,
    }
    db.execute(
        "INSERT OR IGNORE INTO agent_profiles "
        "(id, name, description, config, image, created_at, updated_at, allowed_subagents, system) "
        "VALUES (?,?,?,?,?,?,?,?,1)",
        (
            SYSTEM_WORKFLOW_HEALER_ID,
            "Workflow Self-Healer",
            "Built-in system agent that diagnoses failed workflow runs, fixes workflow code, "
            "and prepares automatic retries.",
            json.dumps(config),
            "",
            now,
            now,
            "[]",
        ),
    )


def global_config() -> dict[str, Any]:
    return {
        **{key: runtime(setting) for key, setting in SETTING_KEYS.items()},
        "packages": [],
        "system_prompt": "",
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
            "project_ids, packages, system_prompt",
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


def _hydrate_agent(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "system": bool(row.get("system", 0)),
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


def for_chat(agent_id: Any) -> dict[str, Any]:
    agent = get_agent(agent_id) if agent_id is not None else None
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
        {**agent, "resolved": resolve(agent["config"], base)}
        for agent in list_agents(include_system=include_system)
    ]
    default_id = runtime("default_agent_id")
    selected = next((agent for agent in agents if agent["id"] == default_id), None)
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
