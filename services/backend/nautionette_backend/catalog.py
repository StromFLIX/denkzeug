"""What a chat can be pointed at: agent sets, models, MCP tools.

Both halves are attribution problems. A model is labelled with the integration
whose route agentgateway would actually pick for it, and a tool with the MCP
server it was federated from, so what the picker shows matches where a call goes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Mapping
from typing import Any, TypedDict

from fastapi import HTTPException
from nautionette.artcraft import TOOL_NAMES as CRAFT_TOOL_NAMES

from . import agent_profiles, model_tiers
from .background import spawn
from .chat_outputs import RESERVED_TOOL_NAMES
from .clients import broker, gateway
from .config import settings
from .db import db
from .events import bus
from .gateway_config import attempt
from .integrations import (
    configured_instances,
    discover_models,
    ensure_defaults,
    instance_label,
    sync_providers,
)
from .integrations.registry import RESOURCE_PREFIX
from .model_capabilities import model_capabilities
from .runtime import (
    CATALOG_TTL,
    cache_catalog,
    cache_models,
    cached_models,
    catalog_snapshot,
    context_hints,
    runtime,
)

log = logging.getLogger(__name__)
REFRESH_RETRY_DELAY = 15.0
_refresh: tuple[int, asyncio.Task[dict[str, Any] | None]] | None = None
_retry_after: tuple[int, float] | None = None

EMPTY_CONFIG: dict[str, Any] = {
    "providers": [],
    "targets": [],
    "model_routes": [],
    "wildcard_models": False,
}


def route_for_model(model_id: str, config: Mapping[str, Any]) -> dict[str, Any] | None:
    """The route agentgateway itself would pick, so labels match where a call really goes."""
    winner: dict[str, Any] | None = None
    winner_score = -1
    for route in config.get("model_routes") or []:
        pattern = route.get("name", "")
        if not pattern or not route.get("provider"):
            continue
        if pattern == model_id:
            score = 10_000 + len(pattern)
        elif pattern.endswith("*") and model_id.startswith(pattern[:-1]):
            score = len(pattern) - 1
        else:
            continue
        if score > winner_score:
            winner, winner_score = route, score
    return winner


class ModelInventory(TypedDict):
    models: list[dict[str, Any]]
    complete: bool


async def model_catalog(config: Mapping[str, Any] | None, *, strict: bool = False) -> ModelInventory:
    """Discover routable models, distinguishing an empty inventory from a failed lookup."""
    listed = await (gateway.models() if strict else attempt(gateway.models(), None))
    await sync_providers()
    config_known = config is not None
    config = config if config is not None else EMPTY_CONFIG
    instances = configured_instances(config)
    discoveries = await asyncio.gather(*(attempt(discover_models(instance), None) for instance in instances))
    # Metadata from a losing integration must not certify the winning route.
    by_instance = {
        instance: {m["id"]: m for m in models or []}
        for instance, models in zip(instances, discoveries, strict=True)
    }
    merged: dict[str, dict[str, Any]] = {}
    for model in [*({"id": item["id"]} for item in listed or []), *(m for d in discoveries if d for m in d)]:
        merged.setdefault(model["id"], {}).update(model)

    out = []
    for model in merged.values():
        # A leading "~" marks an always-latest alias, not a separate vendor.
        alias = model["id"].startswith("~")
        owner, separator, _ = model["id"].lstrip("~").partition("/")
        route = route_for_model(model["id"], config) or {}
        identifier = str(route.get("id") or "")
        serving = identifier.removeprefix(RESOURCE_PREFIX) if identifier.startswith(RESOURCE_PREFIX) else ""
        metadata = by_instance.get(serving, {}).get(model["id"], {})
        out.append(
            {
                "id": model["id"],
                "name": model.get("name") or model["id"],
                "provider": model.get("provider") or (owner if separator else "other"),
                # Attribution follows the winning route, so the label matches where calls go.
                "gateway": (instance_label(serving) if serving else str(route.get("provider") or "gateway")),
                "integration": serving or None,
                # A losing route must not inflate the limits of the serving model.
                "context_length": metadata.get("context_length"),
                "max_input_tokens": metadata.get("max_input_tokens"),
                "max_output_tokens": metadata.get("max_output_tokens"),
                **model_capabilities(model["id"], metadata),
                "alias": alias,
            }
        )
    return {
        "models": sorted(out, key=lambda model: (model["gateway"], model["provider"], model["id"])),
        "complete": config_known and listed is not None and all(d is not None for d in discoveries),
    }


class ToolServerSummary(TypedDict):
    name: str
    host: str
    count: int


async def tool_catalog(
    config: Mapping[str, Any],
    *,
    selected_targets: list[str] | None = None,
    strict: bool = False,
    generation: int | None = None,
) -> tuple[list[dict[str, Any]], list[ToolServerSummary]]:
    """Federated tools, each attributed to the MCP server it came from."""
    from .mcp_selection import target_headers

    targets = config.get("targets") or []
    discovery = (
        gateway.mcp_tools(extra=target_headers(selected_targets))
        if selected_targets is not None
        else gateway.mcp_tools()
    )
    federated = [
        tool
        for tool in await (discovery if strict and targets else attempt(discovery, []))
        if tool["name"] not in RESERVED_TOOL_NAMES | CRAFT_TOOL_NAMES
    ]

    def prefixed(name: str) -> str:
        """agentgateway names a federated tool after the target it came from."""
        return next(
            (
                target["name"]
                for target in targets
                if any(name.startswith(f"{target['name']}{sep}") for sep in ("_", "-", ":"))
            ),
            "",
        )

    owner_of: dict[str, str] = {}
    # Asking every server directly is the fallback for a gateway that does not
    # prefix, and a remote server is slow, so only pay for it when a name needs it.
    target_names = {target["name"] for target in targets}

    def gateway_server(tool: Mapping[str, Any]) -> str:
        server = tool.get("server")
        return server if isinstance(server, str) and server in target_names else ""

    if len(targets) > 1 and any(
        not gateway_server(tool) and not prefixed(tool["name"]) for tool in federated
    ):
        http_targets = [
            target
            for target in targets
            if target.get("host")
            and (selected_targets is None or target["name"] in {"backend", "workflows", *selected_targets})
        ]
        per_target = await asyncio.gather(
            *(attempt(gateway.mcp_tools(target["host"]), []) for target in http_targets)
        )
        for target, tools in zip(http_targets, per_target, strict=True):
            for tool in tools:
                owner_of[tool["name"]] = target["name"]

    def server_for(name: str) -> str:
        # A lone HTTP target is just as unambiguous as a lone stdio target.
        # Do not make an unauthenticated remote probe to attribute its tools.
        single_target = len(targets) == 1
        return str(owner_of.get(name) or prefixed(name) or (targets[0]["name"] if single_target else "other"))

    tools = [{**tool, "server": gateway_server(tool) or server_for(tool["name"])} for tool in federated]
    from . import mcp_auth_wait

    if generation is None or generation == catalog_snapshot()[0]:
        mcp_auth_wait.remember_tools(tools)
    live_names = {tool["name"] for tool in tools}
    tools.extend(tool for tool in mcp_auth_wait.unavailable_tools() if tool["name"] not in live_names)
    servers: list[ToolServerSummary] = [
        {
            "name": target["name"],
            "host": target["host"],
            "count": sum(1 for tool in tools if tool["server"] == target["name"]),
        }
        for target in targets
    ]
    live_servers = {server["name"] for server in servers}
    for tool in tools:
        if tool["server"] not in live_servers and tool["server"] != "other":
            servers.append(
                {
                    "name": tool["server"],
                    "host": "",
                    "count": sum(item["server"] == tool["server"] for item in tools),
                }
            )
            live_servers.add(tool["server"])
    if any(tool["server"] == "other" for tool in tools):
        servers.append(
            {
                "name": "other",
                "host": "",
                "count": sum(1 for tool in tools if tool["server"] == "other"),
            }
        )
    # First-party delegation is selectable independently from the backend MCP
    # administration tools. Raw capability transports are never selectable.
    tools.extend(
        [
            {
                "name": "list_subagents",
                "description": "List this agent's allowed subagents and tree limits.",
                "server": "Agents",
            },
            {
                "name": "call_subagent",
                "description": "Start an allowed agent in a new or delegated chat.",
                "server": "Agents",
            },
            {
                "name": "wait_for_subagent",
                "description": "Wait for a child agent and inspect its result.",
                "server": "Agents",
            },
        ]
    )
    servers.append({"name": "Agents", "host": "", "count": 3})
    return tools, servers


async def _discover(generation: int, *, strict: bool) -> dict[str, Any]:
    with contextlib.suppress(HTTPException):
        await ensure_defaults()
    config = await (gateway.config() if strict else attempt(gateway.config(), None))
    agent_sets_res, models_res, tools_res = await asyncio.gather(
        attempt(broker.agent_sets(), []),
        model_catalog(config, strict=strict),
        tool_catalog(config if config is not None else EMPTY_CONFIG, strict=strict, generation=generation),
        return_exceptions=True,
    )
    if isinstance(agent_sets_res, BaseException):
        raise agent_sets_res
    if isinstance(models_res, BaseException):
        raise models_res
    if isinstance(tools_res, BaseException):
        raise tools_res
    agent_sets = agent_sets_res
    models = models_res["models"]
    tools, servers = tools_res
    tiers = await model_tiers.tier_options(catalog_models=models)
    return {
        "agent_sets": agent_sets or [{"name": settings.default_agent_set, "ready": True}],
        "default_agent_set": runtime("default_agent_set"),
        "models": models,
        "model_discovery_complete": models_res["complete"],
        "model_tiers": tiers,
        "default_model": runtime("default_model"),
        "gateways": sorted({model["gateway"] for model in models}),
        "tools": tools,
        "tool_servers": servers,
        "context": context_hints(),
        **agent_profiles.catalog_entries(),
    }


async def _rebuild(generation: int, *, has_snapshot: bool) -> dict[str, Any] | None:
    global _retry_after
    try:
        value = await _discover(generation, strict=has_snapshot)
    except Exception as exc:
        if generation != catalog_snapshot()[0]:
            return None
        if not has_snapshot:
            raise
        _retry_after = (generation, time.monotonic() + REFRESH_RETRY_DELAY)
        log.warning("Catalog refresh failed (%s); keeping the previous snapshot", type(exc).__name__)
        return None
    cache_catalog(value, generation=generation)
    return value


def _start_refresh(generation: int, *, has_snapshot: bool) -> asyncio.Task[dict[str, Any] | None]:
    global _refresh
    if _refresh is None or _refresh[0] != generation or _refresh[1].done():
        task = spawn(_rebuild(generation, has_snapshot=has_snapshot), name="catalog-refresh")
        _refresh = (generation, task)
    return _refresh[1]


async def build(refresh: bool = False) -> dict[str, Any]:
    while True:
        generation, snapshot = catalog_snapshot()
        if snapshot is not None and not refresh:
            checked, value = snapshot
            now = time.monotonic()
            if now - checked >= CATALOG_TTL and not (
                _retry_after and _retry_after[0] == generation and now < _retry_after[1]
            ):
                _start_refresh(generation, has_snapshot=True)
            return value
        task = _start_refresh(generation, has_snapshot=snapshot is not None)
        value = await asyncio.shield(task)
        if generation != catalog_snapshot()[0]:
            # A settings/integration mutation superseded the in-flight discovery.
            # Even explicit refresh callers must not receive the invalidated result.
            continue
        if value is None:
            raise HTTPException(503, "Could not refresh the catalog; the previous catalog is still available")
        return value


async def model_info(model: str | None) -> dict[str, Any]:
    # Admission needs fresh model capabilities, not a tool picker. A cold/expired
    # picker must not initialize every MCP source before a scoped agent can start.
    available = cached_models()
    if available is None:
        with contextlib.suppress(HTTPException):
            await ensure_defaults()
        config = await attempt(gateway.config(), None)
        available = cache_models((await model_catalog(config))["models"])
    if model_tiers.is_tier_selection(model):
        try:
            resolved = await model_tiers.resolve_selection(str(model), catalog_models=available)
            info = resolved["model_info"]
            return {**info, "benchmark_routing": True} if resolved.get("benchmark_routing") else info
        except HTTPException:
            return {}
    return next((item for item in available if item["id"] == model), {})


async def reset_default_model(excluded: str | None = None) -> bool:
    """Point the default at something that still exists. True when it had to move."""
    config = await attempt(gateway.config(), None)
    models = [
        model for model in (await model_catalog(config))["models"] if model.get("integration") != excluded
    ]
    ids = {model["id"] for model in models}
    if str(runtime("default_model") or "") in ids:
        return False
    replacement = settings.agent_model if settings.agent_model in ids else None
    if replacement is None and db.get_setting("legacy_install_defaults", False):
        replacement = models[0]["id"] if models else None
    db.save_settings({"default_model": replacement, "default_reasoning_effort": None})
    bus.publish("settings.changed", {})
    return True
