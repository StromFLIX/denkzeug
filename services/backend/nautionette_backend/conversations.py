"""Durable chat progress, independent of any client's connection."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import traceback
from collections.abc import AsyncIterator
from pathlib import Path
from time import monotonic
from typing import Any

from nautionette.telemetry import scoped_context

from . import (
    backup_runtime,
    chat_attachments,
    chat_sessions,
    dreams,
    git_authorship,
    model_health,
    model_tiers,
    projects,
    subagents,
)
from .agent import Timeline, stream_agent
from .agent.runner import CompactionStep, RecoveryStep
from .background import is_draining, run_blocking, spawn
from .chat_startup import ChatStartup
from .chat_titles import refine_chat_title
from .clients import broker
from .db import db
from .events import SSE_HEARTBEAT, bus, sse
from .project_credentials import TurnCredentials
from .runtime import remember_agent_result, runtime
from .schemas import ChatSnapshotEvent

CHAT_PROGRESS_NOTICE_INTERVAL = 1.0

CLEANUP_FAILURE = "The old chat agent could not be cleaned up. Retry your message to retry cleanup."
_turn_owners: dict[str, asyncio.Task[Any]] = {}


def turn_has_owner(turn_id: str) -> bool:
    owner = _turn_owners.get(turn_id)
    return owner is not None and not owner.done()


async def reconcile_chat_agents(chat_id: str = "") -> None:
    """Reap surviving agents only when their exact database turn is not running.

    Startup calls this after interrupting previous turns; each new turn retries
    it before touching its worktrees. A broker outage must never bypass cleanup.
    """
    try:
        agents = await broker.chat_agents(chat_id)
        errors = []
        for agent in agents:
            chat, turn = agent["chat_id"], agent["turn_id"]
            if db.one(
                "SELECT id FROM chat_turns WHERE id = ? AND chat_id = ? AND state = 'running'",
                (turn, chat),
            ):
                continue
            try:
                await broker.cleanup_chat_agent(chat, turn)
            except Exception:
                db.execute("UPDATE chats SET queue_paused = 1 WHERE id = ?", (chat,))
                logging.getLogger("nautionette").exception(
                    "Chat agent cleanup failed: chat=%s turn=%s", chat, turn
                )
                errors.append((chat, turn))
        if errors:
            raise RuntimeError(f"Cleanup failed for {len(errors)} chat agent(s)")
    except Exception as exc:
        raise RuntimeError(CLEANUP_FAILURE) from exc


async def recover_chat_agents() -> None:
    from .backup_write_fence import wait_to_write

    # The broker may still be starting. Keep recovering in the background;
    # run_turn independently gates each chat before preparing its worktrees.
    while True:
        try:
            async with wait_to_write():
                await reconcile_chat_agents()
            return
        except Exception:
            logging.getLogger("nautionette").exception("Chat agent recovery will retry")
            await asyncio.sleep(5)


def launch_next(chat_id: str) -> None:
    if is_draining() or backup_runtime.blocked():
        return
    turn = db.next_chat_turn(chat_id)
    if turn:
        bus.publish("chat.queue.changed", {"chat_id": chat_id})
        job = json.loads(turn["job"])
        if model_tiers.apply_sticky_failover_to_job(chat_id, job):
            db.execute("UPDATE chat_turns SET job = ? WHERE id = ?", (json.dumps(job), turn["id"]))
        _turn_owners[turn["id"]] = spawn(
            run_turn(turn["id"], chat_id, job),
            name=f"chat-{turn['id']}",
            chat_turn=True,
        )


def resume_chat_queues() -> None:
    """Only untouched inputs in unpaused chats are safe to launch after restart.

    recover_interrupted must run first: a chat with an uncertain running turn
    (including unacknowledged steering) stays paused for explicit verification.
    """
    for row in db.query("SELECT DISTINCT chat_id FROM chat_turns WHERE state = 'queued'"):
        launch_next(row["chat_id"])


async def control_turn(
    turn_id: str,
    chat_id: str,
    job: dict[str, Any],
    finished: asyncio.Event,
    *,
    dream: dreams.ChatDream | None = None,
) -> None:
    sent = set()
    while not finished.is_set():
        turn = db.one("SELECT * FROM chat_turns WHERE id = ? AND state = 'running'", (turn_id,))
        if not turn:
            return
        try:
            from fastapi import HTTPException

            from .access import require_owner_execution

            try:
                require_owner_execution("chats", chat_id)
            except HTTPException:
                db.stop_chat_turn(chat_id, turn_id)
                turn["stop_requested"] = 1
            from .cli_sessions import key_inactive

            if subagents.ancestor_stopped(turn_id) or (job.get("cli_restricted") and key_inactive(turn_id)):
                db.stop_chat_turn(chat_id, turn_id)
                turn["stop_requested"] = 1
            if turn["stop_requested"]:
                await broker.control_agent(chat_id, turn_id, {"id": f"stop-{turn_id}", "type": "stop"})
            elif not is_draining() and not backup_runtime.blocked():
                queued = db.query(
                    "SELECT * FROM chat_turns WHERE chat_id = ? AND state = 'queued' ORDER BY rowid",
                    (chat_id,),
                )
                for pending in queued:
                    # A prior control delivery may have yielded during SIGTERM.
                    if (
                        is_draining()
                        or backup_runtime.blocked()
                        or not pending["job"]
                        or chat_sessions.has_pending_context(chat_id)
                    ):
                        # Results arriving during this turn need a fresh native
                        # import boundary, never text-only steering past them.
                        break
                    candidate = json.loads(pending["job"])
                    # Attachment messages run as their own durable turn. Never send a text-only
                    # steering command that silently drops attachments (or exceed exec argv limits).
                    if job.get("delegation") or candidate.get("delegation"):
                        break  # Delegated inputs must retain their own ancestry and sender.
                    if candidate.get("attachments") or candidate.get("prompt", "").startswith("/compact"):
                        break
                    if any(
                        candidate.get(key) != job.get(key)
                        for key in (
                            "agent_set",
                            "agent_id",
                            "model",
                            "reasoning_effort",
                            "model_reasoning",
                            "model_api",
                            "model_limits",
                            "tools",
                            "tool_exposure",
                            "project_ids",
                            "packages",
                            "timeout_exempt",
                            "origin",
                        )
                    ):
                        break
                    if pending["id"] in sent:
                        continue
                    if dreams.chat_dream(chat_id, candidate) != dream:
                        # Steering cannot change a live process's system prompt.
                        # Run separately if the notes changed or this input can't use them.
                        break
                    if not await broker.control_agent(
                        chat_id,
                        turn_id,
                        {
                            "id": pending["id"],
                            "type": "steer",
                            "text": candidate["prompt"],
                        },
                    ):
                        break
                    sent.add(pending["id"])
        except Exception as exc:
            logging.getLogger("nautionette").warning("Chat control delivery failed: %s", exc)
        try:
            await asyncio.wait_for(finished.wait(), 0.2)
        except TimeoutError:
            pass


async def recover_failed_turn(turn_id: str, chat_id: str, error: BaseException) -> None:
    """Settle a turn whose owner failed, including failures inside its finalizer.

    This is ownership-based recovery, never an age/idle timeout. Do not retry
    tools or advance the queue: the last durable checkpoint is the only evidence
    available after an unexpected task exit.
    """
    turn = db.one(
        "SELECT * FROM chat_turns WHERE id = ? AND chat_id = ? AND state = 'running'",
        (turn_id, chat_id),
    )
    if not turn:
        return
    db.execute("UPDATE chats SET queue_paused = 1 WHERE id = ?", (chat_id,))
    diagnostic = {
        "type": "error",
        "reason": "turn_finalization_failed",
        "error_type": type(error).__name__,
        # Never persist exception messages, locals or source lines: they can
        # contain credentials and request/response payloads.
        "frames": [
            {"file": Path(frame.filename).name, "function": frame.name, "line": frame.lineno}
            for frame in traceback.extract_tb(error.__traceback__)[-12:]
        ],
        "message": (
            "The chat task exited before completion was saved. Partial work was retained "
            "and the queue is paused. Verify unfinished tools before continuing."
        ),
    }
    # Save the cause before any further await/fallible cleanup, not only to an
    # optional telemetry exporter or an unobserved background-task exception.
    steps = json.loads(turn["steps"])
    timing = {**json.loads(turn["timing"] or "{}"), "active": None, "partial": True}
    db.record_chat_progress(turn_id, diagnostic, steps, "", timing)
    failure = diagnostic["message"]
    try:
        await broker.cleanup_chat_agent(chat_id, turn_id)
    except Exception:
        failure = CLEANUP_FAILURE
    for step in steps:
        if step.get("kind") == "tool" and step.get("ok") is None:
            step["interrupted"] = True
    content = "".join(step.get("text", "") for step in steps if step.get("kind") == "text").strip()
    db.finish_chat_turn(
        turn_id,
        content or failure,
        {
            "steps": steps,
            "chat_activity": True,
            "tools": [step["name"] for step in steps if step.get("kind") == "tool"],
            "error": failure,
            "interrupted": bool(turn["stop_requested"]),
            "timing": timing,
            "failure": {key: diagnostic[key] for key in ("reason", "error_type", "frames")},
        },
    )
    bus.publish("chat.answered", {"chat_id": chat_id, "ok": False})


async def run_turn(turn_id: str, chat_id: str, job: dict[str, Any]) -> None:
    owner = asyncio.current_task()
    if owner is not None:
        _turn_owners[turn_id] = owner
    chat_row = db.one("SELECT owner_user_id, agent_id FROM chats WHERE id = ?", (chat_id,)) or {}
    with scoped_context(
        chat_id=chat_id,
        turn_id=turn_id,
        user_id=chat_row.get("owner_user_id"),
        agent_id=chat_row.get("agent_id"),
    ):
        try:
            from .access import require_owner_execution

            require_owner_execution("chats", chat_id)
            await _run_turn(turn_id, chat_id, job)
        except BaseException as error:
            # The regular finalizer itself can fail (or be cancelled a second time).
            # Keep recovery independently owned so cancellation of this task cannot
            # strand SQL state or release a worktree while its agent is still alive.
            recovery = spawn(
                recover_failed_turn(turn_id, chat_id, error), name=f"chat-recovery-{turn_id}", chat_turn=True
            )
            await asyncio.shield(recovery)
            raise
        finally:
            if _turn_owners.get(turn_id) is owner:
                _turn_owners.pop(turn_id, None)


async def _run_turn(turn_id: str, chat_id: str, job: dict[str, Any]) -> None:
    timeline = Timeline()
    startup = ChatStartup(chat_id, turn_id, job)
    received_text = False
    received_result = False
    failure = None
    status = ""
    controller = None
    credential_renewal = None
    credentials = TurnCredentials(chat_id, turn_id, job.get("project_ids", []))
    finished = asyncio.Event()
    interrupted = False
    shutdown = False
    agent_requested = False
    cleanup_failed = False
    last_progress_notice = float("-inf")
    tier_meta = job.get("model_tier") if isinstance(job.get("model_tier"), dict) else None
    tier_primary_model = (
        (tier_meta.get("tier_primary_model") or tier_meta.get("primary_model")) if tier_meta else None
    )
    active_model = job.get("model")

    def _model_tier_meta() -> dict[str, Any] | None:
        if not tier_meta or not tier_meta.get("selection") or not active_model:
            return None
        return {
            "selection": tier_meta["selection"],
            "model": active_model,
            "tier_primary_model": tier_primary_model or active_model,
            "failed_over": bool(tier_primary_model and active_model != tier_primary_model),
        }

    try:
        turn = db.one("SELECT stop_requested FROM chat_turns WHERE id = ?", (turn_id,))
        if not turn or turn["stop_requested"] or subagents.ancestor_stopped(turn_id):
            interrupted = True
            return
        try:
            await reconcile_chat_agents(chat_id)
        except Exception:
            cleanup_failed = True
            raise
        startup.mark("reconciled")
        # Only the first native turn imports legacy UI records. Pi, not SQL
        # transcript trimming, owns context and compaction from then onward.
        job["history"] = chat_sessions.legacy_history(chat_id, turn_id)
        job["external_messages"] = chat_sessions.pending_context(chat_id)
        job.update(chat_attachments.load_attachments(chat_id, job.get("attachments", [])))
        for message in job["history"]:
            attachments = message.pop("attachments", [])
            if job.get("supports_images") is False:
                images = [item for item in attachments if chat_attachments.is_image(item)]
                if images:
                    message["content"] += (
                        f"\n[{len(images)} image(s) omitted: "
                        "image input unavailable for this model/API route; "
                        "originals available as workspace files]"
                    )
            if attachments:
                message.update(chat_attachments.load_attachments(chat_id, attachments))
                if job.get("supports_images") is False:
                    message["images"] = []
        if job.get("project_ids"):
            # Resolve on execution, not enqueue: queued/new turns see the latest settings.
            job["git_authorship"] = git_authorship.for_job()
            job["system_prompt"] = job.get("system_prompt", "") + (
                "\nGit authorship is configured by Settings for this call. Use local Git so the configured "
                "author/committer environment and co-author hook are honored. Do not override identities "
                "or bypass hooks unless the user explicitly requests it. Verify the author, committer and "
                "Co-authored-by trailers with git log -1 --format=full before pushing. "
                "Do not amend or rewrite existing commits merely to apply authorship settings.\n"
            )
        startup.mark("input_ready")
        job.update(await run_blocking(projects.prepare_worktrees, chat_id, job.get("project_ids", [])))
        startup.mark("worktrees_ready")
        job["project_credentials"] = await credentials.start()
        startup.mark("git_credentials_ready")
        # Owned by this turn (not the global background task set). Cancel and
        # join it before container cleanup and revocation, including on shutdown.
        credential_renewal = asyncio.create_task(credentials.maintain(finished))
        agent_requested = True
        startup.mark("agent_dispatch")
        dream = dreams.chat_dream(chat_id, job)
        controller = spawn(
            control_turn(turn_id, chat_id, job, finished, dream=dream), name=f"chat-control-{turn_id}"
        )
        # Only the transient model job gets the note. Never store a dream in a
        # turn job, chat transcript, profile, or subsequent workflow input.
        outgoing = {key: value for key, value in job.items() if key != "dream_owner_id"}
        model_health.apply_adaptive_fallback_to_job(outgoing)
        if dream:
            outgoing["system_prompt"] = job.get("system_prompt", "") + dream.context()
        async for event in stream_agent(outgoing):
            if not db.one("SELECT id FROM chat_turns WHERE id = ?", (turn_id,)):
                return
            kind = event.get("type")
            first_text = (
                kind == "delta" and bool(event.get("text")) and "first_text" not in startup.milestones
            )
            if kind in {"started", "session_ready", "commands", "tool"}:
                startup.mark(kind)
            elif kind == "phase" and event.get("phase") == "model":
                startup.mark("model_phase")
            elif kind == "thinking":
                startup.mark("first_reasoning")
            elif first_text:
                startup.mark("first_text")
            if kind == "session_ready":
                session_id = event.get("id")
                current = db.get_chat(chat_id)
                if (
                    not isinstance(session_id, str)
                    or not session_id
                    or (current and current.get("pi_session_id") not in (None, session_id))
                ):
                    raise RuntimeError(
                        "Native Pi session identity changed unexpectedly; original history retained"
                    )
                db.execute("UPDATE chats SET pi_session_id = ? WHERE id = ?", (session_id, chat_id))
                chat_sessions.acknowledge_context(
                    chat_id, job["external_messages"], event.get("context_message_ids") or []
                )
            elif kind == "commands":
                current = db.get_chat(chat_id)
                if (
                    current
                    and current.get("packages", []) == job.get("packages", [])
                    and current["agent_set"] == job["agent_set"]
                ):
                    commands = [
                        {
                            "name": command["name"][:100],
                            "description": str(command.get("description", ""))[:500],
                            "source": command["source"],
                        }
                        for command in (event.get("commands") or [])[:200]
                        if isinstance(command, dict)
                        and isinstance(command.get("name"), str)
                        and command.get("source") in {"extension", "skill", "prompt"}
                    ]
                    db.execute(
                        "UPDATE chats SET package_commands = ? WHERE id = ?", (json.dumps(commands), chat_id)
                    )
            elif kind == "input_consumed":
                tier_state = _model_tier_meta()
                if db.consume_chat_input(
                    turn_id,
                    event.get("id", ""),
                    timeline.text,
                    {
                        "tools": timeline.tools,
                        "steps": timeline.steps,
                        "chat_activity": True,
                        "timing": timeline.timing.snapshot(final=True),
                        **({"model_tier": tier_state} if tier_state else {}),
                    },
                ):
                    timeline = Timeline()
                    bus.publish("chat.queue.changed", {"chat_id": chat_id})
            elif kind == "interrupted":
                interrupted = True
            if kind == "status":
                status = event.get("message", "")
            elif kind == "session_ready" and timeline.timing.worktrees == "preparing":
                status = ""
            elif kind in {
                "started",
                "delta",
                "thinking",
                "tool",
                "tool_done",
                "input_consumed",
                "result",
                "error",
                "interrupted",
            } or (kind == "phase" and event.get("phase") != "other"):
                status = ""
            if kind == "compaction":
                compaction_step: CompactionStep = {"kind": "compaction"}
                if "state" in event:
                    compaction_step["state"] = event["state"]
                if "tokens_before" in event:
                    compaction_step["tokens_before"] = event["tokens_before"]
                if "aborted" in event:
                    compaction_step["aborted"] = event["aborted"]
                if "error" in event:
                    compaction_step["error"] = event["error"]
                timeline.steps.append(compaction_step)
            elif kind == "recovery":
                fallback_model = event.get("fallback_model")
                if isinstance(fallback_model, str) and fallback_model:
                    active_model = fallback_model
                detail = event.get("detail")
                recovery_step: RecoveryStep = {
                    "kind": "recovery",
                    "attempt": event.get("attempt"),
                    "max_attempts": event.get("max_attempts"),
                    "message": str(event.get("message") or "Automatic recovery")[:500],
                }
                if isinstance(detail, str) and detail.strip():
                    recovery_step["detail"] = detail[:500]
                if isinstance(fallback_model, str) and fallback_model:
                    recovery_step["fallback_model"] = fallback_model
                timeline.steps.append(recovery_step)
            elif kind == "model_outcome":
                outcome_model = event.get("model")
                if isinstance(outcome_model, str) and outcome_model:
                    if event.get("ok") is True:
                        model_health.record_success(outcome_model)
                    elif event.get("ok") is False:
                        reason = event.get("reason")
                        model_health.record_failure(
                            outcome_model,
                            reason=reason if isinstance(reason, str) else None,
                        )
            elif kind == "delta":
                text = event.get("text", "")
                received_text = received_text or bool(text)
                timeline.add_text(text)
            elif kind == "model_note":
                timeline.add_model_note(
                    event.get("id"), event.get("text"), replace=event.get("replace") is True
                )
            elif kind == "tool":
                timeline.start_tool(event)
            elif kind == "tool_update":
                timeline.update_tool(event.get("id"), event.get("text"))
            elif kind == "tool_done":
                timeline.finish_tool(event)
            elif kind == "error":
                failure = event.get("message")
            elif kind == "result":
                received_result = True
                remember_agent_result(bool(event.get("ok")))
                if not event.get("ok") and not failure:
                    failure = (
                        event.get("message")
                        or event.get("error")
                        or "The agent did not complete successfully."
                    )
                # The result summarizes the entire container run, not this
                # segment. Do not replay an already-saved pre-steering answer.
                if not received_text and event.get("text"):
                    timeline.add_text(event["text"])
                    received_text = True
            timeline.observe(event)
            changed = db.record_chat_progress(
                turn_id, event, timeline.steps, status, timeline.timing.snapshot()
            )
            if first_text:
                startup.mark("first_text_persisted")
                startup.finish()
            # Refresh every client's sidebar, including chats that are not open.
            # Persist every event, but don't reload the list for every streamed token.
            now = monotonic()
            if changed and now - last_progress_notice >= CHAT_PROGRESS_NOTICE_INTERVAL:
                bus.publish("chat.progress", {"chat_id": chat_id})
                last_progress_notice = now
        if not received_result and not failure and not interrupted:
            raise RuntimeError(
                "The agent connection ended before a final result was received. "
                "Partial work was retained; verify any unfinished tool before continuing."
            )
    except asyncio.CancelledError:
        shutdown = True
        failure = (
            "The answer was interrupted by a backend shutdown before it could finish draining. "
            "Partial work was retained and the queue is paused. "
            "Verify unfinished tools before retrying; they were not automatically replayed."
        )
        raise
    except Exception as exc:
        failure = str(exc) or type(exc).__name__
        logging.getLogger("nautionette").exception("Chat turn failed: chat=%s turn=%s", chat_id, turn_id)
        if db.one("SELECT id FROM chat_turns WHERE id = ?", (turn_id,)):
            event = {"type": "error", "message": failure}
            timeline.observe(event)
            db.record_chat_progress(turn_id, event, timeline.steps, "", timeline.timing.snapshot())
    finally:
        startup.finish()
        timing = timeline.timing.finish()
        timeline.stop_tools()
        finished.set()
        if credential_renewal is not None:
            credential_renewal.cancel()
            await asyncio.gather(credential_renewal, return_exceptions=True)
        if controller is not None:
            if shutdown:
                controller.cancel()
            await asyncio.gather(controller, return_exceptions=True)
        turn = db.one("SELECT stop_requested FROM chat_turns WHERE id = ?", (turn_id,))
        interrupted = interrupted or bool(turn and turn["stop_requested"])
        if interrupted:
            failure = "Stopped by you."
        # A disconnected stream (including shutdown) is not proof that Docker
        # stopped the agent. Confirm cleanup before finishing or advancing queue.
        if agent_requested:
            try:
                await broker.cleanup_chat_agent(chat_id, turn_id)
            except Exception:
                cleanup_failed = True
                failure = CLEANUP_FAILURE
                logging.getLogger("nautionette").exception(
                    "Chat agent cleanup failed: chat=%s turn=%s", chat_id, turn_id
                )
        job.pop("project_credentials", None)
        await credentials.revoke()
        if failure is not None or cleanup_failed or shutdown:
            db.execute("UPDATE chats SET queue_paused = 1 WHERE id = ?", (chat_id,))
        content = timeline.text or (f"The agent could not answer: {failure}" if failure else "(no answer)")
        tier_state = _model_tier_meta()
        db.finish_chat_turn(
            turn_id,
            content,
            {
                "tools": timeline.tools,
                "steps": timeline.steps,
                "chat_activity": True,
                "error": failure,
                "interrupted": interrupted,
                "timing": timing,
                "startup_ms": startup.milestones,
                **({"model_tier": tier_state} if tier_state else {}),
            },
        )
        bus.publish("chat.answered", {"chat_id": chat_id, "ok": failure is None})
        if failure is None:
            spawn(
                refine_chat_title(chat_id, job.get("model") or runtime("default_model")),
                name=f"chat-title-refine-{chat_id}",
                backup_work=True,
            )
        if failure is None and not shutdown and not cleanup_failed:
            launch_next(chat_id)


def recover_interrupted() -> None:
    db.execute(
        "UPDATE chats SET queue_paused = 1 WHERE id IN "
        "(SELECT chat_id FROM chat_turns WHERE state = 'running' "
        "AND id NOT IN (SELECT turn_id FROM cli_turns))"
    )
    # Mark offline without losing the grace period for runners reconnecting after restart.
    db.execute("UPDATE cli_chats SET connected_until=MIN(connected_until,?)", (time.time(),))
    db.execute("UPDATE cli_listeners SET connected_until=MIN(connected_until,?)", (time.time(),))
    db.execute("UPDATE cli_listeners SET connected_until=MIN(connected_until,?)", (time.time(),))
    db.execute(
        "UPDATE projects SET status = 'failed', error = 'Download interrupted; retry' "
        "WHERE status = 'cloning'"
    )
    for turn in db.query(
        "SELECT * FROM chat_turns WHERE state='running' AND id NOT IN (SELECT turn_id FROM cli_turns)"
    ):
        steps = json.loads(turn["steps"])
        failure = (
            "The answer was interrupted by a backend restart before completion could be confirmed. "
            "Partial work was retained and the queue is paused. "
            "Verify unfinished tools before retrying; they were not automatically replayed."
        )
        content = "".join(step.get("text", "") for step in steps if step.get("kind") == "text")
        db.finish_chat_turn(
            turn["id"], content or failure, {"steps": steps, "chat_activity": True, "error": failure}
        )


async def turn_events(turn_id: str) -> AsyncIterator[str]:
    cursor = 0
    while True:
        rows = db.query(
            "SELECT seq, payload FROM chat_turn_events WHERE turn_id = ? AND seq > ? ORDER BY seq",
            (turn_id, cursor),
        )
        for row in rows:
            event = json.loads(row["payload"])
            cursor = row["seq"]
            yield sse(event)
            if event["type"] == "done":
                return
        if not db.one("SELECT id FROM chat_turns WHERE id = ?", (turn_id,)):
            return
        await asyncio.sleep(0.1)


async def chat_snapshots(chat_id: str) -> AsyncIterator[str]:
    previous = None
    ticks = 0
    while True:
        snapshot = db.chat_snapshot(chat_id)
        # Compare database projections before validating/encoding the transcript.
        # Unchanged polls only keep the connection alive.
        if snapshot != previous:
            event = ChatSnapshotEvent.model_validate({"type": "snapshot", **snapshot})
            yield f"data: {event.model_dump_json(exclude_unset=True)}\n\n"
            previous = snapshot
        elif ticks % 80 == 0:
            yield SSE_HEARTBEAT
        if snapshot["chat"] is None:
            return
        ticks += 1
        await asyncio.sleep(0.25)
