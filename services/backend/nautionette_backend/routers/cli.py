"""Versioned account boundary for external agent runners. The gateway stays private."""

from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator
from copy import deepcopy
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from .. import (
    account_streams,
    catalog,
    chat_outputs,
    cli_listeners,
    cli_preferences,
    cli_sessions,
    cli_tools,
    model_tiers,
)
from ..auth_store import throttle
from ..clients.agentgateway import gateway
from ..clients.http import shared
from ..config import settings
from ..db import db
from ..events import bus
from ..gateway_auth import admin_headers
from ..model_diagnostics import Stage, diagnostic, failure_text
from ..runtime import runtime
from ..security import Principal, require_user
from .chat_outputs import _limiter, _payload

router = APIRouter(prefix="/api/cli/v1", tags=["CLI"])
installer_router = APIRouter(tags=["CLI"])
INSTALLERS = Path("/opt/denkzeug-cli")


def installer(filename: str) -> PlainTextResponse:
    # Host and forwarded headers are never used to bind a credential destination.
    if not settings.public_url:
        raise HTTPException(503, "Set DENKZEUG_PUBLIC_URL to this instance's canonical origin.")
    path = INSTALLERS / filename
    try:
        template = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise HTTPException(503, "The CLI installer was not built into this image.") from exc
    if template.count("@@INSTANCE_ORIGIN@@") != 1:
        raise HTTPException(503, "The CLI installer template is invalid.")
    encoded = base64.b64encode(settings.public_url.encode("utf-8")).decode("ascii")
    return PlainTextResponse(
        template.replace("@@INSTANCE_ORIGIN@@", encoded), headers={"Cache-Control": "no-store"}
    )


@installer_router.api_route("/install.sh", methods=["GET", "HEAD"], include_in_schema=False)
def install_sh() -> PlainTextResponse:
    return installer("install.sh")


@installer_router.api_route("/install.ps1", methods=["GET", "HEAD"], include_in_schema=False)
def install_powershell() -> PlainTextResponse:
    return installer("install.ps1")


User = Annotated[Principal, Depends(require_user)]
Runner = Annotated[UUID, Header(alias="X-Denkzeug-Runner")]
Turn = Annotated[str, Header(alias="X-Denkzeug-Turn", min_length=1, max_length=128)]


class ModelRequest(cli_sessions.Form):
    model: str = Field(min_length=1, max_length=256)
    context: dict[str, Any]
    options: dict[str, Any] = Field(default_factory=dict)


def model_wire(item: dict[str, Any]) -> dict[str, Any]:
    return {
        k: item.get(k)
        for k in (
            "id",
            "name",
            "supports_images",
            "supports_reasoning",
            "reasoning_efforts",
            "reasoning_format",
            "context_length",
            "max_input_tokens",
            "max_output_tokens",
        )
    }


async def resolved_config(
    who: Principal, config: dict[str, Any]
) -> tuple[str, str | None, list[dict[str, Any]]]:
    selected = await model_tiers.resolve_selection(config.get("model") or runtime("default_model"))
    primary = str(selected["primary_model"])
    info = selected["model_info"]
    if not info:
        raise HTTPException(409, "The agent has no available model; configure it in Denkzeug")
    allowed: dict[str, dict[str, Any]] = {primary: {**info, "id": primary}}
    if who.role == "admin":
        data = await catalog.build()
        allowed.update({m["id"]: m for m in data.get("models", [])})
    else:
        allowed.update({m["id"]: dict(m) for m in selected["fallbacks"]})
    effort = selected.get("automatic_reasoning_effort") or config.get("reasoning_effort")
    return primary, effort, [model_wire(item) for item in allowed.values()]


@router.get("/agents")
async def agents(who: User) -> dict[str, Any]:
    return {
        "browser_prompts": cli_preferences.get(who.user_id).browser_prompts,
        "agents": [
            {key: value[key] for key in ("id", "name", "description")} for value in cli_sessions.profiles(who)
        ],
    }


@router.get("/targets")
async def targets(who: User) -> cli_listeners.Targets:
    return cli_listeners.targets(who, settings.public_url)


@router.post("/launches/{device_id}", status_code=202)
async def launch(device_id: str, body: cli_listeners.LaunchRequest, who: User) -> cli_listeners.LaunchStatus:
    throttle(f"cli-launch:{who.user_id}", 30, window=60)
    return cli_listeners.request_launch(who, device_id, body)


@router.get("/launches/{launch_id}")
async def launch_status(launch_id: UUID, who: User) -> cli_listeners.LaunchStatus:
    return cli_listeners.launch_status(who, launch_id.hex)


@router.post("/listener/poll")
async def listener_poll(body: cli_listeners.Heartbeat, runner: Runner, who: User) -> cli_listeners.PollResult:
    return cli_listeners.PollResult(work=cli_listeners.poll(who, runner, body))


@router.delete("/listener", status_code=204)
async def listener_disconnect(runner: Runner, who: User) -> None:
    cli_listeners.disconnect(who, runner)


@router.post("/listener/launches/{launch_id}", status_code=204)
async def listener_complete(
    launch_id: UUID, body: cli_listeners.Completion, runner: Runner, who: User
) -> None:
    cli_listeners.complete(who, runner, launch_id, body)


@router.get("/sessions/{chat_id}")
async def session_reference(chat_id: cli_sessions.ChatReference, who: User) -> cli_sessions.SessionReference:
    throttle(f"cli-resolve:{who.token_id}", 60, window=60)
    return cli_sessions.session_reference(who, chat_id)


@router.post("/sessions")
async def connect(body: cli_sessions.Connect, who: User) -> dict[str, Any]:
    throttle(f"cli-connect:{who.token_id}", 60, window=60)
    chat_id, config = cli_sessions.connect(who, body)
    try:
        primary, effort, models = await resolved_config(who, config)
        tools = await cli_tools.inventory(who, config)
    except (HTTPException, httpx.HTTPError, TimeoutError):
        db.execute(
            "UPDATE cli_chats SET connected_until=0 WHERE chat_id=? AND runner_id=?",
            (chat_id, str(body.runner_id)),
        )
        raise
    output_actions = [name for name in cli_tools.WORKSPACE_ACTIONS if cli_tools.permitted(who, config, name)]
    cli_sessions.device(who, chat_id, str(body.runner_id), renew=True)
    return {
        "chat_id": chat_id,
        "agent_id": config["agent_id"],
        "agent_name": config["agent_name"],
        "system_prompt": config.get("system_prompt") or "",
        "model": primary,
        "reasoning_effort": effort,
        "models": models,
        "tools": tools,
        "output_actions": output_actions,
        "supports_tool_details": True,
        "share_tool_details": cli_preferences.get(who.user_id).share_tool_details,
    }


@router.post("/sessions/{chat_id}/poll")
async def poll(
    chat_id: str, runner: Runner, who: User, idle: bool = False, body: cli_sessions.Heartbeat | None = None
) -> dict[str, Any]:
    cli_sessions.device(who, chat_id, str(runner), renew=True)
    if body and body.settings is not None:
        previous = db.one(
            "SELECT json_extract(runtime_config, '$.settings.server_host') AS server_host, "
            "json_extract(runtime_config, '$.settings.device_host') AS device_host "
            "FROM cli_chats WHERE chat_id=?",
            (chat_id,),
        )
        result = cli_sessions.poll(chat_id, str(runner), idle=idle, heartbeat=body)
        if previous and (previous["server_host"], previous["device_host"]) != (
            body.settings.server_host,
            body.settings.device_host,
        ):
            bus.publish("chat.updated", {"chat_id": chat_id})
        return result
    return cli_sessions.poll(chat_id, str(runner), idle=idle, heartbeat=body)


@router.delete("/sessions/{chat_id}", status_code=204)
async def disconnect(chat_id: str, runner: Runner, who: User) -> None:
    cli_sessions.device(who, chat_id, str(runner), renew=True)
    cli_sessions.disconnect(chat_id, str(runner))


@router.post("/sessions/{chat_id}/turns")
async def start(chat_id: str, body: cli_sessions.Prompt, runner: Runner, who: User) -> dict[str, Any]:
    config = cli_sessions.device(who, chat_id, str(runner))
    return cli_sessions.accept(chat_id, body.text, f"trn_{body.id.hex}", str(runner), config)


@router.post("/sessions/{chat_id}/turns/{turn_id}/events")
async def events(
    chat_id: str, turn_id: str, runner: Runner, who: User, body: cli_sessions.Events
) -> dict[str, int]:
    cli_sessions.device(who, chat_id, str(runner), renew=True)
    return {"ack": cli_sessions.ingest(chat_id, str(runner), turn_id, body)}


@router.post("/sessions/{chat_id}/turns/{turn_id}/tools")
async def call_tool(
    chat_id: str, turn_id: str, runner: Runner, who: User, body: cli_tools.ToolCall, request: Request
) -> dict[str, Any]:
    request.state.api_tool = body.tool
    throttle(f"cli-tool:{who.token_id}", 240, window=60)
    result = await cli_tools.invoke(who, chat_id, str(runner), turn_id, body)
    if result.get("isError"):
        request.state.api_rpc_outcome = "failed"
    return result


@router.post("/sessions/{chat_id}/turns/{turn_id}/outputs")
async def publish_output(
    chat_id: str, turn_id: str, runner: Runner, who: User, request: Request
) -> dict[str, Any]:
    tool = (
        "update_output" if request.headers.get("x-denkzeug-output-action") == "update" else "publish_output"
    )
    config = cli_sessions.active(who, chat_id, str(runner), turn_id)
    if not cli_tools.permitted(who, config, tool):
        raise HTTPException(403, "This device cannot publish Workspace outputs")
    async with _limiter():
        # Validate through the existing inline publication contract. The grant
        # is injected on the server and is never part of the external API.
        schema: dict[str, Any] = deepcopy(chat_outputs.PUBLISH_SCHEMA["oneOf"][1])
        schema["required"].remove("grant")
        del schema["properties"]["grant"]
        payload = await _payload(request, schema, chat_outputs.MAX_REQUEST_BYTES)
        required = {"output_id", "expected_revision"} if tool == "update_output" else set()
        if payload.keys() & {"output_id", "expected_revision"} != required:
            raise HTTPException(422, "Output action and revision fields do not match")
        config = cli_sessions.active(who, chat_id, str(runner), turn_id)
        if not cli_tools.permitted(who, config, tool):
            raise HTTPException(403, "The output grant was revoked")
        with chat_outputs.publication_grant(chat_id, turn_id) as grant:
            assert grant is not None
            output = await run_in_threadpool(chat_outputs.publish, {**payload, **grant})
    bus.publish(
        "chat.output.published",
        {"chat_id": chat_id, "output_id": output["id"], "revision": output["revision"]},
    )
    return output


@router.post("/sessions/{chat_id}/turns/{turn_id}/outputs/read")
async def read_output(
    chat_id: str, turn_id: str, runner: Runner, who: User, request: Request
) -> dict[str, Any]:
    schema: dict[str, Any] = deepcopy(chat_outputs.READ_SCHEMA)
    schema["required"] = []
    del schema["properties"]["grant"]
    del schema["properties"]["binary"]
    payload = await _payload(request, schema, 4096)
    config = cli_sessions.active(who, chat_id, str(runner), turn_id)
    if not cli_tools.permitted(who, config, "read_output"):
        raise HTTPException(403, "This device cannot read Workspace outputs")
    with chat_outputs.publication_grant(chat_id, turn_id) as grant:
        assert grant is not None
        result = await run_in_threadpool(chat_outputs.read, {**payload, **grant, "binary": True})
    cli_sessions.active(who, chat_id, str(runner), turn_id)
    return result


@router.post("/sessions/{chat_id}/v1/messages")
async def messages(
    chat_id: str, runner: Runner, turn: Turn, who: User, body: ModelRequest, request: Request
) -> StreamingResponse:
    throttle(f"cli-model:{who.token_id}", 120, window=60)
    config = cli_sessions.active(who, chat_id, str(runner), turn)
    _, _, models = await resolved_config(who, config)
    if body.model not in {model["id"] for model in models}:
        raise HTTPException(403, "This model is not available to the CLI agent")
    current = cli_sessions.active(who, chat_id, str(runner), turn)
    if current.get("model") != config.get("model"):
        raise HTTPException(409, "The agent model changed; reconnect to refresh it")
    if not isinstance(body.context.get("messages"), list):
        raise HTTPException(422, "The model context must contain a message list")
    # Deliberately do not forward client-supplied identity headers, URLs or options
    # that affect routing. The backend authenticates its own private gateway request.
    headers = {"Accept": "text/event-stream", **admin_headers()}
    if request.headers.get("x-denkzeug-explicit-off") == "1":
        headers["X-Denkzeug-Explicit-Off"] = "1"
    options = {
        k: v
        for k, v in body.options.items()
        if k in {"temperature", "maxTokens", "reasoning", "cacheRetention"}
    }
    options["sessionId"] = chat_id  # Cache identity is server-owned, not supplied by the device.
    client = shared()
    outbound = client.build_request(
        "POST",
        f"{gateway.base_url}/v1/messages",
        headers=headers,
        json={"model": body.model, "context": body.context, "options": options},
        timeout=120,
    )
    requested = options.get("reasoning")
    if requested is None and headers.get("X-Denkzeug-Explicit-Off") == "1":
        requested = "none"

    def record_failure(stage: Stage, *, provider: object = None, gateway_status: int | None = None) -> str:
        record = diagnostic(
            turn,
            body.model,
            requested,
            stage,
            bool(cli_sessions.timeline(turn).tools),
            provider=provider,
            gateway_status=gateway_status,
        )
        db.record_chat_model_diagnostic(turn, record)
        return failure_text(record)

    try:
        upstream = await client.send(outbound, stream=True, follow_redirects=False)
    except httpx.HTTPError as exc:
        record_failure("gateway")
        raise HTTPException(502, "The model gateway is unavailable") from exc
    if upstream.status_code != 200 or not upstream.headers.get("content-type", "").startswith(
        "text/event-stream"
    ):
        await upstream.aclose()
        record_failure("gateway", gateway_status=upstream.status_code)
        raise HTTPException(502, "The model gateway could not open a stream")

    async def stream() -> AsyncIterator[bytes]:
        terminal = False
        try:
            async for line in account_streams.guarded(
                upstream.aiter_lines(), who, allowed=lambda: cli_preferences.enabled(who.user_id)
            ):
                if not line.startswith("data: "):
                    continue
                try:
                    cli_sessions.active(who, chat_id, str(runner), turn)
                    event = json.loads(line[6:])
                except HTTPException:
                    return
                except ValueError:
                    break
                if not isinstance(event, dict):
                    break
                # Only project validated fields; raw provider diagnostics can
                # contain private context, internal addresses or credentials.
                event.pop("modelNotes", None)
                provider = event.pop("modelDiagnostic", None)
                terminal = terminal or event.get("type") in {"done", "error"}
                if event.get("type") in {"done", "error"} and isinstance(event.get("usage"), dict):
                    # Only the gateway can report provider usage; transcript writers
                    # cannot submit synthetic usage into the account's metrics.
                    fields = {"input", "output", "cacheRead", "cacheWrite", "totalTokens"}
                    usage = {
                        k: v
                        for k, v in event["usage"].items()
                        if k in fields and type(v) is int and 0 <= v <= 1_000_000_000
                    }
                    token_input = sum(usage.get(key, 0) for key in ("input", "cacheRead", "cacheWrite"))
                    story = cli_sessions.timeline(turn)
                    db.record_chat_progress(
                        turn,
                        {
                            "type": "usage",
                            "source": "cli-model",
                            "usage": usage,
                            "context": {
                                "model": body.model,
                                "source": "provider",
                                "input_tokens": token_input,
                            },
                        },
                        story.steps,
                        "",
                    )
                if event.get("type") == "error":
                    event["errorMessage"] = (
                        record_failure("provider", provider=provider)
                        if event.get("reason") != "aborted"
                        else "The model request was stopped."
                    )
                yield b"data: " + json.dumps(event).encode() + b"\n\n"
            if not terminal:
                record_failure("stream")
        except httpx.HTTPError:
            if not terminal:
                record_failure("stream")
            raise
        finally:
            await upstream.aclose()

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
    )
