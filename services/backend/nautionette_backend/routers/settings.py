"""The settings a user can change, and the catalog they choose from."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query

from .. import agent_profiles, worktree_maintenance, worktree_policy
from .. import catalog as catalog_service
from ..db import db
from ..events import bus
from ..git_authorship import DEFAULTS as GIT_AUTHORSHIP_DEFAULTS
from ..git_authorship import validate as validate_git_authorship
from ..reasoning import validate_effort
from ..runtime import defaults, forget_catalog, runtime
from ..schemas import (
    CatalogResponse,
    CompactCatalogResponse,
    SettingsResponse,
    SettingsUpdateRequest,
    WorktreeCleanupRequest,
    WorktreeStatusResponse,
)
from ..security import require_user

router = APIRouter(dependencies=[Depends(require_user)])

HISTORY_FLOOR = 2_000
HISTORY_CEILING = 2_000_000


def _current() -> SettingsResponse:
    return SettingsResponse(settings={key: runtime(key) for key in defaults()}, defaults=defaults())


@router.get("/api/settings")
async def get_settings() -> SettingsResponse:
    return _current()


@router.put("/api/settings")
async def put_settings(payload: SettingsUpdateRequest = Body(...)) -> SettingsResponse:
    raw = payload.model_dump(exclude_unset=True)
    baseline = defaults()
    values = {key: None if value in (None, "") else value for key, value in raw.items() if key in baseline}
    try:
        worktree_policy.validate(values)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    git_keys = GIT_AUTHORSHIP_DEFAULTS.keys() & values.keys()
    if git_keys:
        merged = {key: runtime(key) for key in GIT_AUTHORSHIP_DEFAULTS}
        merged.update({key: baseline[key] if values[key] is None else values[key] for key in git_keys})
        try:
            validated = validate_git_authorship(merged)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        values.update({key: validated[key] for key in git_keys if values[key] is not None})

    changes = agent_profiles.normalize(
        {
            key: baseline[setting] if values[setting] is None else values[setting]
            for key, setting in agent_profiles.SETTING_KEYS.items()
            if setting in values
            and not (key == "model" and values[setting] is None and baseline[setting] is None)
        }
    )
    if "default_model" in values and "model" not in changes:
        changes["model"] = None
    current = agent_profiles.global_config()
    if "model" in changes and changes["model"] != current["model"] and "reasoning_effort" not in changes:
        changes["reasoning_effort"] = None
        values["default_reasoning_effort"] = None
    merged = {**current, **changes}
    if {"model", "reasoning_effort"} & changes.keys() and merged["reasoning_effort"] is not None:
        try:
            validate_effort(merged["reasoning_effort"], await catalog_service.model_info(merged["model"]))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    values.update(
        {
            agent_profiles.SETTING_KEYS[key]: value
            for key, value in changes.items()
            if values.get(agent_profiles.SETTING_KEYS[key]) is not None
        }
    )
    if "history_chars" in values and values["history_chars"] is not None:
        try:
            if type(values["history_chars"]) not in (int, str):
                raise ValueError
            chars = int(values["history_chars"])
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, "history_chars must be an integer") from exc
        values["history_chars"] = 0 if chars <= 0 else max(HISTORY_FLOOR, min(HISTORY_CEILING, chars))
    for key, ceiling in (
        ("subagent_max_depth", 10),
        ("subagent_max_width", 100),
        ("subagent_max_parallel", 100),
    ):
        if key in values and values[key] is not None:
            value = values[key]
            if type(value) is not int or not 0 <= value <= ceiling:
                raise HTTPException(422, f"{key} must be an integer between 0 and {ceiling}")
    if "model_failover_sticky_enabled" in values and values["model_failover_sticky_enabled"] is not None:
        if type(values["model_failover_sticky_enabled"]) is not bool:
            raise HTTPException(422, "model_failover_sticky_enabled must be a boolean")
    if "model_failover_sticky_minutes" in values and values["model_failover_sticky_minutes"] is not None:
        if (
            type(values["model_failover_sticky_minutes"]) is not int
            or not 1 <= values["model_failover_sticky_minutes"] <= 10080
        ):
            raise HTTPException(422, "model_failover_sticky_minutes must be an integer between 1 and 10080")
    if "show_system_workflows" in values and values["show_system_workflows"] is not None:
        if type(values["show_system_workflows"]) is not bool:
            raise HTTPException(422, "show_system_workflows must be a boolean")
    if "show_system_agents" in values and values["show_system_agents"] is not None:
        if type(values["show_system_agents"]) is not bool:
            raise HTTPException(422, "show_system_agents must be a boolean")
    if values.get("default_agent_id") is not None:
        selected_agent = agent_profiles.get_agent(values["default_agent_id"])
        if selected_agent.get("system"):
            raise HTTPException(422, "System agents cannot be set as the default chat agent")
    # No setting is written until the entire edit is valid. Arrays stay arrays.
    db.save_settings(values)
    forget_catalog()
    bus.publish("settings.changed", {})
    if {"model_failover_sticky_enabled", "model_failover_sticky_minutes"} & values.keys():
        bus.publish("model_tiers.changed", {})
    return _current()


@router.get("/api/settings/worktrees")
async def worktree_status() -> WorktreeStatusResponse:
    return WorktreeStatusResponse.model_validate(worktree_maintenance.status())


@router.post("/api/settings/worktrees/cleanup")
async def cleanup_worktrees(
    payload: WorktreeCleanupRequest = Body(default_factory=WorktreeCleanupRequest),
) -> WorktreeStatusResponse:
    if not payload.dry_run and not payload.confirm:
        raise HTTPException(422, "Use a boolean dry_run and confirm=true to delete eligible worktrees")
    try:
        return WorktreeStatusResponse.model_validate(
            await worktree_maintenance.sweep(dry_run=payload.dry_run)
        )
    except Exception as exc:
        raise HTTPException(503, "Worktree cleanup unavailable; no idle state was assumed") from exc


@router.get("/api/catalog")
async def catalog(
    refresh: bool = False,
    compact: Annotated[
        bool,
        Query(
            description="Return inventory and model routing fields. Set false for schemas and full profiles."
        ),
    ] = False,
) -> CatalogResponse | CompactCatalogResponse:
    """Discover models, tiers, tools and agents. MCP defaults to compact inventory."""
    from .. import access

    data = await catalog_service.build(refresh)
    who = access.principal()
    if who is not None and who.role != "admin":
        agents = access.visible("agent", data.get("agents", []))
        selected = next(
            (item for item in agents if item["id"] == data.get("default_agent_id")),
            agents[0] if agents else None,
        )
        defaults = {**(selected.get("resolved", {}) if selected else {}), "tools": [], "packages": []}
        model_ids = {agent.get("resolved", {}).get("model") for agent in agents}
        data = {
            **data,
            "agents": agents,
            "default_agent_id": selected["id"] if selected else None,
            "models": [model for model in data.get("models", []) if model.get("id") in model_ids],
            "tools": [],
            "tool_servers": [],
            "global_chat_defaults": defaults,
            "chat_defaults": {
                **defaults,
                "agent_id": selected["id"] if selected else None,
                "agent_name": selected["name"] if selected else None,
            },
        }
    return (CompactCatalogResponse if compact else CatalogResponse).model_validate(data)
