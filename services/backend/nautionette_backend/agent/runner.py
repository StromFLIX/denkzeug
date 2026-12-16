"""Running one agent call.

Every agent call is one container run. Nothing is remembered inside the
container, so the history the model sees is exactly what we hand over here.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal, NotRequired, TypedDict

from nautionette.agent_limits import chat_timeout_exempt

from .. import artcraft, chat_attachments, chat_outputs, gateway_auth, mcp_selection, pi_packages
from ..agent_prompts import CHAT_SYSTEM_PROMPT
from ..clients import broker, gateway
from ..config import settings
from .timing import ActivityTiming

MAX_HISTORY_MESSAGES = 200
# Characters of transcript handed to a cold container. Overridable in settings;
# ~200k chars is roughly 50k tokens, which every current model has room for.
DEFAULT_HISTORY_CHARS = 200_000
MAX_MESSAGE_CHARS = 16_000
TOOL_RESULT_CHARS = 4_000
MAX_MODEL_NOTES = 24
MODEL_NOTE_CHARS = 4_000


class ModelNoteStep(TypedDict):
    kind: Literal["model-note"]
    id: str
    text: str


class TextStep(TypedDict):
    kind: Literal["text"]
    text: str


class ToolStep(TypedDict):
    kind: Literal["tool"]
    id: str
    name: str
    args: Any
    ok: bool | None
    result: str
    started_at: NotRequired[float]
    finished_at: NotRequired[float]
    duration_ms: NotRequired[int]
    interrupted: NotRequired[bool]
    progress: NotRequired[str]
    app: NotRequired[Any]
    app_error: NotRequired[Any]


class CompactionStep(TypedDict):
    kind: Literal["compaction"]
    state: NotRequired[Any]
    tokens_before: NotRequired[Any]
    aborted: NotRequired[Any]
    error: NotRequired[Any]


class RecoveryStep(TypedDict):
    kind: Literal["recovery"]
    attempt: Any
    max_attempts: Any
    message: str
    detail: NotRequired[str]
    fallback_model: NotRequired[str]


TimelineStep = TextStep | ToolStep | CompactionStep | RecoveryStep | ModelNoteStep


class HistoryMessage(TypedDict):
    role: str
    content: str
    attachments: NotRequired[list[dict[str, Any]]]


class AgentCallResult(TypedDict):
    ok: bool
    text: str
    output: Any
    error: str | None
    tools: list[str]
    usage: NotRequired[Any]


class Timeline:
    """The ordered story of one answer: the prose, and the tool calls between it.

    Kept so a reloaded chat shows the same interleaving the live stream did.
    """

    def __init__(self) -> None:
        self.steps: list[TimelineStep] = []
        self.timing = ActivityTiming()
        self._tool_started: dict[str, float] = {}
        self._notes: dict[str, ModelNoteStep] = {}

    def add_text(self, text: str) -> None:
        if not text:
            return
        if self.steps and self.steps[-1]["kind"] == "text":
            self.steps[-1]["text"] += text
        else:
            self.steps.append({"kind": "text", "text": text})

    def add_model_note(self, note_id: object, text: object, *, replace: bool = False) -> None:
        if not isinstance(note_id, str) or not 1 <= len(note_id) <= 64 or not isinstance(text, str):
            return
        step: ModelNoteStep | None = self._notes.get(note_id)
        if step is None:
            if not text.strip() or len(self._notes) >= MAX_MODEL_NOTES:
                return
            step = {"kind": "model-note", "id": note_id, "text": ""}
            self._notes[note_id] = step
            self.steps.append(step)
        step["text"] = (("" if replace else step["text"]) + text)[:MODEL_NOTE_CHARS]

    def update_tool(self, call_id: object, text: object) -> None:
        if isinstance(call_id, str) and isinstance(text, str) and text.strip():
            step = self._pending(call_id)
            if step is not None and not step.get("interrupted"):
                step["progress"] = text[:TOOL_RESULT_CHARS]

    def start_tool(self, event: dict[str, Any]) -> ToolStep:
        step: ToolStep = {
            "kind": "tool",
            "id": event.get("id") or f"call-{len(self.steps)}",
            "name": event.get("name") or "?",
            "args": event.get("args"),
            "ok": None,
            "result": "",
            "started_at": time.time(),
        }
        self._tool_started[step["id"]] = time.monotonic()
        self.steps.append(step)
        return step

    def finish_tool(self, event: dict[str, Any]) -> None:
        step = self._pending(event.get("id"))
        if step is None:
            step = self.start_tool(event)
            # A missing start event must not invent a zero-length measurement.
            self._tool_started.pop(step["id"], None)
            step.pop("started_at", None)
        self._finish_tool_clock(step)
        step.pop("progress", None)
        step["ok"] = not event.get("error")
        step["result"] = (event.get("result") or "")[:TOOL_RESULT_CHARS]
        if event.get("app"):
            step["app"] = event["app"]
        if event.get("app_error"):
            step["app_error"] = event["app_error"]

    def _finish_tool_clock(self, step: ToolStep) -> None:
        start = self._tool_started.pop(step["id"], None)
        step["finished_at"] = time.time()
        if start is not None:
            step["duration_ms"] = round(max(0, time.monotonic() - start) * 1000)

    def stop_tools(self) -> None:
        for step in self.steps:
            if step["kind"] == "tool" and step["ok"] is None and "finished_at" not in step:
                self._finish_tool_clock(step)
                step["interrupted"] = True

    def observe(self, event: dict[str, Any]) -> None:
        self.timing.observe(event, bool(self._tool_started))
        if self.timing.stopped:
            self.stop_tools()

    def _pending(self, call_id: str | None) -> ToolStep | None:
        for step in reversed(self.steps):
            if step["kind"] != "tool" or step["ok"] is not None:
                continue
            if call_id is None or step["id"] == call_id:
                return step
        return None

    @property
    def text(self) -> str:
        return "".join(str(s["text"]) for s in self.steps if s["kind"] == "text").strip()

    @property
    def tools(self) -> list[str]:
        return [s["name"] for s in self.steps if s["kind"] == "tool"]


def build_history(
    messages: list[dict[str, Any]], max_chars: int = DEFAULT_HISTORY_CHARS
) -> list[HistoryMessage]:
    """Trim a transcript to something a cold container can be handed."""
    trimmed = [m for m in messages if m.get("role") in {"user", "assistant"}]
    trimmed = trimmed[-MAX_HISTORY_MESSAGES:]
    total = 0
    out: list[HistoryMessage] = []
    remaining_attachments = 4  # Current-turn files are separate; bound replay bytes and context.
    for message in reversed(trimmed):
        content = (message.get("content") or "")[:MAX_MESSAGE_CHARS]
        attachments = (message.get("meta") or {}).get("attachments", []) if message["role"] == "user" else []
        included = attachments[-remaining_attachments:] if remaining_attachments else []
        # File bytes are not model context, only their names/paths; images cost visual context.
        total += len(content) + sum(8000 if chat_attachments.is_image(item) else 512 for item in included)
        if total > max_chars:
            break
        remaining_attachments -= len(included)
        if len(included) < len(attachments):
            content += f"\n[{len(attachments) - len(included)} older attachment(s) omitted from context]"
        entry: HistoryMessage = {"role": message["role"], "content": content}
        if included:
            entry["attachments"] = included
        out.append(entry)
    return list(reversed(out))


def agent_job(
    *,
    prompt: str,
    mode: str = "interactive",
    system_prompt: str | None = None,
    history: list[dict[str, Any]] | None = None,
    output_schema: dict[str, Any] | None = None,
    agent_set: str | None = None,
    model: str | None = None,
    tools: list[str] | None = None,
    run_id: str = "",
    timeout_seconds: int = 900,
) -> dict[str, Any]:
    from ..runtime import runtime

    return {
        "mode": mode,
        "prompt": prompt,
        "system_prompt": system_prompt or CHAT_SYSTEM_PROMPT,
        "history": history or [],
        "output_schema": output_schema,
        "agent_set": agent_set or settings.default_agent_set,
        "model": model or runtime("default_model"),
        # None means every federated tool; a list narrows the agent to those names.
        "tools": tools,
        "run_id": run_id,
        "timeout_seconds": timeout_seconds,
    }


async def stream_agent(job: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
    # Resolve private configuration only in the outgoing call, never in persisted
    # jobs/history, profile snapshots or public API responses.
    from ..db import db

    owner = None
    if job.get("chat_id"):
        owner = db.one(
            "SELECT u.id,u.role,u.status FROM chats c JOIN auth_users u ON u.id=c.owner_user_id WHERE c.id=?",
            (job["chat_id"],),
        )
    elif job.get("run_id"):
        owner = db.one(
            "SELECT u.id,u.role,u.status FROM runs r JOIN auth_users u ON u.id=r.owner_user_id "
            "WHERE r.workflow_id=? OR r.run_id=? LIMIT 1",
            (job["run_id"], job["run_id"]),
        )
    if owner is None and (origin := job.get("origin", {})).get("kind") == "workflow":
        owner = db.one(
            "SELECT u.id,u.role,u.status FROM access_resources r JOIN auth_users u "
            "ON u.id=r.owner_user_id WHERE r.kind='workflow' AND r.resource_id=?",
            (origin.get("workflow"),),
        )
    if owner is None and not job.get("chat_id"):
        from ..access import human_id

        user_id = human_id()
        if not user_id:
            state = db.one("SELECT legacy_owner FROM access_state WHERE id=1")
            user_id = state["legacy_owner"] if state else None
        if user_id:
            owner = db.one("SELECT id,role,status FROM auth_users WHERE id=?", (user_id,))
    if owner and owner["status"] != "active":
        raise PermissionError("The runtime owner is not active")
    member = bool(owner and owner["role"] != "admin")
    if member and (job.get("agent_set") or settings.default_agent_set) != "default":
        raise PermissionError("This container environment is administrator-only")
    # Account authority is resolved here, never trusted from a saved job or a
    # browser payload. Shared member conversations do not imply local code or
    # control-plane access. Full coding remains an administrator capability.
    from ..access import member_tools
    from ..runtime import runtime

    selected_tools = member_tools(job.get("tools"), owner["id"]) if member else job.get("tools")
    restricted = member or bool(job.get("cli_restricted"))
    outgoing = {
        **job,
        "member_mode": restricted,
        "tools": selected_tools,
        "artcraft": [] if restricted else artcraft.for_run(),
        "mcp_targets": await mcp_selection.for_run(selected_tools),
    }
    if job.get("chat_id"):
        # Snapshot workspace settings at launch, including for existing and queued chats.
        outgoing["compaction"] = {
            "enabled": runtime("compaction_enabled"),
            "reserveTokens": runtime("compaction_reserve_tokens"),
            "keepRecentTokens": runtime("compaction_keep_recent_tokens"),
        }
    if restricted:
        # Shared member and CLI-delegated conversations use the reviewed direct-only runtime.
        outgoing.update(packages=[], project_credentials=[], package_runtime=[])
        outgoing.pop("tool_exposure", None)
    elif job.get("packages"):
        outgoing["package_runtime"] = pi_packages.for_run(job["packages"])
    timeout = None if chat_timeout_exempt(job) else job.get("timeout_seconds", 900) + 30
    from ..access import activity_grant

    # Collect the exact model IDs this turn is allowed to call (primary + configured fallbacks).
    allowed_models: list[str] | None = None
    primary_model = outgoing.get("model")
    if isinstance(primary_model, str) and primary_model.strip():
        seen_models: list[str] = [primary_model.strip()]
        raw_fallbacks = outgoing.get("model_fallbacks")
        if isinstance(raw_fallbacks, list):
            for fb in raw_fallbacks:
                if isinstance(fb, dict):
                    fb_raw = fb.get("id")
                    if isinstance(fb_raw, str) and fb_raw.strip():
                        fb_id = fb_raw.strip()
                        if fb_id not in seen_models:
                            seen_models.append(fb_id)
        allowed_models = seen_models

    turn_ttl = (
        settings.agent_run_timeout_seconds + 300
        if chat_timeout_exempt(job)
        else int(job.get("timeout_seconds") or 900) + 300
    )
    subject = (
        f"turn:{job['turn_id']}"
        if job.get("turn_id")
        else f"run:{job.get('run_id') or job.get('origin', {}).get('workflow_id', 'agent')}"
    )
    minted = gateway_auth.mint_agent_token(
        subject=subject,
        mcp_tools=selected_tools,
        mcp_targets=outgoing["mcp_targets"],
        models=allowed_models,
        ttl_seconds=turn_ttl,
        first_party_control=True,
    )
    if minted is not None:
        outgoing["gateway_token"] = minted[0]

    with (
        chat_outputs.publication_grant(job.get("chat_id", ""), job.get("turn_id", "")) as chat_grant,
        activity_grant(
            owner["id"] if owner and not chat_grant else None,
            job.get("run_id") or job.get("origin", {}).get("workflow_id", ""),
            selected_tools,
            int(job.get("timeout_seconds") or 900),
        ) as workflow_grant,
    ):
        if grant := chat_grant or workflow_grant:
            outgoing["output_publication"] = grant
        try:
            async for event in broker.run_agent(outgoing, timeout=timeout):
                if "mcp_app" in event:
                    from ..mcp_app_results import capture_result

                    event = capture_result(job, event)
                yield event
        finally:
            if minted is not None:
                await gateway.revoke_agent_token(minted[1], minted[2])


async def call_agent(
    job: dict[str, Any], *, on_event: Callable[[dict[str, Any]], None] | None = None
) -> AgentCallResult:
    """Collect a whole agent run into one object. This is what an activity gets."""
    text_parts: list[str] = []
    result: dict[str, Any] | None = None
    error: str | None = None
    tools: list[str] = []

    async for event in stream_agent(job):
        if on_event:
            on_event(event)
        kind = event.get("type")
        if kind == "delta":
            text_parts.append(event.get("text", ""))
        elif kind == "tool":
            tools.append(event.get("name", "?"))
        elif kind == "result":
            result = event
        elif kind == "error":
            error = str(event.get("message", "agent failed"))

    if result is None:
        return {
            "ok": False,
            "text": "".join(text_parts),
            "output": None,
            "error": error or "agent produced no result",
            "tools": tools,
        }
    return {
        "ok": bool(result.get("ok", True)),
        "text": result.get("text") or "".join(text_parts),
        "output": result.get("output"),
        "error": result.get("error"),
        "tools": tools,
        "usage": result.get("usage"),
    }
