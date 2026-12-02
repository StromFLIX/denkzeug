"""Adaptive model fallback state shared across chats and runs.

Tracks consecutive provider/model failures per concrete model ID in SQLite and
resets a model's entry as soon as any call to that model succeeds. When a model
has already failed repeatedly across recent runs, subsequent turns with
fallbacks try it once (disabling Pi's in-place auto-retries) before falling
back immediately to the next model in the chain.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, MutableMapping
from typing import Any, TypedDict

from .db import db

# A healthy model exhausts Pi's normal retry budget (3 retries) before falling
# back. Once at least this many consecutive failures have been recorded without
# a successful call in between, subsequent turns probe the model once and fall
# back immediately on failure.
FAST_FAIL_FAILURE_THRESHOLD = 3


class ModelHealthRecord(TypedDict):
    model: str
    consecutive_failures: int
    last_failed_at: float | None
    last_reason: str | None
    updated_at: float


def _normalize_model(model: str | None) -> str:
    if not isinstance(model, str):
        return ""
    return model.strip()


def record_failure(model: str, *, reason: str | None = None, now: float | None = None) -> int:
    """Increment consecutive failures for a concrete model ID and return the new count."""
    normalized = _normalize_model(model)
    if not normalized:
        return 0
    ts = time.time() if now is None else float(now)
    clean_reason = reason.strip()[:200] if isinstance(reason, str) and reason.strip() else None
    db.execute(
        "INSERT INTO model_health (model, consecutive_failures, last_failed_at, last_reason, updated_at) "
        "VALUES (?, 1, ?, ?, ?) "
        "ON CONFLICT(model) DO UPDATE SET "
        "consecutive_failures = model_health.consecutive_failures + 1, "
        "last_failed_at = excluded.last_failed_at, "
        "last_reason = COALESCE(excluded.last_reason, model_health.last_reason), "
        "updated_at = excluded.updated_at",
        (normalized, ts, clean_reason, ts),
    )
    row = db.one("SELECT consecutive_failures FROM model_health WHERE model = ?", (normalized,))
    return int(row["consecutive_failures"]) if row else 1


def record_success(model: str) -> None:
    """Reset failure state for a concrete model ID once a call goes through."""
    normalized = _normalize_model(model)
    if not normalized:
        return
    db.execute("DELETE FROM model_health WHERE model = ?", (normalized,))


def consecutive_failures(model: str) -> int:
    """Return the current consecutive failure count for a concrete model ID."""
    normalized = _normalize_model(model)
    if not normalized:
        return 0
    row = db.one("SELECT consecutive_failures FROM model_health WHERE model = ?", (normalized,))
    return int(row["consecutive_failures"]) if row else 0


def is_degraded(model: str, *, threshold: int = FAST_FAIL_FAILURE_THRESHOLD) -> bool:
    """Return True when a model has reached the adaptive fast-fail threshold."""
    return consecutive_failures(model) >= max(1, threshold)


def fast_fail_models(
    models: Iterable[str],
    *,
    threshold: int = FAST_FAIL_FAILURE_THRESHOLD,
) -> list[str]:
    """Return the subset of candidate model IDs currently at or above the fast-fail threshold."""
    ordered: list[str] = []
    seen: set[str] = set()
    for raw in models:
        normalized = _normalize_model(raw)
        if normalized and normalized not in seen:
            seen.add(normalized)
            ordered.append(normalized)
    if not ordered:
        return []
    rows = db.query(
        "SELECT model FROM model_health WHERE consecutive_failures >= ?",
        (max(1, threshold),),
    )
    degraded = {str(row["model"]) for row in rows}
    return [model_id for model_id in ordered if model_id in degraded]


def list_degraded(*, threshold: int = FAST_FAIL_FAILURE_THRESHOLD) -> list[ModelHealthRecord]:
    """Return all currently degraded models ordered by failure count descending."""
    rows = db.query(
        "SELECT model, consecutive_failures, last_failed_at, last_reason, updated_at "
        "FROM model_health WHERE consecutive_failures >= ? "
        "ORDER BY consecutive_failures DESC, updated_at DESC",
        (max(1, threshold),),
    )
    return [
        {
            "model": str(row["model"]),
            "consecutive_failures": int(row["consecutive_failures"]),
            "last_failed_at": float(row["last_failed_at"]) if row["last_failed_at"] is not None else None,
            "last_reason": str(row["last_reason"]) if row["last_reason"] is not None else None,
            "updated_at": float(row["updated_at"]),
        }
        for row in rows
    ]


def apply_adaptive_fallback_to_job(
    job: MutableMapping[str, Any],
    *,
    threshold: int = FAST_FAIL_FAILURE_THRESHOLD,
) -> list[str]:
    """Attach the current degraded model IDs to an agent job when fallbacks are configured."""
    raw_fallbacks = job.get("model_fallbacks")
    fallback_ids = [
        str(item["id"]).strip()
        for item in (raw_fallbacks if isinstance(raw_fallbacks, list) else [])
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip()
    ]
    if not fallback_ids:
        job.pop("fast_fail_models", None)
        return []
    primary = _normalize_model(job.get("model"))
    candidates = [primary, *fallback_ids] if primary else fallback_ids
    degraded = fast_fail_models(candidates, threshold=threshold)
    if degraded:
        job["fast_fail_models"] = degraded
    else:
        job.pop("fast_fail_models", None)
    return degraded
