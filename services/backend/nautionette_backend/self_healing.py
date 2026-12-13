"""Automatic workflow self-healing on run failure.

When a workflow has self-healing enabled and a run fails (or times out), Denkzeug
starts the built-in Workflow Self-Healer system agent with strictly workflow tools
to identify the root cause and repair the workflow definition. Once the agent
finishes successfully, Denkzeug automatically retries the workflow with the
original run inputs, up to the configured max_attempts per failure chain.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Any, TypedDict

from fastapi import HTTPException
from nautionette.ids import new_id
from nautionette.telemetry import scoped_context

from . import agent_profiles, backup_runtime, catalog, provenance, system_workflows
from .background import spawn
from .backup_write_fence import wait_to_write
from .db import db
from .events import bus
from .reasoning import validate_effort
from .schemas import WorkflowSelfHealingPatch

log = logging.getLogger(__name__)

HEALABLE_STATUSES = frozenset({"failed", "timed_out"})
MAX_ATTEMPTS_MIN = 1
MAX_ATTEMPTS_MAX = 10
TURN_POLL_INITIAL_SECONDS = 0.5
TURN_POLL_MAX_SECONDS = 2.0
TURN_WAIT_CEILING_SECONDS = 2 * 60 * 60

_active_tasks: dict[str, asyncio.Task[Any]] = {}


class SelfHealAttemptRow(TypedDict):
    id: str
    workflow: str
    root_workflow_id: str
    failed_workflow_id: str
    attempt: int
    max_attempts: int
    chat_id: str | None
    turn_id: str | None
    retry_workflow_id: str | None
    status: str
    error: str
    created_at: float
    updated_at: float


class RunSelfHealingView(TypedDict, total=False):
    triggered: SelfHealAttemptRow | None
    retried_from: SelfHealAttemptRow | None


async def validate_patch(
    patch: WorkflowSelfHealingPatch,
    current: dict[str, Any],
) -> dict[str, Any]:
    """Validate a workflow self-healing settings patch and return normalized fields."""
    fields: dict[str, Any] = {}
    sent = patch.model_fields_set
    if "enabled" in sent and patch.enabled is not None:
        fields["enabled"] = bool(patch.enabled)
    if "max_attempts" in sent and patch.max_attempts is not None:
        if not MAX_ATTEMPTS_MIN <= patch.max_attempts <= MAX_ATTEMPTS_MAX:
            raise HTTPException(
                422,
                f"self_healing.max_attempts must be between {MAX_ATTEMPTS_MIN} and {MAX_ATTEMPTS_MAX}",
            )
        fields["max_attempts"] = int(patch.max_attempts)
    if "model" in sent:
        if patch.model is None or not patch.model.strip():
            fields["model"] = None
        else:
            model_id = patch.model.strip()
            if len(model_id) > 256:
                raise HTTPException(422, "self_healing.model must be at most 256 characters")
            fields["model"] = model_id
    if "reasoning_effort" in sent:
        fields["reasoning_effort"] = patch.reasoning_effort

    merged = {**current, **fields}
    if "model" in fields and fields["model"] != current.get("model") and "reasoning_effort" not in fields:
        # Changing the model clears a previously pinned reasoning level unless explicitly updated.
        fields["reasoning_effort"] = None
        merged["reasoning_effort"] = None

    if merged.get("reasoning_effort") is not None:
        resolved_model = merged.get("model") or _system_agent_resolved_model()
        try:
            validate_effort(merged["reasoning_effort"], await catalog.model_info(resolved_model))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    return fields


def _system_agent_resolved_model() -> str:
    agent_profiles.ensure_system_agents()
    selected = agent_profiles.for_chat(agent_profiles.SYSTEM_WORKFLOW_HEALER_ID, internal=True)
    return str(selected["model"])


def _resolve_admin_owner(workflow_name: str, failed_run: dict[str, Any] | None) -> str | None:
    """Resolve an active admin owner for the self-healing agent chat."""
    wf_owner = db.one(
        "SELECT u.id, u.role, u.status FROM access_resources r "
        "JOIN auth_users u ON u.id = r.owner_user_id "
        "WHERE r.kind = 'workflow' AND r.resource_id = ?",
        (workflow_name,),
    )
    if wf_owner and wf_owner["status"] == "active" and wf_owner["role"] == "admin":
        return str(wf_owner["id"])

    run_owner_id = (failed_run or {}).get("owner_user_id")
    if isinstance(run_owner_id, str) and run_owner_id:
        run_owner = db.one("SELECT id, role, status FROM auth_users WHERE id = ?", (run_owner_id,))
        if run_owner and run_owner["status"] == "active" and run_owner["role"] == "admin":
            return str(run_owner["id"])

    state = db.one("SELECT legacy_owner FROM access_state WHERE id = 1")
    legacy_owner = state["legacy_owner"] if state else None
    if isinstance(legacy_owner, str) and legacy_owner:
        user = db.one("SELECT id, role, status FROM auth_users WHERE id = ?", (legacy_owner,))
        if user and user["status"] == "active" and user["role"] == "admin":
            return str(user["id"])

    any_admin = db.one("SELECT id FROM auth_users WHERE role = 'admin' AND status = 'active' LIMIT 1")
    return str(any_admin["id"]) if any_admin else None


def _build_prompt(
    workflow_name: str,
    failed_workflow_id: str,
    status: str,
    result: Any,
    run_input: dict[str, Any],
    attempt: int,
    max_attempts: int,
) -> str:
    summary = ""
    if isinstance(result, dict) and isinstance(result.get("summary"), str):
        summary = result["summary"].strip()
    elif isinstance(result, str):
        summary = result.strip()
    input_json = json.dumps(run_input, indent=2, ensure_ascii=False)
    lines = [
        f"Workflow `{workflow_name}` run `{failed_workflow_id}` ended with status `{status}`.",
        f"Self-healing attempt: {attempt} of {max_attempts}.",
        "",
        "Original run input:",
        f"```json\n{input_json}\n```",
    ]
    if summary:
        lines.extend(["", "Failure summary:", summary])
    lines.extend(
        [
            "",
            "Instructions:",
            f"1. Inspect the failed run with `workflows_read_run` (`workflow_id='{failed_workflow_id}'`).",
            f"2. Inspect the workflow definition with `workflows_read_workflow` (`name='{workflow_name}'`).",
            "3. Identify the root cause of the failure.",
            "4. Fix the workflow definition, validate it with `workflows_validate_workflow`, "
            "and deploy the fix with `workflows_write_workflow`.",
            "5. Do NOT delete the workflow and do NOT manually call `workflows_run_workflow` — "
            "Denkzeug will automatically retry the workflow with the original inputs once you finish.",
            "6. Summarize the root cause and the exact fix applied.",
        ]
    )
    return "\n".join(lines)


def _update_attempt(
    attempt_id: str,
    *,
    status: str,
    chat_id: str | None = None,
    turn_id: str | None = None,
    retry_workflow_id: str | None = None,
    error: str | None = None,
) -> None:
    sets = ["status = ?", "updated_at = ?"]
    params: list[Any] = [status, time.time()]
    if chat_id is not None:
        sets.append("chat_id = ?")
        params.append(chat_id)
    if turn_id is not None:
        sets.append("turn_id = ?")
        params.append(turn_id)
    if retry_workflow_id is not None:
        sets.append("retry_workflow_id = ?")
        params.append(retry_workflow_id)
    if error is not None:
        sets.append("error = ?")
        params.append(error[:2000])
    params.append(attempt_id)
    db.execute(
        f"UPDATE workflow_self_heal_attempts SET {', '.join(sets)} WHERE id = ?",  # noqa: S608
        tuple(params),
    )
    from . import workflow_chats

    attempt = _get_attempt(attempt_id)
    if attempt:
        workflow_chats.status_changed(attempt["failed_workflow_id"])


def _to_attempt_row(row: dict[str, Any]) -> SelfHealAttemptRow:
    return {
        "id": str(row["id"]),
        "workflow": str(row["workflow"]),
        "root_workflow_id": str(row["root_workflow_id"]),
        "failed_workflow_id": str(row["failed_workflow_id"]),
        "attempt": int(row["attempt"]),
        "max_attempts": int(row["max_attempts"]),
        "chat_id": str(row["chat_id"]) if row.get("chat_id") is not None else None,
        "turn_id": str(row["turn_id"]) if row.get("turn_id") is not None else None,
        "retry_workflow_id": (
            str(row["retry_workflow_id"]) if row.get("retry_workflow_id") is not None else None
        ),
        "status": str(row["status"]),
        "error": str(row.get("error") or ""),
        "created_at": float(row["created_at"]),
        "updated_at": float(row["updated_at"]),
    }


def _get_attempt(attempt_id: str) -> SelfHealAttemptRow | None:
    row = db.one("SELECT * FROM workflow_self_heal_attempts WHERE id = ?", (attempt_id,))
    return _to_attempt_row(row) if row is not None else None


def _turn_outcome(chat_id: str, turn_id: str) -> tuple[bool, bool, str | None]:
    """Return (finished, ok, error) for a self-healing agent turn."""
    if not db.get_chat(chat_id):
        return True, False, "Self-healing chat was deleted before completion"
    turn = db.one("SELECT state FROM chat_turns WHERE id = ? AND chat_id = ?", (turn_id, chat_id))
    if not turn:
        return True, False, "Self-healing agent turn not found"
    if turn["state"] in {"running", "queued"}:
        return False, False, None
    done_row = db.one(
        "SELECT payload FROM chat_turn_events WHERE turn_id = ? "
        "AND json_extract(payload, '$.type') = 'done' ORDER BY seq DESC LIMIT 1",
        (turn_id,),
    )
    if not done_row:
        return True, False, "Self-healing agent ended without a final result"
    message = json.loads(done_row["payload"]).get("message") or {}
    meta = message.get("meta") or {}
    interrupted = bool(meta.get("interrupted") or meta.get("stopped"))
    error = meta.get("error") or ("Self-healing agent was stopped" if interrupted else None)
    return True, not bool(error), str(error) if error else None


async def _await_turn(chat_id: str, turn_id: str) -> tuple[bool, str | None]:
    deadline = time.monotonic() + TURN_WAIT_CEILING_SECONDS
    delay = TURN_POLL_INITIAL_SECONDS
    while time.monotonic() < deadline:
        finished, ok, error = _turn_outcome(chat_id, turn_id)
        if finished:
            return ok, error
        await asyncio.sleep(delay)
        delay = min(delay * 1.25, TURN_POLL_MAX_SECONDS)
    return False, "Timed out waiting for self-healing agent to finish"


def _spawn_attempt(attempt_id: str, *, resume: bool = False) -> None:
    existing = _active_tasks.get(attempt_id)
    if existing is not None and not existing.done():
        return
    coro = _resume_attempt(attempt_id) if resume else _run_attempt(attempt_id)
    task = spawn(coro, name=f"self-heal-{attempt_id}")
    _active_tasks[attempt_id] = task

    def _done(done_task: asyncio.Task[Any]) -> None:
        if _active_tasks.get(attempt_id) is done_task:
            _active_tasks.pop(attempt_id, None)

    task.add_done_callback(_done)


async def _finish_and_retry(attempt: SelfHealAttemptRow, ok: bool, error: str | None) -> None:
    while True:
        await backup_runtime.wait_open()
        async with wait_to_write():
            if backup_runtime.blocked():
                continue
            with backup_runtime.lease():
                await _finish_admitted_attempt(attempt, ok, error)
            return


async def _finish_admitted_attempt(attempt: SelfHealAttemptRow, ok: bool, error: str | None) -> None:
    attempt_id = attempt["id"]
    workflow_name = attempt["workflow"]
    failed_workflow_id = attempt["failed_workflow_id"]
    if not ok:
        reason = error or "Self-healing agent did not complete successfully"
        _update_attempt(attempt_id, status="failed", error=reason)
        bus.publish(
            "workflow.self_heal.failed",
            {
                "workflow": workflow_name,
                "failed_workflow_id": failed_workflow_id,
                "attempt": attempt["attempt"],
                "max_attempts": attempt["max_attempts"],
                "chat_id": attempt["chat_id"],
                "error": reason,
            },
        )
        return

    wf_settings = db.workflow_settings(workflow_name)
    if wf_settings["disabled"]:
        reason = "Workflow was disabled before automatic retry"
        _update_attempt(attempt_id, status="skipped", error=reason)
        return

    from . import runs

    failed_run = runs.stored_run(failed_workflow_id)
    run_input = failed_run["input"] if failed_run and isinstance(failed_run.get("input"), dict) else {}
    original_owner = failed_run.get("owner_user_id") if failed_run else None

    try:
        started = await runs.start(
            workflow_name,
            run_input,
            "self_heal",
            owner_user_id=original_owner if isinstance(original_owner, str) else None,
            retry_of=failed_workflow_id,
        )
    except Exception as exc:  # noqa: BLE001 - record retry error durably
        reason = f"Automatic retry failed to start: {exc}"
        log.warning("Self-healing retry failed for %s (%s): %s", workflow_name, failed_workflow_id, exc)
        _update_attempt(attempt_id, status="failed", error=reason)
        bus.publish(
            "workflow.self_heal.failed",
            {
                "workflow": workflow_name,
                "failed_workflow_id": failed_workflow_id,
                "attempt": attempt["attempt"],
                "max_attempts": attempt["max_attempts"],
                "chat_id": attempt["chat_id"],
                "error": reason,
            },
        )
        return

    retry_workflow_id = str(started["workflow_id"])
    _update_attempt(attempt_id, status="completed", retry_workflow_id=retry_workflow_id)
    bus.publish(
        "workflow.self_heal.retried",
        {
            "workflow": workflow_name,
            "failed_workflow_id": failed_workflow_id,
            "retry_workflow_id": retry_workflow_id,
            "attempt": attempt["attempt"],
            "max_attempts": attempt["max_attempts"],
            "chat_id": attempt["chat_id"],
        },
    )


async def _run_attempt(attempt_id: str) -> None:
    while True:
        await backup_runtime.wait_open()
        async with wait_to_write():
            if backup_runtime.blocked():
                continue
            with backup_runtime.lease():
                chat = await _start_attempt(attempt_id)
            break
    if chat is not None:
        chat_id, turn_id = chat
        ok, error = await _await_turn(chat_id, turn_id)
        latest = _get_attempt(attempt_id)
        if latest is not None and latest["status"] == "healing":
            await _finish_and_retry(latest, ok, error)


async def _start_attempt(attempt_id: str) -> tuple[str, str] | None:
    attempt = _get_attempt(attempt_id)
    if attempt is None or attempt["status"] != "pending":
        return None

    workflow_name = attempt["workflow"]
    failed_workflow_id = attempt["failed_workflow_id"]
    from . import runs
    from .clients import authoring
    from .routers.chats import new_chat, submit_message

    failed_run = runs.stored_run(failed_workflow_id)
    owner_user_id = _resolve_admin_owner(workflow_name, failed_run)
    with scoped_context(run_id=failed_workflow_id, user_id=owner_user_id):
        try:
            agent_profiles.ensure_system_agents()
            wf_settings = db.workflow_settings(workflow_name)
            sh = wf_settings["self_healing"]

            workflow_title = workflow_name
            with contextlib.suppress(Exception):
                workflow_title = (await authoring.get_workflow(workflow_name)).get("title") or workflow_name

            chat_payload: dict[str, Any] = {
                "agent_id": agent_profiles.SYSTEM_WORKFLOW_HEALER_ID,
                "title": f"Self-heal: {workflow_title} ({attempt['attempt']}/{attempt['max_attempts']})",
                "project_ids": [],
                "packages": [],
                "timeout_exempt": True,
            }
            if sh.get("model"):
                chat_payload["model"] = sh["model"]
            if sh.get("reasoning_effort") is not None:
                chat_payload["reasoning_effort"] = sh["reasoning_effort"]

            chat = await new_chat(chat_payload, owner_user_id=owner_user_id, internal_system_agent=True)
            chat_id = str(chat["id"])
            turn_id = f"self-heal-{attempt_id}"
            run_input = (
                failed_run["input"] if failed_run and isinstance(failed_run.get("input"), dict) else {}
            )
            prompt = _build_prompt(
                workflow_name=workflow_name,
                failed_workflow_id=failed_workflow_id,
                status=str((failed_run or {}).get("status") or "failed"),
                result=(failed_run or {}).get("result"),
                run_input=run_input,
                attempt=attempt["attempt"],
                max_attempts=attempt["max_attempts"],
            )
            origin = provenance.workflow_origin(
                workflow_name,
                failed_workflow_id,
                relation="self_heal",
                trigger=str((failed_run or {}).get("trigger") or "unknown"),
                run_id=(failed_run or {}).get("run_id"),
                status=str((failed_run or {}).get("status") or "failed"),
            )
            from . import workflow_chats

            if failed_run and owner_user_id == failed_run.get("owner_user_id"):
                if parent_id := workflow_chats.parent(failed_workflow_id):
                    origin["chat_id"] = parent_id
            _update_attempt(attempt_id, status="healing", chat_id=chat_id, turn_id=turn_id)
            workflow_chats.card(
                failed_workflow_id,
                {
                    "id": attempt_id,
                    "kind": "repair",
                    "state": "Running",
                    "name": "Workflow Self-Healer",
                    "agent_id": agent_profiles.SYSTEM_WORKFLOW_HEALER_ID,
                    "chat_id": chat_id,
                    "summary": f"Repair {attempt['attempt']} of {attempt['max_attempts']}.",
                },
                turn_id=turn_id,
                repair_id=attempt_id,
            )
            await submit_message(chat_id, {"text": prompt, "message_id": turn_id}, origin=origin)
            bus.publish(
                "workflow.self_heal.started",
                {
                    "workflow": workflow_name,
                    "failed_workflow_id": failed_workflow_id,
                    "attempt": attempt["attempt"],
                    "max_attempts": attempt["max_attempts"],
                    "chat_id": chat_id,
                },
            )
        except Exception as exc:  # noqa: BLE001 - never crash the run watcher
            log.exception("Failed to start self-healing agent for %s (%s)", workflow_name, failed_workflow_id)
            _update_attempt(attempt_id, status="failed", error=f"Failed to start self-healing agent: {exc}")
            return None
        return chat_id, turn_id


async def _resume_attempt(attempt_id: str) -> None:
    attempt = _get_attempt(attempt_id)
    if attempt is None:
        return
    if attempt["status"] == "pending":
        await _run_attempt(attempt_id)
        return
    if attempt["status"] != "healing":
        return
    chat_id = attempt.get("chat_id")
    turn_id = attempt.get("turn_id")
    if not chat_id or not turn_id:
        _update_attempt(attempt_id, status="failed", error="Self-healing attempt lost its chat turn")
        return
    ok, error = await _await_turn(chat_id, turn_id)
    latest = _get_attempt(attempt_id)
    if latest is None or latest["status"] != "healing":
        return
    await _finish_and_retry(latest, ok, error)


def maybe_trigger(workflow_name: str, failed_workflow_id: str, status: str) -> SelfHealAttemptRow | None:
    """Trigger self-healing for a failed run if enabled and within max_attempts."""
    if status not in HEALABLE_STATUSES:
        return None
    if system_workflows.is_system(workflow_name):
        return None
    wf_settings = db.workflow_settings(workflow_name)
    if wf_settings["disabled"]:
        return None
    sh = wf_settings["self_healing"]
    if not sh["enabled"]:
        return None

    max_attempts = max(MAX_ATTEMPTS_MIN, min(MAX_ATTEMPTS_MAX, int(sh["max_attempts"])))
    previous = db.one(
        "SELECT root_workflow_id, attempt FROM workflow_self_heal_attempts WHERE retry_workflow_id = ?",
        (failed_workflow_id,),
    )
    if previous:
        root_workflow_id = str(previous["root_workflow_id"])
        attempt_num = int(previous["attempt"]) + 1
    else:
        root_workflow_id = failed_workflow_id
        attempt_num = 1

    if attempt_num > max_attempts:
        return None

    attempt_id = new_id("shl")
    now = time.time()
    inserted = db.execute(
        "INSERT OR IGNORE INTO workflow_self_heal_attempts "
        "(id, workflow, root_workflow_id, failed_workflow_id, attempt, max_attempts, status, error, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            attempt_id,
            workflow_name,
            root_workflow_id,
            failed_workflow_id,
            attempt_num,
            max_attempts,
            "pending",
            "",
            now,
            now,
        ),
    ).rowcount
    if not inserted:
        return None

    attempt = _get_attempt(attempt_id)
    if attempt is not None:
        from . import workflow_chats

        workflow_chats.card(
            failed_workflow_id,
            {
                "id": attempt_id,
                "kind": "repair",
                "state": "Queued",
                "name": "Workflow Self-Healer",
                "agent_id": agent_profiles.SYSTEM_WORKFLOW_HEALER_ID,
                "chat_id": None,
                "summary": f"Repair {attempt_num} of {max_attempts}.",
            },
            repair_id=attempt_id,
        )
        _spawn_attempt(attempt_id)
    return attempt


def resume_pending() -> None:
    """Resume any self-healing attempts interrupted by a backend restart."""
    rows = db.query("SELECT id FROM workflow_self_heal_attempts WHERE status IN ('pending', 'healing')")
    for row in rows:
        _spawn_attempt(str(row["id"]), resume=True)


def for_run(workflow_id: str, *, viewer_user_id: str | None = None) -> RunSelfHealingView | None:
    """Return self-healing linkage for a run (hiding chat_id from non-owners)."""
    triggered = db.one(
        "SELECT * FROM workflow_self_heal_attempts WHERE failed_workflow_id = ?",
        (workflow_id,),
    )
    retried_from = db.one(
        "SELECT * FROM workflow_self_heal_attempts WHERE retry_workflow_id = ?",
        (workflow_id,),
    )
    if not triggered and not retried_from:
        return None

    def _mask(row: dict[str, Any] | None) -> SelfHealAttemptRow | None:
        if not row:
            return None
        attempt = _to_attempt_row(row)
        if attempt["chat_id"] and viewer_user_id is not None:
            chat = db.one("SELECT owner_user_id FROM chats WHERE id = ?", (attempt["chat_id"],))
            if not chat or chat["owner_user_id"] != viewer_user_id:
                attempt["chat_id"] = None
        return attempt

    return {
        "triggered": _mask(triggered),
        "retried_from": _mask(retried_from),
    }
