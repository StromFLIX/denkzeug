"""Server-authorized tool discovery and dispatch for external runners."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

import httpx
from fastapi import HTTPException
from pydantic import Field, ValidationError

from . import access, catalog, chat_outputs, cli_sessions, subagents
from .api_policy import POLICIES
from .clients.agentgateway import gateway
from .db import db
from .security import Principal


class ToolCall(cli_sessions.Form):
    tool: str = Field(min_length=1, max_length=160)
    call_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._:/-]+$")
    arguments: dict[str, Any] = Field(default_factory=dict)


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


def permitted(who: Principal, config: dict[str, Any], name: str) -> bool:
    selected = config.get("tools")
    return bool(
        (selected is None or name in selected)
        and (who.role == "admin" or access.allowed("tool", name, who))
        and any(
            g["scope"] == "cli:tools" and (g["resources"] is None or name in g["resources"])
            for g in _tool_grants(who)
        )
    )


def backend_allowed(name: str, method: str, path: str) -> bool:
    policy = POLICIES.get(f"{method} {path}")
    return bool(
        policy
        and policy.authentication in {"account", "delegated"}
        and not path.startswith(BLOCKED_PATHS)
        and name not in chat_outputs.RESERVED_TOOL_NAMES
    )


async def inventory(who: Principal, config: dict[str, Any]) -> list[dict[str, Any]]:
    from nautionette.artcraft import TOOL_NAMES as CRAFT_TOOL_NAMES

    from .main import backend_mcp

    if not any(g["scope"] == "cli:tools" for g in _tool_grants(who)):
        return []
    data = await catalog.build()
    # HTTP plus explicit, gateway-reviewed adapters; never infer that stdio
    # tools are safe from a target name or from its advertised schemas.
    routing = await gateway.config()
    targets = {target["name"]: target for target in routing["targets"]}
    tools = []
    names = set()
    for tool in data.get("tools", []):
        name, server = tool.get("name"), tool.get("server")
        if not isinstance(name, str) or not isinstance(server, str) or name in names:
            continue
        if name in cli_sessions.LOCAL_TOOLS or name in CRAFT_TOOL_NAMES or not permitted(who, config, name):
            continue
        if name in DELEGATION and server == "Agents":
            if not config.get("agent_id") or not any(
                access.allowed("agent", item["id"], who) for item in subagents.available(config)
            ):
                continue
            description, properties = DELEGATION[name]
            tools.append(
                {
                    "name": name,
                    "server": server,
                    "description": description,
                    "inputSchema": {
                        "type": "object",
                        "properties": properties,
                        "required": REQUIRED[name],
                        "additionalProperties": False,
                    },
                }
            )
        else:
            if name in chat_outputs.RESERVED_TOOL_NAMES or not name.startswith(server + "_"):
                continue
            if server != "backend":
                target = targets.get(server)
                if target is None:
                    continue
                if target.get("transport") == "stdio":
                    if name.removeprefix(server + "_") not in target.get("cli_stdio_tools", []):
                        continue
                elif not target.get("host"):
                    continue
            if server == "backend":
                operation = backend_mcp.operations.get(name.removeprefix("backend_"))
                if not operation or not backend_allowed(name, operation["method"], operation["path"]):
                    continue
            schema = tool.get("inputSchema")
            if not isinstance(schema, dict) or schema.get("type") != "object":
                continue
            policy = config.get("tool_exposure") or {}
            exposure = (policy.get("tools") or {}).get(name) or (policy.get("groups") or {}).get(server)
            tools.append(
                {
                    "name": name,
                    "server": server,
                    "description": tool.get("description", ""),
                    "inputSchema": schema,
                    "searchable": (exposure or policy.get("default")) == "searchable",
                }
            )
        names.add(name)
    return tools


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
