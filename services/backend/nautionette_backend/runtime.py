"""State the app works out at runtime rather than being told.

The environment sets the floor for every setting; anything saved in the app wins
over it. The catalog cache and the model windows live here too, because both the
catalog and the things that invalidate it need them, and neither should import
the other.
"""

from __future__ import annotations

import time
from threading import Lock
from typing import Any

from .agent import DEFAULT_HISTORY_CHARS
from .config import settings
from .db import db
from .git_authorship import DEFAULTS as GIT_AUTHORSHIP_DEFAULTS
from .worktree_policy import DEFAULTS as WORKTREE_DEFAULTS

# Rough but stable: a token is about four characters of English.
CHARS_PER_TOKEN = 4
# Half the window for transcript, leaving room for the system prompt, the new
# turn, tool schemas and the answer itself.
HISTORY_SHARE = 0.5

CATALOG_TTL = 60.0

# Fixed, reviewed first-party capabilities. Never infer this set by selecting
# newly discovered external tools from the federated catalog.
FIRST_PARTY_CHAT_TOOLS = (
    "workflows_list_workflows",
    "workflows_read_workflow",
    "workflows_validate_workflow",
    "workflows_write_workflow",
    "workflows_run_workflow",
    "workflows_read_run",
    "workflows_list_runs",
    "workflows_list_workflow_schedules",
    "workflows_create_workflow_schedule",
    "workflows_update_workflow_schedule",
    "backend_publish_app",
    "list_subagents",
    "call_subagent",
    "wait_for_subagent",
)

# Context length per model id, refreshed whenever the catalog is built.
model_windows: dict[str, int] = {}

_catalog_lock = Lock()
_catalog_generation = 0
_catalog_cache: tuple[float, dict[str, Any]] | None = None
_model_catalog_cache: dict[str, Any] = {"at": 0.0, "value": None}

# Flipped by the first agent call that comes back clean, so the status page can
# say "a model answered" without anyone configuring a second flag.
_agent_answered = False


def defaults() -> dict[str, Any]:
    legacy = db.get_setting("legacy_install_defaults", False)
    return {
        "default_model": settings.agent_model or ("openai/gpt-4o-mini" if legacy else None),
        "default_agent_set": settings.default_agent_set,
        "default_agent_id": None,
        "default_reasoning_effort": None,
        "default_tools": None if legacy else sorted(FIRST_PARTY_CHAT_TOOLS),
        "default_project_ids": [],
        "subagent_max_depth": 3,
        "subagent_max_width": 5,
        "subagent_max_parallel": 4,
        "model_failover_sticky_enabled": True,
        "model_failover_sticky_minutes": 60,
        # 0 means "work it out from the model", which is what you want by default.
        "history_chars": 0,
        "compaction_enabled": True,
        "compaction_reserve_tokens": 16_384,
        "compaction_keep_recent_tokens": 20_000,
        "show_system_workflows": False,
        "show_system_agents": False,
        **GIT_AUTHORSHIP_DEFAULTS,
        **WORKTREE_DEFAULTS,
    }


def runtime(key: str) -> Any:
    return db.get_setting(key, defaults()[key])


def history_budget(model: str | None) -> int:
    """How much transcript this model can actually be handed."""
    override = int(runtime("history_chars") or 0)
    if override > 0:
        return override
    window = model_windows.get(model or runtime("default_model"))
    if window:
        return int(window * CHARS_PER_TOKEN * HISTORY_SHARE)
    return DEFAULT_HISTORY_CHARS


def context_hints() -> dict[str, Any]:
    """The clients work the budget out per model with the same arithmetic."""
    return {
        "chars_per_token": CHARS_PER_TOKEN,
        "history_share": HISTORY_SHARE,
        "override": int(runtime("history_chars") or 0),
        "fallback": DEFAULT_HISTORY_CHARS,
    }


# ------------------------------------------------------------- catalog cache


def catalog_snapshot() -> tuple[int, tuple[float, dict[str, Any]] | None]:
    with _catalog_lock:
        return _catalog_generation, _catalog_cache


def cached_models() -> list[dict[str, Any]] | None:
    if time.time() - _model_catalog_cache["at"] < CATALOG_TTL:
        return _model_catalog_cache["value"]
    return None


def cache_models(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    _model_catalog_cache.update(at=time.time(), value=models)
    model_windows.clear()
    model_windows.update(
        {model["id"]: model["context_length"] for model in models if model.get("context_length")}
    )
    return models


def cache_catalog(value: dict[str, Any], *, generation: int | None = None) -> None:
    global _catalog_cache
    with _catalog_lock:
        if generation is None or generation == _catalog_generation:
            _catalog_cache = (time.monotonic(), value)
            cache_models(value.get("models", []))


def forget_catalog() -> None:
    global _catalog_cache, _catalog_generation
    with _catalog_lock:
        _catalog_generation += 1
        _catalog_cache = None
        _model_catalog_cache.update(at=0.0, value=None)


# --------------------------------------------------------- has a model answered


def remember_agent_result(ok: bool) -> None:
    global _agent_answered
    if ok:
        _agent_answered = True


def agent_has_answered() -> bool:
    return _agent_answered
