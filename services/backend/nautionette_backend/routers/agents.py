"""Saved agents: named, inheritable configurations for new or explicitly switched chats."""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from nautionette.ids import new_id

from .. import access, agent_images, agent_profiles, catalog, dream_workflow, dreams
from ..db import db
from ..events import bus
from ..reasoning import validate_effort
from ..runtime import forget_catalog
from ..schemas import (
    AgentConfigPayload,
    AgentProfileResponse,
    AgentsListResponse,
    AgentSummary,
    AgentVisibilityUpdate,
    CompactAgentsListResponse,
    OkResponse,
)
from ..security import Principal, require_user
from ..system_agent_definitions import SYSTEM_AGENTS

router = APIRouter(dependencies=[Depends(require_user)])


def _changed(agent_id: str) -> None:
    forget_catalog()
    bus.publish("agent.profile.changed", {"agent_id": agent_id})


def _result(agent: dict[str, Any]) -> AgentProfileResponse:
    return AgentProfileResponse.model_validate({**agent, "resolved": agent_profiles.resolve_profile(agent)})


async def _validated(payload: dict[str, Any], current: dict[str, Any] | None = None) -> dict[str, Any]:
    if payload.keys() - {"name", "description", "config", "image", "allowed_subagents", "chat_list_name"}:
        raise HTTPException(422, "Unsupported agent profile fields")
    values = {**(current or {"description": "", "config": {}, "image": ""}), **payload}
    name = values.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80:
        raise HTTPException(422, "Agent name must contain 1–80 characters")
    if name.strip().casefold() in {"global defaults", "all"}:
        raise HTTPException(422, "All and Global defaults are reserved names")
    description = values["description"]
    if not isinstance(description, str) or len(description) > 500:
        raise HTTPException(422, "Agent description must be at most 500 characters")
    config = values["config"]
    if current is None or "config" in payload:
        config = agent_profiles.normalize(config)
        definition = SYSTEM_AGENTS.get(current["id"]) if current else None
        if definition:
            if config.get("tool_exposure") is not None:
                raise HTTPException(422, "System agents use direct tool exposure")
            tools = config.setdefault("tools", list(definition.tools))
            if tools is None or not set(tools).issubset(definition.tools):
                raise HTTPException(422, "System agents cannot use tools outside their built-in allowlist")
            if config.get("project_ids") or config.get("packages"):
                raise HTTPException(422, "System agents cannot access writable projects or extensions")
            if definition.model_source and "agent_set" in config:
                raise HTTPException(422, "This system agent does not use a container environment")
            config.update(project_ids=[], packages=[])
            if not config.get("system_prompt", "").strip():
                config["system_prompt"] = definition.instructions
        resolved = agent_profiles.resolve_profile({**(current or {}), "config": config})
        if resolved["reasoning_effort"] is not None:
            if not resolved["model"]:
                raise HTTPException(422, "Choose a model override before setting reasoning")
            try:
                validate_effort(resolved["reasoning_effort"], await catalog.model_info(resolved["model"]))
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
    image = agent_images.normalize_image(values["image"]) if "image" in payload else values["image"]
    allowed = values.get("allowed_subagents", [])
    if current and current.get("system") and allowed:
        raise HTTPException(422, "System agents cannot delegate to subagents")
    if (
        not isinstance(allowed, list)
        or len(allowed) > 100
        or any(not isinstance(item, str) for item in allowed)
    ):
        raise HTTPException(422, "allowed_subagents must be a list of at most 100 saved agent IDs")
    for agent_id in allowed:
        if agent_profiles.get_agent(agent_id)["system"]:
            raise HTTPException(422, "System agents are not available for delegation")
    return {
        "name": name.strip(),
        "description": description.strip(),
        "chat_list_name": values.get("chat_list_name") or "",
        "config": config,
        "image": image,
        "allowed_subagents": sorted(set(allowed)),
    }


@router.get("/api/agents")
async def list_agents(
    request: Request,
    include_system: bool | None = None,
    compact: Annotated[
        bool,
        Query(description="Return summaries. Set false for full profiles and defaults."),
    ] = False,
) -> AgentsListResponse | CompactAgentsListResponse:
    """List saved agents. MCP defaults to compact summaries; use get_agent for a single profile."""
    who = access.principal()
    is_admin = who is None or who.role == "admin"
    effective_include = include_system if is_admin else False
    result = agent_profiles.catalog_entries(include_system=effective_include)
    if who is not None and who.role != "admin":
        result["agents"] = access.visible("agent", result["agents"])
        ids = {agent["id"] for agent in result["agents"]}
        if result["default_agent_id"] not in ids:
            result["default_agent_id"] = None
        result["global_chat_defaults"] = {}
        result["chat_defaults"] = {}
    if compact:
        return CompactAgentsListResponse(
            agents=[
                AgentSummary(
                    id=agent["id"],
                    name=agent["name"],
                    description=agent["description"],
                    model=agent["resolved"].get("model"),
                    system=agent["system"],
                )
                for agent in result["agents"]
            ],
            default_agent_id=result["default_agent_id"],
        )
    if who is not None and getattr(request.state, "auth_session", None):
        hidden_ids = agent_profiles.hidden_agent_ids(who.user_id)
        result["hidden_agent_ids"] = [agent["id"] for agent in result["agents"] if agent["id"] in hidden_ids]
    return AgentsListResponse.model_validate(result)


@router.put("/api/agents/{agent_id}/visibility", include_in_schema=False)
async def update_agent_visibility(
    agent_id: str, change: AgentVisibilityUpdate, who: Annotated[Principal, Depends(require_user)]
) -> AgentVisibilityUpdate:
    """Change only the signed-in account's chat UI preference."""
    access.require_resource("agent", agent_id, who)
    if agent_profiles.get_agent(agent_id)["system"]:
        raise HTTPException(422, "Use Show system agents to change their settings visibility")
    if change.hidden:
        # SELECT also handles an agent deleted by another request before the write.
        db.execute(
            "INSERT INTO hidden_agents (user_id, agent_id) SELECT ?, id FROM agent_profiles WHERE id=? "
            "ON CONFLICT (user_id, agent_id) DO NOTHING",
            (who.user_id, agent_id),
        )
    else:
        db.execute("DELETE FROM hidden_agents WHERE user_id=? AND agent_id=?", (who.user_id, agent_id))
    bus.publish("agent.visibility.changed", {"user_id": who.user_id})
    return change


@router.post("/api/agents", status_code=201)
async def create_agent(payload: AgentConfigPayload = Body(...)) -> AgentProfileResponse:
    values = await _validated(payload.model_dump(exclude_unset=True))
    agent_id = new_id("agt")
    now = time.time()
    try:
        db.execute(
            "INSERT INTO agent_profiles (id, name, description, config, image, created_at, updated_at, "
            "allowed_subagents, chat_list_name) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (
                agent_id,
                values["name"],
                values["description"],
                json.dumps(values["config"]),
                values["image"],
                now,
                now,
                json.dumps(values["allowed_subagents"]),
                values["chat_list_name"],
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "An agent with that name already exists") from exc
    _changed(agent_id)
    return _result(agent_profiles.get_agent(agent_id))


@router.get("/api/agents/{agent_id}")
async def get_agent(
    agent_id: str,
    compact: Annotated[bool, Query(description="Omit the encoded avatar. Set false to include it.")] = False,
) -> AgentProfileResponse:
    """Get a saved profile and its resolved configuration. MCP omits the avatar by default."""
    profile = _result(agent_profiles.get_agent(agent_id))
    if compact:
        profile.image = ""
    return profile


@router.patch("/api/agents/{agent_id}")
async def update_agent(agent_id: str, payload: AgentConfigPayload = Body(...)) -> AgentProfileResponse:
    """Update metadata or replace config. Omitted config keys inherit global defaults."""
    values = await _validated(payload.model_dump(exclude_unset=True), agent_profiles.get_agent(agent_id))
    try:
        changed = db.execute(
            "UPDATE agent_profiles SET name = ?, description = ?, config = ?, image = ?, "
            "updated_at = ?, allowed_subagents = ?, chat_list_name = ? WHERE id = ?",
            (
                values["name"],
                values["description"],
                json.dumps(values["config"]),
                values["image"],
                time.time(),
                json.dumps(values["allowed_subagents"]),
                values["chat_list_name"],
                agent_id,
            ),
        ).rowcount
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "An agent with that name already exists") from exc
    if not changed:
        raise HTTPException(404, "Agent not found")
    _changed(agent_id)
    return _result(agent_profiles.get_agent(agent_id))


@router.get("/api/agents/{agent_id}/dream")
async def get_agent_dream(agent_id: str) -> dict[str, Any]:
    """Read private rolling notes; only the owning administrator's user session can access them."""
    dreams.require_owner(agent_id)
    return dreams.view(agent_id)


@router.put("/api/agents/{agent_id}/dream")
async def update_agent_dream(agent_id: str, change: dreams.DreamUpdate) -> dict[str, Any]:
    """Set the nightly schedule, edit the latest dream, or disable/clear either."""
    return dreams.save(agent_id, change)


@router.post("/api/agents/{agent_id}/dream/run")
async def run_agent_dream(agent_id: str) -> dict[str, Any]:
    """Trigger an immediate dream reflection run for an agent owned by the current user."""
    return await dream_workflow.start_manual(agent_id)


@router.delete("/api/agents/{agent_id}")
async def delete_agent(agent_id: str) -> OkResponse:
    agent = agent_profiles.get_agent(agent_id)
    if agent.get("system"):
        raise HTTPException(403, "System agents are managed by Denkzeug.")
    db.delete_agent(agent_id)
    _changed(agent_id)
    return OkResponse()
