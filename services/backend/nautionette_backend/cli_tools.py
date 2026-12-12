"""Server-authorized tool discovery and dispatch for external runners."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Iterator
from typing import Any, Literal, TypedDict

import httpx
from fastapi import HTTPException
from pydantic import Field, ValidationError

from . import access, agent_profiles, catalog, chat_outputs, cli_sessions, subagents
from .api_policy import CLI_TOOL_NAME_LIMIT, POLICIES
from .clients.agentgateway import PublicMcpTarget, gateway
from .db import db
from .security import Principal


class ToolCall(cli_sessions.Form):
    tool: str = Field(min_length=1, max_length=CLI_TOOL_NAME_LIMIT)
    call_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._:/-]+$")
    arguments: dict[str, Any] = Field(default_factory=dict)


WORKSPACE_ACTIONS = {
    "publish_output": "Publish files from this CLI session to its chat’s Workspace.",
    "update_output": "Publish a new revision of a Workspace output from this chat.",
    "read_output": "List or read Workspace outputs from this chat.",
}
DELEGATION = {
    "list_subagents": ("List available hosted subagents. They cannot see this computer's files.", {}),
    "call_subagent": (
        "Start an allowed hosted subagent. Pass context in text, not local file paths.",
        {
            "agent_id": {"type": "string"},
            "text": {"type": "string", "maxLength": 32000},
            "chat_id": {"type": "string"},
        },
    ),
    "wait_for_subagent": (
        "Wait up to 20 seconds for a hosted subagent.",
        {
            "call_id": {"type": "string"},
            "timeout_seconds": {"type": "integer", "minimum": 0, "maximum": 20},
        },
    ),
}
REQUIRED = {"list_subagents": [], "call_subagent": ["agent_id", "text"], "wait_for_subagent": ["call_id"]}
# These would let an external device manage shared infrastructure or bridge its
# way into hosted runtime configuration rather than just use existing tools.
# Deny secret-management and hosted runtime configuration operations.
BLOCKED_PATHS = (
    "/api/system/worker",
    "/api/model-integrations",
    "/api/mcp-servers",
    "/api/agents",
    "/api/settings",
    "/api/pi-packages",
    "/api/artcraft",
    "/api/creative",
    "/api/chats",
    "/api/projects",
    "/api/chat-inspection",
)


def _tool_grants(who: Principal) -> list[dict[str, Any]]:
    row = db.one("SELECT grants FROM api_keys WHERE id=? AND revoked_at IS NULL", (who.token_id,))
    return json.loads(row["grants"]) if row else []


def _device_selection(who: Principal) -> set[str] | None:
    for grant in _tool_grants(who):
        if grant["scope"] == "cli:tools":
            resources = grant["resources"]
            return None if resources is None else set(resources)
    return set()


def _profile_allows(config: dict[str, Any], name: str) -> bool:
    selected = config.get("tools")
    return selected is None or name in selected


def permitted(who: Principal, config: dict[str, Any], name: str) -> bool:
    selected = _device_selection(who)
    return (
        (selected is None or name in selected)
        and _profile_allows(config, name)
        and access.allowed("tool", name, who)
    )


def backend_allowed(name: str, method: str, path: str) -> bool:
    policy = POLICIES.get(f"{method} {path}")
    return bool(
        policy
        and policy.authentication in {"account", "delegated"}
        and not path.startswith(BLOCKED_PATHS)
        and name not in chat_outputs.RESERVED_TOOL_NAMES
    )


class ToolSummary(TypedDict):
    name: str
    server: str
    title: str
    description: str


def _cli_target(target: PublicMcpTarget) -> bool:
    # Only the gateway can attest that a stdio target has a reviewed adapter.
    if target.get("transport") == "stdio":
        return bool(target.get("cli_stdio_tools"))
    return bool(target.get("host"))


def _remote_tools(
    tools: list[dict[str, Any]], targets: dict[str, PublicMcpTarget]
) -> Iterator[dict[str, Any]]:
    from nautionette.artcraft import TOOL_NAMES as CRAFT_TOOL_NAMES

    from .main import backend_mcp

    names: set[str] = set()
    for tool in tools:
        name, server = tool.get("name"), tool.get("server")
        if not isinstance(name, str) or not isinstance(server, str) or name in names:
            continue
        if (
            not 1 <= len(name) <= CLI_TOOL_NAME_LIMIT
            or name in cli_sessions.LOCAL_TOOLS | CRAFT_TOOL_NAMES | chat_outputs.RESERVED_TOOL_NAMES
            or not name.startswith(server + "_")
        ):
            continue
        if server == "backend":
            operation = backend_mcp.operations.get(name.removeprefix("backend_"))
            if not operation or not backend_allowed(name, operation["method"], operation["path"]):
                continue
        else:
            target = targets.get(server)
            if not target or not _cli_target(target):
                continue
            if target.get("transport") == "stdio" and name[len(server) + 1 :] not in target.get(
                "cli_stdio_tools", []
            ):
                continue
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            continue
        names.add(name)
        yield tool


def _delegation_tool(name: str) -> dict[str, Any]:
    description, properties = DELEGATION[name]
    return {
        "name": name,
        "server": "Agents",
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": REQUIRED[name],
            "additionalProperties": False,
        },
    }


async def inventory(who: Principal, config: dict[str, Any]) -> list[dict[str, Any]]:
    if _device_selection(who) == set():
        return []
    data = await catalog.build()
    routing = await gateway.config()
    selected = _device_selection(who)
    tools = []
    policy = config.get("tool_exposure") or {}
    targets = {target["name"]: target for target in routing["targets"]}
    for tool in _remote_tools(data.get("tools", []), targets):
        name, server = tool["name"], tool["server"]
        if (selected is not None and name not in selected) or not _profile_allows(config, name):
            continue
        if not access.allowed("tool", name, who):
            continue
        exposure = (policy.get("tools") or {}).get(name) or (policy.get("groups") or {}).get(server)
        tools.append(
            {
                "name": name,
                "server": server,
                "description": tool.get("description", ""),
                "inputSchema": tool["inputSchema"],
                "searchable": (exposure or policy.get("default")) == "searchable",
            }
        )
    delegates = [
        name
        for name in DELEGATION
        if (selected is None or name in selected)
        and _profile_allows(config, name)
        and access.allowed("tool", name, who)
    ]
    if delegates and any(access.allowed("agent", item["id"], who) for item in subagents.available(config)):
        tools.extend(_delegation_tool(name) for name in delegates)
    return tools


def _summary(name: str, server: str, description: object, title: object = "") -> ToolSummary:
    # Consent shows readable text, never raw schemas or integration settings.
    label = " ".join(title.split()) if isinstance(title, str) else ""
    text = " ".join(description.split()) if isinstance(description, str) else ""
    return {
        "name": name,
        "server": server,
        "title": label[:120],
        "description": text if len(text) <= 220 else text[:219].rstrip() + "…",
    }


async def _pairing_remote_tools(
    selected: set[str] | None,
) -> tuple[list[dict[str, Any]], bool]:
    # Use the same private bridge as dispatch: a general MCP listing can include
    # remembered tools or start hosted executables. Consent only needs tools/list.
    try:
        routing = await gateway.config()
    except (httpx.HTTPError, TimeoutError, ValueError):
        return [], True
    targets = {
        item["name"]: item
        for item in routing["targets"]
        if _cli_target(item)
        and (selected is None or any(name.startswith(item["name"] + "_") for name in selected))
    }
    slots = asyncio.Semaphore(12)

    async def probe(target: str) -> list[dict[str, Any]] | None:
        try:
            async with asyncio.timeout(7), slots:
                return await gateway.cli_tool_list(target)
        except (httpx.HTTPError, TimeoutError, ValueError):
            return None

    results = await asyncio.gather(*(probe(name) for name in targets))
    live = [
        {**tool, "server": server}
        for server, tools in zip(targets, results, strict=True)
        for tool in tools or []
    ]
    return list(_remote_tools(live, targets)), any(result is None for result in results)


async def pairing_inventory(
    who: Principal, *, selected: set[str] | None = None
) -> tuple[list[ToolSummary], bool]:
    """The union of CLI tools available across the account's accessible agents."""
    if who.role != "admin" and not cli_sessions.profiles(who):
        return [], False
    include_remote = selected is None or not selected.issubset(WORKSPACE_ACTIONS.keys() | DELEGATION.keys())
    live, unavailable = await _pairing_remote_tools(selected) if include_remote else ([], False)
    # Read mutable authorization state after discovery, not before network I/O.
    agents = cli_sessions.profiles(who)
    base = agent_profiles.global_config()
    resolved = [(agent, agent_profiles.resolve_profile(agent, base)) for agent in agents]
    profiles = [config for _, config in resolved]
    if who.role == "admin":
        profiles.append(base)

    def allowed(name: str, candidates: list[dict[str, Any]]) -> bool:
        return any(_profile_allows(config, name) for config in candidates) and access.allowed(
            "tool", name, who
        )

    tools = [
        _summary(name, "Workspace", description)
        for name, description in WORKSPACE_ACTIONS.items()
        if allowed(name, profiles)
    ]
    agent_ids = {agent["id"] for agent in agents}
    delegating = [config for agent, config in resolved if agent_ids.intersection(agent["allowed_subagents"])]
    tools.extend(
        _summary(name, "Agents", description)
        for name, (description, _) in DELEGATION.items()
        if allowed(name, delegating)
    )

    tools.extend(
        _summary(tool["name"], tool["server"], tool.get("description"), tool.get("title"))
        for tool in live
        if allowed(tool["name"], profiles)
    )
    return sorted(tools, key=lambda tool: (tool["server"].casefold(), tool["name"].casefold())), unavailable


class DelegateCall(cli_sessions.Form):
    agent_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=32000)
    chat_id: str | None = Field(default=None, max_length=128)


class DelegateWait(cli_sessions.Form):
    call_id: str = Field(min_length=1, max_length=64)
    timeout_seconds: int = Field(default=20, ge=0, le=20)


def report(
    turn_id: str, call: ToolCall, *, kind: Literal["tool", "tool_done"], result: str = "", error: bool = False
) -> None:
    story = cli_sessions.timeline(turn_id)
    event = {"type": kind, "source": "cli-remote", "id": f"remote:{call.call_id}", "name": call.tool}
    if kind == "tool":
        story.start_tool(event)
    else:
        event.update(result=result, error=error)
        story.finish_tool(event)
    db.record_chat_progress(turn_id, event, story.steps, "")


async def invoke(
    who: Principal, chat_id: str, runner_id: str, turn_id: str, call: ToolCall
) -> dict[str, Any]:
    from .main import backend_mcp
    from .routers.delegation import WorkflowTool, workflow_call
    from .security import current_principal

    config = cli_sessions.active(who, chat_id, runner_id, turn_id)
    tools = await inventory(who, config)
    current = cli_sessions.active(who, chat_id, runner_id, turn_id)
    tool = next((item for item in tools if item["name"] == call.tool), None)
    if tool is None or not permitted(who, current, call.tool):
        raise HTTPException(403, "This tool is not available to the device and agent")
    if any(key in call.arguments for key in ("__denkzeug_actor", "grant")):
        raise HTTPException(422, "Private transport arguments are not accepted")
    request_hash = hashlib.sha256(json.dumps(call.arguments, sort_keys=True).encode()).hexdigest()
    with db.transaction() as conn:
        prior = conn.execute(
            "SELECT tool,request_hash,result FROM cli_tool_calls WHERE turn_id=? AND call_id=?",
            (turn_id, call.call_id),
        ).fetchone()
        if prior:
            if prior["tool"] != call.tool or prior["request_hash"] != request_hash:
                raise HTTPException(409, "This tool call ID was used with different arguments")
            if prior["result"] is None:
                raise HTTPException(
                    409,
                    "The prior tool call is in progress or its outcome is unknown. It will not be replayed.",
                )
            return json.loads(prior["result"])
        conn.execute(
            "INSERT INTO cli_tool_calls VALUES (?,?,?,?,NULL)",
            (turn_id, call.call_id, call.tool, request_hash),
        )
    report(turn_id, call, kind="tool")
    target = tool["server"]
    try:
        with chat_outputs.publication_grant(chat_id, turn_id) as grant:
            assert grant is not None
            args = call.arguments
            if target == "Agents":
                job = subagents.caller(grant["grant"], call.tool)[2]
                if call.tool == "list_subagents":
                    result = backend_mcp.result(
                        {
                            "agents": [
                                item
                                for item in subagents.available(job)
                                if access.allowed("agent", item["id"], who)
                            ]
                        }
                    )
                elif call.tool == "call_subagent":
                    child = DelegateCall.model_validate(args)
                    access.require_resource("agent", child.agent_id, who)
                    target_config = cli_sessions.profile(who, child.agent_id)
                    child_tools = [
                        item["name"]
                        for item in tools
                        if item["server"] in {"backend", "workflows"}
                        and permitted(who, target_config, item["name"])
                    ]
                    result = backend_mcp.result(
                        await subagents.start(
                            grant["grant"],
                            call.call_id,
                            child.agent_id,
                            child.text,
                            child.chat_id,
                            tools=child_tools,
                            cli_restricted=True,
                        )
                    )
                else:
                    wait = DelegateWait.model_validate(args)
                    result = backend_mcp.result(
                        await subagents.wait(grant["grant"], wait.call_id, wait.timeout_seconds)
                    )
                value = result.model_dump(mode="json", by_alias=True, exclude_none=True)
            elif target in {"backend", "workflows"}:
                # Exercise the existing account adapter without ever sending a
                # Denkzeug capability to a configured third-party MCP endpoint.
                reset = current_principal.set(None)
                try:
                    if target == "workflows":
                        value = await workflow_call(
                            WorkflowTool.model_validate(
                                {
                                    "tool": call.tool.removeprefix("workflows_"),
                                    "arguments": args,
                                    "grant": grant["grant"],
                                }
                            )
                        )
                    else:
                        result = await backend_mcp.call(
                            call.tool.removeprefix("backend_"), {**args, "__denkzeug_actor": grant["grant"]}
                        )
                        value = result.model_dump(mode="json", by_alias=True, exclude_none=True)
                finally:
                    current_principal.reset(reset)
            else:
                value = await gateway.cli_tool(call.tool, target, args)
    except HTTPException as exc:
        value = _error(str(exc.detail))
    except ValidationError:
        value = _error("Invalid tool arguments; check the declared schema.")
    except (httpx.HTTPError, TimeoutError, ValueError):
        value = _error("The tool failed or its outcome could not be confirmed. Verify before retrying.")
    # Only model-facing content is returned; private transport metadata is not exposed.
    content = []
    length = 0
    for part in value.get("content", []):
        if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
            text = part["text"][: max(0, 100_000 - length)]
            length += len(text)
            if text:
                content.append({"type": "text", "text": text})
    result_data = {"content": content, "isError": bool(value.get("isError"))}
    db.execute(
        "UPDATE cli_tool_calls SET result=? WHERE turn_id=? AND call_id=?",
        (json.dumps(result_data), turn_id, call.call_id),
    )
    current_turn = db.one("SELECT state FROM chat_turns WHERE id=?", (turn_id,))
    if current_turn and current_turn["state"] == "running":
        report(
            turn_id,
            call,
            kind="tool_done",
            result="\n".join(part["text"] for part in content)[:24_000],
            error=result_data["isError"],
        )
    # Do not deliver a tool result to an account whose access was revoked mid-call.
    cli_sessions.active(who, chat_id, runner_id, turn_id)
    return result_data


def _error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}
