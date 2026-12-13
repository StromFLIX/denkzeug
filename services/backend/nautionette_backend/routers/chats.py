"""Chats, the stream a chat answers with, and promoting one to a workflow."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from nautionette.ids import new_id
from opentelemetry import trace
from starlette.concurrency import run_in_threadpool

from .. import (
    access,
    agent_profiles,
    backup_runtime,
    catalog,
    chat_attachments,
    chat_branches,
    chat_drafts,
    chat_sessions,
    cli_sessions,
    model_health,
    model_tiers,
    project_changes,
    projects,
    provenance,
    workflow_task_titles,
)
from ..agent import (
    agent_job,
    promote_chat,
    summarise_for_title,
)
from ..background import is_draining, spawn
from ..chat_titles import rewrite_chat_title, title_context, title_messages
from ..config import settings
from ..conversations import (
    chat_snapshots,
    launch_next,
    reconcile_chat_agents,
    recover_failed_turn,
    run_turn,
    turn_events,
    turn_has_owner,
)
from ..db import db
from ..events import bus
from ..reasoning import InheritedEffort, ReasoningEffort, validate_effort
from ..runtime import runtime
from ..schemas import (
    ChatActivityResponse,
    ChatAttachmentResponse,
    ChatDraftResponse,
    ChatMessageAcceptedResponse,
    ChatMessageRequest,
    ChatNativeSessionEntriesResponse,
    ChatProjectChangesResponse,
    ChatPromoteResponse,
    ChatRecord,
    ChatsListResponse,
    ChatSnapshotEvent,
    ChatSnapshotResponse,
    ChatStopRequest,
    OkResponse,
)
from ..security import require_user
from .system import SSE_HEADERS

router = APIRouter(dependencies=[Depends(require_user)])


def _chat_or_404(chat_id: str) -> dict[str, Any]:
    chat = db.get_chat(chat_id)
    if not chat:
        raise HTTPException(status_code=404, detail="chat not found")
    return chat


def _effort(value: Any, model: dict[str, Any]) -> str | None:
    try:
        return validate_effort(value, model)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _timeout_exempt(payload: dict[str, Any]) -> bool:
    value = payload.get("timeout_exempt", False)
    if type(value) is not bool:
        raise HTTPException(422, "timeout_exempt must be a boolean")
    return value


@router.get("/api/chats")
async def list_chats(
    request: Request,
    archived: bool | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=200),
) -> ChatsListResponse:
    owner = access.human_id()
    if owner is None:
        raise HTTPException(403, "User account required")
    if getattr(request.state, "auth_session", None):
        archived = bool(archived)
    elif archived is not None:
        raise HTTPException(403, "The chat archive requires a signed-in user")
    if offset and not archived:
        raise HTTPException(422, "Offsets are supported only for archived chats")
    return ChatsListResponse(
        chats=[
            ChatRecord.model_validate(chat)
            for chat in db.list_chats(limit, owner_user_id=owner, archived=archived, offset=offset)
        ],
        activity=ChatActivityResponse.model_validate(db.chat_activity(owner_user_id=owner)),
        agent_usage_7d=db.recent_agent_usage(owner),
        archived_count=db.archived_chat_count(owner) if archived is not None else None,
    )


@router.post("/api/chats")
async def create_chat(request: Request, payload: dict[str, Any] = Body(default={})) -> ChatRecord:
    # Personal visibility affects implicit choices from the UI, not explicit
    # agent selections, automation, or the shared workspace default.
    who = access.principal()
    if who and getattr(request.state, "auth_session", None) and not payload.get("agent_id"):
        hidden_ids = agent_profiles.hidden_agent_ids(who.user_id)
        default_id = runtime("default_agent_id")
        if who.role == "admin":
            if "agent_id" not in payload and default_id in hidden_ids:
                payload = {**payload, "agent_id": None}
        elif hidden_ids:
            shared = access.visible("agent", agent_profiles.list_agents(include_system=False))
            visible = [agent for agent in shared if agent["id"] not in hidden_ids]
            if shared and not visible:
                raise HTTPException(409, "Show an agent in Saved agents to start a new chat")
            if visible:
                selected = next((agent for agent in visible if agent["id"] == default_id), visible[0])
                payload = {**payload, "agent_id": selected["id"]}
    return ChatRecord.model_validate(await new_chat(payload))


async def new_chat(
    payload: dict[str, Any],
    *,
    chat_id: str | None = None,
    owner_user_id: str | None = None,
    internal_system_agent: bool = False,
) -> dict[str, Any]:
    who = access.principal()
    if who is not None and not who.service and who.role != "admin":
        if set(payload) - {"title", "agent_id"}:
            raise HTTPException(403, "Member runtime overrides are not supported")
        selected_id = payload.get("agent_id")
        if not selected_id:
            shared = access.visible("agent", agent_profiles.catalog_entries()["agents"])
            if not shared:
                raise HTTPException(403, "Ask an administrator to share an agent with your account first")
            selected_id = next(
                (item["id"] for item in shared if item["id"] == runtime("default_agent_id")), shared[0]["id"]
            )
        access.require_resource("agent", selected_id)
        payload = {**payload, "agent_id": selected_id}
    selected = agent_profiles.for_chat(
        payload.get("agent_id", runtime("default_agent_id")), internal=internal_system_agent
    )
    overrides = {key: payload[key] for key in agent_profiles.CONFIG_KEYS if key in payload}
    for key in ("model", "agent_set"):
        if key in overrides and overrides[key] in (None, ""):
            del overrides[key]
    config = agent_profiles.resolve(overrides, {key: selected[key] for key in agent_profiles.CONFIG_KEYS})
    # The inherited model can be unset on a fresh installation. Explicit
    # profile model values still require a nonempty model identifier.
    inherited_unset = config.get("model") is None
    if inherited_unset:
        config.pop("model", None)
    config = agent_profiles.normalize(config)
    if inherited_unset:
        config["model"] = None
    if who is not None and not who.service and who.role != "admin":
        if config.get("agent_set") != "default":
            raise HTTPException(
                403, "Member conversations require the reviewed default container environment"
            )
        for project_id in config.get("project_ids") or []:
            access.require_resource("project", project_id)
        # Only explicitly shared tools from this saved profile are bridged.
        # Never inherit all tools, authoring-server authority or extensions.
        config["tools"] = access.member_tools(config.get("tools"), who.user_id)
        config["packages"] = []
    if config["reasoning_effort"] is not None:
        _effort(config["reasoning_effort"], await catalog.model_info(config["model"]))
    customized = payload.get("agent_customized", False)
    if type(customized) is not bool:
        raise HTTPException(422, "agent_customized must be a boolean")
    chat = db.create_chat(
        chat_id=chat_id,
        owner_user_id=owner_user_id,
        title=(payload.get("title") or "New chat").strip()[:120],
        agent_id=selected["agent_id"],
        agent_name=selected["agent_name"],
        agent_customized=customized or not agent_profiles.same_config(config, selected),
        timeout_exempt=_timeout_exempt(payload),
        **config,
    )
    if payload.get("title"):
        chat = db.update_chat(chat["id"], {"title": chat["title"]}) or chat
    bus.publish("chat.created", {"chat_id": chat["id"], "title": chat["title"]})
    return chat


@router.post("/api/chats/{chat_id}/branch")
async def branch_chat(chat_id: str) -> ChatRecord:
    _chat_or_404(chat_id)
    if db.one("SELECT id FROM chat_turns WHERE chat_id = ? AND state IN ('running', 'queued')", (chat_id,)):
        raise HTTPException(409, "Wait for the response and queued messages to finish before branching")
    try:
        # A broker crash can release the file lock while its container survives.
        # Reap orphan writers before snapshotting, as for resume and deletion.
        await reconcile_chat_agents(chat_id)
    except RuntimeError as exc:
        raise HTTPException(503, "Chat agent cleanup is still in progress; retry shortly") from exc
    try:
        chat = await run_in_threadpool(chat_branches.branch, chat_id)
    except RuntimeError as exc:
        raise HTTPException(409, "Wait for the active agent to finish before branching") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except (OSError, TimeoutError, subprocess.SubprocessError) as exc:
        raise HTTPException(503, "Could not copy chat state; check storage and retry") from exc
    bus.publish("chat.created", {"chat_id": chat["id"], "title": chat["title"]})
    return ChatRecord.model_validate(chat)


@router.patch("/api/chats/{chat_id}")
async def update_chat(chat_id: str, payload: dict[str, Any] = Body(default={})) -> ChatRecord:
    current = _chat_or_404(chat_id)
    if current.get("cli") and set(payload) - {"title"}:
        raise HTTPException(
            409, "Change the model in the terminal or start a new CLI session with a different agent"
        )
    fields: dict[str, Any] = {}
    if "timeout_exempt" in payload:
        fields["timeout_exempt"] = _timeout_exempt(payload)
    overrides = {key: payload[key] for key in agent_profiles.CONFIG_KEYS if key in payload}
    for key in ("model", "agent_set"):
        if key in overrides and overrides[key] in (None, ""):
            overrides[key] = runtime(agent_profiles.SETTING_KEYS[key])
    selected: dict[str, Any] | None = None
    if "agent_id" in payload:
        selected = agent_profiles.for_chat(payload["agent_id"])
        # Applying an agent is explicit and atomic. It never changes accepted turn jobs.
        fields.update(agent_id=selected["agent_id"], agent_name=selected["agent_name"])
        config = agent_profiles.resolve(overrides, {key: selected[key] for key in agent_profiles.CONFIG_KEYS})
    else:
        config = overrides
        if "model" in config and config["model"] != current.get("model") and "reasoning_effort" not in config:
            config["reasoning_effort"] = None
    normalized = agent_profiles.normalize(config)
    fields.update(normalized)
    if selected is not None:
        fields["agent_customized"] = not agent_profiles.same_config(normalized, selected)
    elif normalized and not agent_profiles.same_config({**current, **normalized}, current):
        # Never recover membership just by undoing an override: only the latest
        # explicit agent selection defines the person this chat belongs to.
        fields["agent_customized"] = True
    if fields.get("reasoning_effort") is not None:
        model = fields.get("model", current.get("model")) or runtime("default_model")
        _effort(fields["reasoning_effort"], await catalog.model_info(model))
    if "title" in payload:
        fields["title"] = (payload.get("title") or "Untitled").strip()[:120]
    chat = db.update_chat(chat_id, fields)
    if chat is None:
        raise HTTPException(404, f"Chat {chat_id!r} not found")
    bus.publish("chat.updated", {"chat_id": chat_id})
    return ChatRecord.model_validate(chat)


@router.post("/api/chats/{chat_id}/title/regenerate")
async def regenerate_title(chat_id: str) -> ChatRecord:
    chat = _chat_or_404(chat_id)
    messages = title_messages(chat_id)
    if not messages:
        raise HTTPException(400, "This chat has no conversation to generate a title from")
    try:
        changed = await rewrite_chat_title(
            chat_id,
            title_context(messages),
            chat.get("model") or runtime("default_model"),
            chat["title"],
            explicit=True,
        )
    except Exception as exc:
        raise HTTPException(502, "Could not regenerate the title; try again shortly") from exc
    if not changed:
        raise HTTPException(409, "The title changed while generating; your newer title was kept")
    return ChatRecord.model_validate(_chat_or_404(chat_id))


@router.get("/api/chats/{chat_id}")
async def get_chat(chat_id: str) -> ChatSnapshotResponse:
    _chat_or_404(chat_id)
    return ChatSnapshotResponse.model_validate(db.chat_snapshot(chat_id))


@router.get("/api/chats/{chat_id}/draft")
def get_draft(chat_id: str) -> ChatDraftResponse:
    _chat_or_404(chat_id)
    return ChatDraftResponse.model_validate(chat_drafts.read(chat_id))


@router.put("/api/chats/{chat_id}/draft")
def save_draft(chat_id: str, payload: dict[str, Any] = Body(...)) -> ChatDraftResponse:
    _chat_or_404(chat_id)
    return ChatDraftResponse.model_validate(chat_drafts.save(chat_id, payload))


@router.get("/api/chats/{chat_id}/project-changes")
def get_project_changes(chat_id: str) -> ChatProjectChangesResponse:
    return ChatProjectChangesResponse.model_validate(project_changes.chat_changes(_chat_or_404(chat_id)))


@router.patch("/api/chats/{chat_id}/read-state")
async def update_read_state(chat_id: str, payload: dict[str, Any] = Body(...)) -> ChatRecord:
    _chat_or_404(chat_id)
    if "unread" in payload:
        if type(payload["unread"]) is not bool:
            raise HTTPException(status_code=422, detail="unread must be a boolean")
        changed = db.set_chat_read_state(chat_id, unread=payload["unread"])
    else:
        if (
            type(payload.get("revision")) is not int
            or payload["revision"] < 0
            or "message_id" not in payload
            or (payload["message_id"] is not None and not isinstance(payload["message_id"], str))
            or type(payload.get("clear_manual", False)) is not bool
        ):
            raise HTTPException(
                status_code=422, detail="Provide message_id, revision and optional clear_manual"
            )
        try:
            changed = db.set_chat_read_state(
                chat_id,
                message_id=payload["message_id"],
                revision=payload["revision"],
                clear_manual=payload.get("clear_manual", False),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if changed:
        bus.publish("chat.read", {"chat_id": chat_id})
    return ChatRecord.model_validate(_chat_or_404(chat_id))


@router.head("/api/chats/{chat_id}/stream", include_in_schema=False)
async def probe_chat_stream(chat_id: str) -> Response:
    """Authenticate and check existence without serializing chat history."""
    _chat_or_404(chat_id)
    return Response(status_code=204, headers=SSE_HEADERS)


class ChatSnapshotStream(StreamingResponse):
    media_type = "text/event-stream"


@router.get(
    "/api/chats/{chat_id}/stream",
    response_class=ChatSnapshotStream,
    responses={200: {"model": ChatSnapshotEvent, "description": "Server-sent chat snapshot frames."}},
)
async def subscribe_chat(chat_id: str) -> StreamingResponse:
    _chat_or_404(chat_id)
    from ..account_streams import guarded

    return ChatSnapshotStream(guarded(chat_snapshots(chat_id), access.principal()), headers=SSE_HEADERS)


@router.delete("/api/chats/{chat_id}")
async def delete_chat(chat_id: str) -> OkResponse:
    _chat_or_404(chat_id)
    if db.one("SELECT id FROM chat_turns WHERE chat_id = ? AND state = 'running'", (chat_id,)):
        raise HTTPException(409, "Stop the active response before deleting this chat")
    await reconcile_chat_agents(chat_id)
    # Fence a submission that arrived while broker cleanup yielded.
    if db.one("SELECT id FROM chat_turns WHERE chat_id = ? AND state = 'running'", (chat_id,)):
        raise HTTPException(409, "Stop the active response before deleting this chat")
    try:
        chat_sessions.delete(chat_id)
    except RuntimeError as exc:
        raise HTTPException(409, "Chat session cleanup is still in progress; retry shortly") from exc
    db.delete_chat(chat_id)
    bus.publish("chat.deleted", {"chat_id": chat_id})
    return OkResponse()


@router.get("/api/chats/{chat_id}/session/entries")
def native_session_entries(
    chat_id: str, after: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100)
) -> ChatNativeSessionEntriesResponse:
    _chat_or_404(chat_id)
    try:
        return ChatNativeSessionEntriesResponse.model_validate(chat_sessions.entries(chat_id, after, limit))
    except (ValueError, OSError) as exc:
        raise HTTPException(422, "Cannot read native session at this cursor") from exc


@router.post("/api/chats/{chat_id}/images", include_in_schema=False)
@router.post("/api/chats/{chat_id}/attachments")
async def upload_attachment(
    chat_id: str, request: Request, name: str = "attachment"
) -> ChatAttachmentResponse:
    _chat_or_404(chat_id)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > chat_attachments.MAX_FILE_BYTES:
            raise HTTPException(413, "Files must be at most 5 MiB each")
        data.extend(chunk)
    return ChatAttachmentResponse.model_validate(
        await run_in_threadpool(
            chat_attachments.store_attachment,
            chat_id,
            bytes(data),
            request.headers.get("content-type", ""),
            name,
        )
    )


@router.get("/api/chats/{chat_id}/images/{image_id}", include_in_schema=False)
@router.get("/api/chats/{chat_id}/attachments/{image_id}")
def get_attachment(chat_id: str, image_id: str) -> Response:
    image = db.one(
        "SELECT data, name, mime_type FROM chat_images WHERE id = ? AND chat_id = ?", (image_id, chat_id)
    )
    if not image:
        raise HTTPException(404, "Attachment not found")
    return Response(
        image["data"],
        media_type=image["mime_type"],
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            **(
                {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(image['name'], safe='')}"}
                if not chat_attachments.is_image(image)
                else {}
            ),
        },
    )


@router.delete("/api/chats/{chat_id}/images/{image_id}", include_in_schema=False)
@router.delete("/api/chats/{chat_id}/attachments/{image_id}")
def discard_attachment(chat_id: str, image_id: str) -> OkResponse:
    _chat_or_404(chat_id)
    db.execute(
        "DELETE FROM chat_images WHERE id = ? AND chat_id = ? AND message_id IS NULL AND NOT EXISTS "
        "(SELECT 1 FROM chat_drafts d, json_each(d.attachment_ids) a "
        "WHERE d.chat_id = chat_images.chat_id AND a.value = chat_images.id)",
        (image_id, chat_id),
    )
    return OkResponse()


@router.post(
    "/api/chats/{chat_id}/messages",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}},
        202: {"model": ChatMessageAcceptedResponse, "description": "Message accepted or already submitted."},
    },
)
async def send_message(chat_id: str, request: Request, body: ChatMessageRequest) -> Response:
    payload = body.model_dump(exclude_unset=True)
    # A delegated agent can also reach this route. Only a signed-in human may
    # opt a turn into its owner's private dream; never take identity from payload.
    session = getattr(request.state, "auth_session", None)
    if _chat_or_404(chat_id).get("cli"):
        return _message_accepted(cli_sessions.browser_prompt(chat_id, payload))
    return await submit_message(
        chat_id,
        payload,
        stream="application/json" not in request.headers.get("accept", ""),
        dream_owner_id=session["user_id"] if session else None,
    )


def _message_accepted(result: dict[str, object]) -> JSONResponse:
    accepted = ChatMessageAcceptedResponse.model_validate(result)
    return JSONResponse(accepted.model_dump(mode="json", exclude_unset=True), status_code=202)


def _require_chat_admission(*, continuation: bool = False) -> None:
    backup_runtime.require_open(continuation=continuation)
    if is_draining():
        raise HTTPException(
            503,
            "Backend is draining active chat turns for restart; retry shortly.",
            headers={"Retry-After": "5"},
        )


async def submit_message(
    chat_id: str,
    payload: dict[str, Any],
    *,
    stream: bool = False,
    dream_owner_id: str | None = None,
    sender: dict[str, Any] | None = None,
    origin: dict[str, Any] | None = None,
    delegation: str | None = None,
    model_override: str | None = None,
    reasoning_effort_override: ReasoningEffort | None | InheritedEffort = InheritedEffort.INHERIT,
    select_tools: Callable[[list[str] | None], list[str] | None] | None = None,
    before_accept: Callable[[dict[str, Any]], None] | None = None,
    cli_restricted: bool = False,
) -> Response:
    """Submit through the normal chat pipeline, including its durable follow-up queue."""
    access.require_owner_execution("chats", chat_id)
    workflow_continuation = bool(
        origin and origin.get("kind") == "workflow" and origin.get("relation") in {"call", "recall"}
    )
    _require_chat_admission(continuation=workflow_continuation)
    chat = _chat_or_404(chat_id)
    if chat.get("cli"):
        raise HTTPException(409, "Only the connected CLI can execute this chat")
    if not isinstance(payload.get("text", ""), str):
        raise HTTPException(422, "text must be a string")
    text = payload.get("text", "").strip()
    attachment_ids = chat_attachments.attachment_ids(payload.get("attachment_ids", []))
    if not text and not attachment_ids:
        raise HTTPException(status_code=400, detail="text or an attachment is required")
    chat_model = chat.get("model") or runtime("default_model")
    model_id = model_override or chat_model
    tools = chat.get("tools")
    if select_tools is not None:
        tools = select_tools(tools)
    has_images = any(
        chat_attachments.is_image(
            db.one("SELECT mime_type FROM chat_images WHERE id = ? AND chat_id = ?", (attachment_id, chat_id))
            or {}
        )
        for attachment_id in attachment_ids
    )
    # Direct API clients must receive the same capability checks as the UI, even
    # after a backend restart before anyone has opened the model picker.
    with trace.get_tracer(__name__).start_as_current_span(
        "chat.admission.model_catalog", record_exception=False
    ):
        resolved_model = await model_tiers.resolve_selection(model_id)
        if resolved_model["is_tier"]:
            sticky_model = model_tiers.sticky_failover_model(chat_id, resolved_model["requested"])
            sticky_selection = model_tiers.apply_sticky_failover(
                resolved_model, sticky_model, require_images=has_images
            )
            # A previous failover must not silently drop a new explicit effort.
            if (
                resolved_model.get("benchmark_routing")
                or not isinstance(reasoning_effort_override, str)
                or reasoning_effort_override in (sticky_selection["model_info"].get("reasoning_efforts", []))
            ):
                resolved_model = sticky_selection
        model_info = resolved_model["model_info"]
    effective_model_id = resolved_model["primary_model"]
    if model_override is not None and not model_info:
        raise HTTPException(422, "Unknown model ID; choose a model from the configured catalog")
    raw_effort = chat.get("reasoning_effort") if model_id == chat_model else None
    automatic_effort = None
    if resolved_model.get("benchmark_routing"):
        # The benchmark score applies only at the winning effort. Existing
        # overrides remain saved but do not alter a benchmark-routed turn.
        automatic_effort = resolved_model.get("automatic_reasoning_effort")
        effort = _effort(automatic_effort, model_info)
    elif reasoning_effort_override is not InheritedEffort.INHERIT:
        effort = _effort(reasoning_effort_override, model_info)
    elif resolved_model.get("sticky_failover"):
        try:
            effort = validate_effort(raw_effort, model_info)
        except ValueError:
            effort = None
    else:
        if raw_effort is None:
            automatic_effort = resolved_model.get("automatic_reasoning_effort")
        effort = _effort(automatic_effort if automatic_effort is not None else raw_effort, model_info)
    if has_images and model_info.get("supports_images") is False:
        reason = model_info.get("image_support_reason") or "This model is text-only."
        raise HTTPException(422, f"{reason} Choose an image-capable model/API route to send images.")

    has_history = bool(db.one("SELECT id FROM messages WHERE chat_id = ? LIMIT 1", (chat_id,)))
    message_id = payload.get("message_id") or new_id("trn", 32)
    if not isinstance(message_id, str) or len(message_id) > 128:
        raise HTTPException(status_code=400, detail="message_id must be a string of at most 128 characters")
    existing = db.one("SELECT meta FROM messages WHERE id = ?", (message_id,))
    default_selection = (
        json.loads(existing["meta"]).get("project_ids", []) if existing else chat["project_ids"]
    )
    project_ids = [] if cli_restricted else payload.get("project_ids", default_selection)
    if not existing:
        project_ids = projects.selection(project_ids)
    # Model discovery above may have yielded while a shutdown signal arrived.
    # From this fence through job persistence/task registration there is no await.
    _require_chat_admission(continuation=workflow_continuation)
    if before_accept:
        before_accept(chat)
    current_run = db.workflow_chat_state(chat_id)
    if not existing and current_run and current_run["status"] in {"running", "healing", "finishing"}:
        raise HTTPException(409, "Follow-up messages open when the run ends.")
    try:
        user_message, created = db.accept_chat_message(
            chat_id,
            text,
            message_id,
            project_ids,
            queue=payload.get("queue") is True,
            attachment_ids=attachment_ids,
            sender=sender,
            origin=origin,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except sqlite3.IntegrityError as exc:
        raise HTTPException(status_code=409, detail="This chat is still answering; retry shortly.") from exc
    if (
        created
        and chat["title_state"] == "provisional"
        and chat["title"] in {"New chat", ""}
        and not has_history
    ):
        workflow = origin.get("workflow") if origin and origin.get("kind") == "workflow" else None
        title_source = text or "File attachment"
        if workflow:
            preview = workflow_task_titles.fallback_title(workflow)
            title_source = workflow_task_titles.title_input(workflow, title_source)
        else:
            preview = summarise_for_title(title_source)
        changed = db.execute(
            "UPDATE chats SET title = ? WHERE id = ? AND title_revision = ? AND title_state = 'provisional'",
            (preview, chat_id, chat["title_revision"]),
        ).rowcount
        if changed:
            spawn(
                rewrite_chat_title(chat_id, title_source[:12000], effective_model_id, preview),
                name=f"chat-title-{chat_id}",
                backup_work=True,
            )

    job = agent_job(
        prompt=text,
        mode="interactive",
        agent_set="default" if cli_restricted else chat["agent_set"],
        model=effective_model_id,
        tools=tools,
        run_id=f"chat-{chat_id}",
        timeout_seconds=settings.agent_run_timeout_seconds,
    )
    if origin:
        job["origin"] = origin
        job["prompt"] = provenance.context(origin) + text
    elif sender:
        job["prompt"] = f"Message from agent {sender['name']} ({sender['id']}), not the human user:\n\n{text}"
    if chat.get("system_prompt"):
        # Persona instructions supplement, never replace, the app's operating rules.
        job["system_prompt"] += "\n\nAgent instructions:\n" + chat["system_prompt"]
    if chat.get("tool_exposure") is not None:
        job["tool_exposure"] = chat["tool_exposure"]
    job.update(
        chat_id=chat_id,
        turn_id=message_id,
        agent_id=chat.get("agent_id"),
        agent_name=chat.get("agent_name"),
        delegation=delegation,
        timeout_exempt=chat["timeout_exempt"],
        project_ids=project_ids,
        packages=[] if cli_restricted else chat.get("packages", []),
        cli_restricted=cli_restricted,
        attachments=user_message["meta"].get("attachments", []),
        supports_images=model_info.get("supports_images"),
        model_api=model_info.get("api"),
        model_limits={
            "context_window": model_info.get("context_length"),
            "max_input_tokens": model_info.get("max_input_tokens"),
            "max_output_tokens": model_info.get("max_output_tokens"),
        },
        reasoning_effort=effort,
        model_reasoning={
            "supported": model_info.get("supports_reasoning"),
            "efforts": model_info.get("reasoning_efforts", []),
            "format": model_info.get("reasoning_format", "openai"),
            **({"tier_auto": True} if automatic_effort is not None else {}),
        },
        **(
            {
                "model_tier": {
                    "selection": resolved_model["requested"],
                    "integration": resolved_model["integration"],
                    "integration_label": resolved_model.get("integration_label"),
                    "tier": resolved_model["tier"],
                    "tier_label": resolved_model.get("tier_label"),
                    "primary_model": effective_model_id,
                    "tier_primary_model": resolved_model.get("tier_primary_model") or effective_model_id,
                    "sticky_failover": bool(resolved_model.get("sticky_failover")),
                },
                "model_fallbacks": [
                    {
                        "id": fb["id"],
                        "name": fb["name"],
                        "api": fb.get("api") or "openai-completions",
                        "supports_images": fb.get("supports_images"),
                        **(
                            {"reasoning_effort": fb["automatic_reasoning_effort"]}
                            if "automatic_reasoning_effort" in fb
                            else {}
                        ),
                        "limits": {
                            "context_window": fb.get("context_length"),
                            "max_input_tokens": fb.get("max_input_tokens"),
                            "max_output_tokens": fb.get("max_output_tokens"),
                        },
                        "reasoning": {
                            "supported": fb.get("supports_reasoning"),
                            "efforts": fb.get("reasoning_efforts", []),
                            "format": fb.get("reasoning_format", "openai"),
                        },
                    }
                    for fb in resolved_model["fallbacks"]
                ],
            }
            if resolved_model["is_tier"]
            else {}
        ),
    )
    model_health.apply_adaptive_fallback_to_job(job)
    if dream_owner_id and chat.get("agent_id"):
        job["dream_owner_id"] = dream_owner_id
    if project_ids:
        selected_projects = [
            db.one("SELECT * FROM projects WHERE id = ?", (project_id,)) for project_id in project_ids
        ]
        job["system_prompt"] += (
            "\nSelected writable per-chat Git worktrees (all other projects are unavailable):\n"
            + "\n".join(
                f"- {project['full_name']}: /projects/{project['id']}"
                for project in selected_projects
                if project
            )
            + "\nThese persistent worktrees belong to this chat and start with detached HEAD, "
            "without creating branches. "
            "Other chats have separate working files and HEADs. Preserve uncommitted work and local commits; "
            "never reset or overwrite them by default. Stay detached unless the user asks for a branch. "
            "Worktrees start from the local clone. Use Git directly with the configured HTTPS origin. "
            "The credential helper supplies repository-scoped GitHub App tokens for this turn; "
            "they expire within one hour and renew automatically during an active turn, "
            "including long-running sessions. "
            "The project token is configured for Git, not automatically for gh, curl, or MCP GitHub tools. "
            "A GitHub API or MCP 403 does not establish that Git push lacks write access. "
            "Commit and push when the user's task calls for it. From detached HEAD use "
            "git push origin HEAD:refs/heads/<target-branch>, choosing the target from the user's request. "
            "Ask if the target is unclear. Never force-push to resolve concurrent changes; "
            "fetch and reconcile them. Respect branch protection and report push failures. "
            "Do not print or persist credentials."
        )

    # A retry can repair a process exit between acceptance and job persistence.
    if created or db.one(
        "SELECT id FROM chat_turns WHERE id = ? AND job IS NULL AND state IN ('running', 'queued')",
        (message_id,),
    ):
        db.execute("UPDATE chat_turns SET job = ? WHERE id = ?", (json.dumps(job), message_id))
        if not user_message["meta"].get("queued"):
            spawn(run_turn(message_id, chat_id, job), name=f"chat-{message_id}", chat_turn=True)
        else:
            launch_next(chat_id)
        bus.publish("chat.message", {"chat_id": chat_id})
    if payload.get("queue") is True or not stream:
        return _message_accepted({"message": user_message, "turn_id": message_id})
    from ..account_streams import guarded

    return StreamingResponse(
        guarded(turn_events(message_id), access.principal()),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/api/chats/{chat_id}/stop")
async def stop_chat(chat_id: str, payload: ChatStopRequest = Body(...)) -> ChatSnapshotResponse:
    chat = _chat_or_404(chat_id)
    turn_id = payload.turn_id
    if not isinstance(turn_id, str) or not turn_id:
        raise HTTPException(status_code=422, detail="turn_id is required")
    if not db.stop_chat_turn(chat_id, turn_id):
        raise HTTPException(status_code=409, detail="This turn is no longer running")
    if chat.get("cli"):
        cli_sessions.stopped(chat_id, turn_id)
    elif not turn_has_owner(turn_id):
        # A previous owner may have died inside finalization. There is no live
        # controller to consume stop_requested in that case. Confirm exact-agent
        # cleanup and settle the durable checkpoint instead of waiting forever.
        await recover_failed_turn(turn_id, chat_id, RuntimeError("Chat turn has no live owner"))
    return ChatSnapshotResponse.model_validate(db.chat_snapshot(chat_id))


@router.post("/api/chats/{chat_id}/queue/resume")
async def resume_chat_queue(chat_id: str) -> ChatSnapshotResponse:
    _require_chat_admission()
    if _chat_or_404(chat_id).get("cli"):
        raise HTTPException(409, "Reconnect the CLI to continue this chat")
    if db.one("SELECT 1 FROM chat_turns WHERE chat_id = ? AND state = 'running'", (chat_id,)):
        raise HTTPException(status_code=409, detail="Wait for the current turn to stop")
    db.execute("UPDATE chats SET queue_paused = 0 WHERE id = ?", (chat_id,))
    launch_next(chat_id)
    return ChatSnapshotResponse.model_validate(db.chat_snapshot(chat_id))


@router.delete("/api/chats/{chat_id}/queue/{message_id}")
async def discard_queued_message(chat_id: str, message_id: str) -> ChatSnapshotResponse:
    _chat_or_404(chat_id)
    removed = db.execute(
        "DELETE FROM messages WHERE id = ? AND chat_id = ? "
        "AND EXISTS (SELECT 1 FROM chat_turns WHERE id = ? AND state = 'queued') "
        "AND NOT EXISTS (SELECT 1 FROM chat_turns WHERE chat_id = ? AND state = 'running')",
        (message_id, chat_id, message_id, chat_id),
    ).rowcount
    if not removed:
        raise HTTPException(status_code=409, detail="Stop the chat before removing a queued message")
    bus.publish("chat.queue.changed", {"chat_id": chat_id})
    return ChatSnapshotResponse.model_validate(db.chat_snapshot(chat_id))


@router.post("/api/chats/{chat_id}/promote")
@backup_runtime.admitted
async def promote(chat_id: str) -> ChatPromoteResponse:
    chat = _chat_or_404(chat_id)
    if chat.get("cli"):
        raise HTTPException(409, "Continue in a hosted branch before promoting to a workflow")
    messages = db.list_messages(chat_id)
    if not messages:
        raise HTTPException(status_code=400, detail="nothing to promote yet")
    bus.publish("promote.start", {"chat_id": chat_id})
    published = await promote_chat(chat, messages)
    db.execute("UPDATE chats SET promoted_to = ? WHERE id = ?", (published["name"], chat_id))
    bus.publish("promote.completed", {"chat_id": chat_id, "workflow": published["name"]})
    return ChatPromoteResponse.model_validate(published)
