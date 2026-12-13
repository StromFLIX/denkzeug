"""Daily OpenRouter reference data and cost-per-100-requests intelligence routing.

Levels are editable minimum intelligence scores, independent of price and
provider. Eligible models meet or exceed the chosen minimum; selection starts
with the lowest estimated cost per 100 requests and moves right on fallback
within the same integration. Cost per 100 requests combines workspace prompt
and cache usage with each model's OpenRouter output and reasoning token volume
(falling back to OpenRouter's published 100-request cost, then list-rate token
mixes), so verbose reasoning models cannot masquerade as cheap on per-token
rates alone. Stable selection IDs preserve saved agents across level renames.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import statistics
import time
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, NotRequired, TypedDict

from fastapi import HTTPException
from pydantic import TypeAdapter, ValidationError

from . import model_levels, tier_benchmarks
from .backup_write_fence import wait_to_write
from .clients import model_catalog
from .db import db
from .events import bus
from .integrations.registry import instance_label, integration_type
from .pi_package_secrets import seal, unseal
from .reasoning import EFFORTS, ReasoningEffort
from .runtime import forget_catalog
from .usage import _facts, _metrics

log = logging.getLogger("nautionette.model_tiers")

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
OPENROUTER_FIND_URL = "https://openrouter.ai/api/frontend/v1/public/catalog/models/find?fmt=cards&active=true"
OPENROUTER_BENCHMARKS_URL = "https://openrouter.ai/api/frontend/v1/public/stats/rankings/benchmarks"
TIERS = ("cheap", "general", "smart", "genius")
TIER_PREFIX = "tier:"
TIER_PATTERN = re.compile(r"^tier:([a-z0-9][a-z0-9-]{0,39}):(cheap|general|smart|genius)$")


class FailoverSettings(TypedDict):
    sticky_enabled: bool
    sticky_minutes: int


class UsageWeightsResult(TypedDict):
    source: str
    days: int
    window_start: str
    window_end: str
    executions: int
    responses: int
    requests: int
    tokens: dict[str, int]
    per_100_requests: dict[str, float]
    weights: dict[str, float]
    uses_cache_pricing: bool


class RequestTelemetryLookup(TypedDict):
    slug_to_perma: dict[str, str]
    analytics: dict[str, dict[str, float]]
    cost_per_100: dict[str, float]
    benchmark_efforts: dict[tuple[str, str, float], set[ReasoningEffort | None]]


class OpenRouterIndex(TypedDict):
    exact_id: dict[str, dict[str, Any]]
    by_slug: dict[str, list[dict[str, Any]]]
    by_loose: dict[str, list[dict[str, Any]]]
    by_vendor_loose: dict[tuple[str, str], list[dict[str, Any]]]


class PricingLookup(TypedDict):
    index: OpenRouterIndex
    fetched_at: float | None


class TierOption(TypedDict):
    id: str
    integration: str
    gateway: str
    tier: str
    tier_label: str
    min_score: float
    name: str
    primary_model: str
    primary_name: str
    benchmark_reasoning_effort: ReasoningEffort | None
    automatic_reasoning_effort: ReasoningEffort | None
    fallback_models: list[str]
    count: int
    intelligence_index: float | None
    composite_usd_per_million: float | None
    usd_per_100_requests: float | None
    usd_per_100_tasks: NotRequired[float]
    supports_images: bool | None
    supports_reasoning: bool | None
    reasoning_efforts: list[str]
    reasoning_format: str
    api: str | None
    context_length: int | None
    max_input_tokens: int | None
    max_output_tokens: int | None


class FallbackModelInfo(TypedDict):
    id: str
    name: str
    api: str
    supports_images: bool | None
    image_support_reason: str | None
    context_length: int | None
    max_input_tokens: int | None
    max_output_tokens: int | None
    supports_reasoning: bool | None
    reasoning_efforts: list[str]
    reasoning_format: str
    intelligence_index: NotRequired[float]
    composite_usd_per_million: NotRequired[float]
    usd_per_100_requests: NotRequired[float]
    pareto_rank: NotRequired[int]
    pareto_frontier: NotRequired[bool]
    automatic_reasoning_effort: NotRequired[ReasoningEffort]


class ResolvedModelSelection(TypedDict):
    requested: str
    is_tier: bool
    integration: str | None
    tier: str | None
    primary_model: str
    model_info: dict[str, Any]
    fallbacks: list[FallbackModelInfo]
    integration_label: NotRequired[str]
    tier_label: NotRequired[str]
    tier_primary_model: NotRequired[str]
    sticky_failover: NotRequired[bool]
    automatic_reasoning_effort: NotRequired[ReasoningEffort | None]
    benchmark_routing: NotRequired[bool]


class ModelTiersView(TypedDict):
    ready: bool
    stale: bool
    fetched_at: float | None
    fetched_at_iso: str | None
    next_refresh_at: float | None
    next_refresh_at_iso: str | None
    last_attempt_at: NotRequired[float | None]
    last_error: str | None
    source_url: str
    usage: UsageWeightsResult | dict[str, Any] | None
    method: model_levels.TierMethodology | None
    stats: dict[str, Any] | None
    tiers: list[str]
    tier_labels: dict[str, str]
    levels: list[model_levels.IntelligenceLevel]
    failover: FailoverSettings
    clusters: list[model_levels.TierLevelSummary]
    models: list[dict[str, Any]]
    providers: dict[str, dict[str, Any]]
    benchmark: NotRequired[tier_benchmarks.BenchmarkSnapshot]


MANUAL_GROUPS_KEY = "model_tiers_manual_groups"
SNAPSHOT_KEY = "model_tiers_snapshot_v1"
SNAPSHOT_VERSION = 4
BENCHMARK_KEY = "tier_benchmarks_v1"
BENCHMARK_CREDENTIAL_KEY = "tier_benchmarks_credential"
BENCHMARK_NAMESPACE = "tier-benchmarks"
REFRESH_INTERVAL_SECONDS = 86_400.0  # 24 hours
USAGE_LOOKBACK_DAYS = 30
STICKY_FAILOVER_ENABLED_KEY = "model_failover_sticky_enabled"
STICKY_FAILOVER_MINUTES_KEY = "model_failover_sticky_minutes"
DEFAULT_STICKY_FAILOVER_ENABLED = True
DEFAULT_STICKY_FAILOVER_MINUTES = 60
MAX_STICKY_FAILOVER_MINUTES = 10080
# Fallback token mix when the instance has no reported usage yet (90% input, 10% output; 10k tokens/request).
DEFAULT_WEIGHTS = {
    "input": 0.90,
    "output": 0.10,
    "cache_read": 0.0,
    "cache_write": 0.0,
}
DEFAULT_TOKENS_PER_100_REQUESTS = {
    "input": 900_000.0,
    "output": 100_000.0,
    "cache_read": 0.0,
    "cache_write": 0.0,
    "total": 1_000_000.0,
}

_refresh_lock = asyncio.Lock()


def parse_tier_selection(value: str | None) -> tuple[str, str] | None:
    """Parse `tier:<integration>:<tier>` -> (integration, tier), or None."""
    if not isinstance(value, str) or not value.startswith(TIER_PREFIX):
        return None
    match = TIER_PATTERN.fullmatch(value.strip())
    if not match:
        return None
    return str(match.group(1)), str(match.group(2))


def tier_selection_id(integration: str, tier: str) -> str:
    return f"{TIER_PREFIX}{integration}:{tier}"


def is_tier_selection(value: str | None) -> bool:
    return parse_tier_selection(value) is not None


def _decimal_per_million(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not value.is_finite() or value < 0:
        return None
    return float(value * Decimal("1000000"))


def _finite_nonneg(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (ValueError, TypeError):
        return None
    return val if math.isfinite(val) and val >= 0 else None


def effective_cost_per_100_requests(model: dict[str, Any]) -> float:
    """Primary ranking cost: USD per 100 requests, with legacy snapshot fallback."""
    val = model.get("usd_per_100_requests")
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
        return float(val)
    return float(model["composite_usd_per_million"])


def usage_weights(
    *,
    days: int = USAGE_LOOKBACK_DAYS,
    now: float | None = None,
) -> UsageWeightsResult:
    """Compute token mix weights and per-100-request volumes from saved usage over the last N days."""
    end_ts = time.time() if now is None else float(now)
    start_ts = end_ts - days * 86_400.0
    try:
        facts = _facts(start_ts, end_ts, None, db.query)
        metrics = _metrics(facts)
    except Exception:
        log.warning("Could not read usage observations for tier pricing; using defaults", exc_info=True)
        facts = []
        metrics = {"tokens": None, "cost": None, "executions": 0, "responses": 0, "reports": 0}

    raw_tokens = metrics.get("tokens")
    tokens: dict[str, int] = raw_tokens if isinstance(raw_tokens, dict) else {}
    total = int(tokens.get("total") or 0)
    if total <= 0:
        return {
            "source": "default",
            "days": days,
            "window_start": datetime.fromtimestamp(start_ts, tz=UTC).isoformat(),
            "window_end": datetime.fromtimestamp(end_ts, tz=UTC).isoformat(),
            "executions": int(metrics.get("executions") or 0),
            "responses": int(metrics.get("responses") or 0),
            "requests": 0,
            "tokens": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "total": 0},
            "per_100_requests": dict(DEFAULT_TOKENS_PER_100_REQUESTS),
            "weights": dict(DEFAULT_WEIGHTS),
            "uses_cache_pricing": False,
        }

    reported_requests = 0
    for fact in facts:
        tok = fact.get("tokens")
        if not isinstance(tok, dict) or sum(int(v or 0) for v in tok.values()) <= 0:
            continue
        reported_requests += max(1, int(fact.get("reports") or 0))

    reported_requests = max(
        1,
        reported_requests
        or int(metrics.get("reports") or 0)
        or int(metrics.get("responses") or 0)
        or int(metrics.get("executions") or 0),
    )
    input_t = int(tokens.get("input") or 0)
    output_t = int(tokens.get("output") or 0)
    cache_read_t = int(tokens.get("cacheRead") or 0)
    cache_write_t = int(tokens.get("cacheWrite") or 0)
    scale_100 = 100.0 / reported_requests
    weights = {
        "input": input_t / total,
        "output": output_t / total,
        "cache_read": cache_read_t / total,
        "cache_write": cache_write_t / total,
    }
    return {
        "source": "usage",
        "days": days,
        "window_start": datetime.fromtimestamp(start_ts, tz=UTC).isoformat(),
        "window_end": datetime.fromtimestamp(end_ts, tz=UTC).isoformat(),
        "executions": int(metrics.get("executions") or 0),
        "responses": int(metrics.get("responses") or 0),
        "requests": reported_requests,
        "tokens": {
            "input": input_t,
            "output": output_t,
            "cache_read": cache_read_t,
            "cache_write": cache_write_t,
            "total": total,
        },
        "per_100_requests": {
            "input": round(input_t * scale_100, 2),
            "output": round(output_t * scale_100, 2),
            "cache_read": round(cache_read_t * scale_100, 2),
            "cache_write": round(cache_write_t * scale_100, 2),
            "total": round(total * scale_100, 2),
        },
        "weights": weights,
        "uses_cache_pricing": (cache_read_t + cache_write_t) > 0,
    }


def composite_price(
    *,
    input_price: float,
    output_price: float,
    cache_read_price: float | None,
    cache_write_price: float | None,
    weights: dict[str, float],
) -> float:
    """Weighted USD per 1M total tokens, falling back to input price when a model omits cache rates."""
    eff_cache_read = input_price if cache_read_price is None else cache_read_price
    eff_cache_write = input_price if cache_write_price is None else cache_write_price
    return (
        weights["input"] * input_price
        + weights["output"] * output_price
        + weights["cache_read"] * eff_cache_read
        + weights["cache_write"] * eff_cache_write
    )


def request_bundle_cost(
    *,
    input_price: float,
    output_price: float,
    reasoning_price: float | None = None,
    cache_read_price: float | None = None,
    cache_write_price: float | None = None,
    input_tokens_per_100: float,
    output_tokens_per_100: float,
    reasoning_tokens_per_100: float = 0.0,
    cache_read_tokens_per_100: float = 0.0,
    cache_write_tokens_per_100: float = 0.0,
) -> float:
    """USD for 100 requests from token counts per 100 requests and USD/1M list rates."""
    if input_price == 0.0 and output_price == 0.0:
        return 0.0
    eff_cache_read = input_price if cache_read_price is None else cache_read_price
    eff_cache_write = input_price if cache_write_price is None else cache_write_price
    eff_reasoning = output_price if reasoning_price is None else reasoning_price
    out_total = max(0.0, output_tokens_per_100)
    reas = min(max(0.0, reasoning_tokens_per_100), out_total)
    vis_out = max(0.0, out_total - reas)
    return (
        max(0.0, input_tokens_per_100) * input_price
        + max(0.0, cache_read_tokens_per_100) * eff_cache_read
        + max(0.0, cache_write_tokens_per_100) * eff_cache_write
        + vis_out * output_price
        + reas * eff_reasoning
    ) / 1_000_000.0


# The rankings feed labels tested efforts in aa_name, e.g. “(Max, Default
# Fallback)”. Other suffixes (including “Reasoning”) do not specify an effort.
_BENCHMARK_EFFORT = re.compile(r"\(([^(),]+)(?:, Default Fallback)?\)\s*$", re.IGNORECASE)


def _benchmark_effort(name: object) -> ReasoningEffort | None:
    match = _BENCHMARK_EFFORT.search(name) if isinstance(name, str) else None
    value = match[1].strip().lower() if match else None
    return next((effort for effort in EFFORTS if effort != "none" and effort == value), None)


def _build_request_telemetry_lookup(
    find_payload: dict[str, Any] | None,
    benchmarks_payload: dict[str, Any] | None,
) -> RequestTelemetryLookup:
    """Index OpenRouter per-model token analytics and benchmark cost-per-100-requests by slug/permaslug."""
    slug_to_perma: dict[str, str] = {}
    analytics_by_key: dict[str, dict[str, float]] = {}
    cpr_by_key: dict[str, float] = {}
    benchmark_efforts: dict[tuple[str, str, float], set[ReasoningEffort | None]] = {}

    find_data = find_payload.get("data") if isinstance(find_payload, dict) else None
    if isinstance(find_data, dict):
        for item in find_data.get("models") or []:
            if not isinstance(item, dict):
                continue
            slug = str(item.get("slug") or "").strip().lower()
            perma = str(item.get("permaslug") or "").strip().lower()
            if slug and perma:
                slug_to_perma.setdefault(slug, perma)
        raw_analytics = find_data.get("analytics")
        if isinstance(raw_analytics, dict):
            for key, entry in raw_analytics.items():
                if not isinstance(entry, dict):
                    continue
                count = _finite_nonneg(entry.get("count"))
                prompt_tok = _finite_nonneg(entry.get("total_prompt_tokens"))
                comp_tok = _finite_nonneg(entry.get("total_completion_tokens"))
                if not count or count <= 0 or prompt_tok is None or comp_tok is None:
                    continue
                cached_tok = min(prompt_tok, _finite_nonneg(entry.get("total_native_tokens_cached")) or 0.0)
                reas_tok = _finite_nonneg(entry.get("total_native_tokens_reasoning")) or 0.0
                scale = 100.0 / count
                in_100 = max(0.0, prompt_tok - cached_tok) * scale
                cr_100 = cached_tok * scale
                reas_100 = reas_tok * scale
                out_100 = max(comp_tok * scale, reas_100)
                parsed = {
                    "requests": round(count),
                    "input": round(in_100, 2),
                    "cache_read": round(cr_100, 2),
                    "output": round(out_100, 2),
                    "reasoning": round(reas_100, 2),
                    "total": round(in_100 + cr_100 + out_100, 2),
                }
                analytics_by_key[str(key).strip().lower()] = parsed

    bench_data = benchmarks_payload.get("data") if isinstance(benchmarks_payload, dict) else None
    if isinstance(bench_data, dict):
        aa_data = bench_data.get("aaData")
        aa_indexes = aa_data.get("indexes") if isinstance(aa_data, dict) else None
        rankings = aa_indexes.get("intelligence_index") if isinstance(aa_indexes, dict) else None
        if isinstance(rankings, list):
            for row in rankings:
                if not isinstance(row, dict):
                    continue
                or_slug = str(row.get("openrouter_slug") or "").strip().lower()
                perma = str(row.get("permaslug") or "").strip().lower()
                if or_slug and perma:
                    slug_to_perma.setdefault(or_slug, perma)
                    score = row.get("score")
                    if type(score) in (float, int) and 0 <= score <= 100:
                        benchmark_efforts.setdefault((or_slug, perma, float(score)), set()).add(
                            _benchmark_effort(row.get("aa_name"))
                        )
        raw_cpr = bench_data.get("costPerRequest")
        if isinstance(raw_cpr, dict):
            for key, raw_val in raw_cpr.items():
                val = _finite_nonneg(raw_val)
                if val is not None and val > 0:
                    cpr_by_key[str(key).strip().lower()] = val

    return {
        "slug_to_perma": slug_to_perma,
        "analytics": analytics_by_key,
        "cost_per_100": cpr_by_key,
        "benchmark_efforts": benchmark_efforts,
    }


def _lookup_telemetry(
    model_id: str,
    canonical_slug: str,
    is_free: bool,
    telemetry: RequestTelemetryLookup,
) -> tuple[dict[str, float] | None, float | None]:
    lower_id = model_id.strip().lower()
    lower_canon = canonical_slug.strip().lower()
    base_id = _VARIANT_SUFFIX.sub("", lower_id)
    slug_to_perma = telemetry["slug_to_perma"]
    candidates: list[str] = []
    for candidate in (
        lower_canon,
        lower_id,
        slug_to_perma.get(lower_id, ""),
        base_id,
        slug_to_perma.get(base_id, ""),
    ):
        if candidate and candidate not in candidates:
            candidates.append(candidate)

    raw_tokens = next((telemetry["analytics"][c] for c in candidates if c in telemetry["analytics"]), None)
    or_tokens: dict[str, float] | None = (
        {str(k): float(v) for k, v in raw_tokens.items()} if isinstance(raw_tokens, dict) else None
    )
    if is_free:
        return or_tokens, (0.0 if telemetry["cost_per_100"] or or_tokens is not None else None)
    or_cpr = next((telemetry["cost_per_100"][c] for c in candidates if c in telemetry["cost_per_100"]), None)
    return or_tokens, (round(float(or_cpr), 6) if or_cpr is not None else None)


def extract_openrouter_models(
    payload: dict[str, Any],
    weights: dict[str, float],
    *,
    find_payload: dict[str, Any] | None = None,
    benchmarks_payload: dict[str, Any] | None = None,
    usage: UsageWeightsResult | None = None,
) -> dict[str, Any]:
    """Filter OpenRouter models to scored, non-batch entries and price 100 requests."""
    items = payload.get("data") if isinstance(payload, dict) else []
    if not isinstance(items, list):
        items = []

    telemetry = _build_request_telemetry_lookup(find_payload, benchmarks_payload)
    scored: list[dict[str, Any]] = []
    excluded_batch = 0
    excluded_unscored = 0
    excluded_unpriced = 0

    for item in items:
        if not isinstance(item, dict):
            continue
        model_id = item.get("id")
        if not isinstance(model_id, str) or not model_id:
            continue
        benchmarks = item.get("benchmarks")
        aa = benchmarks.get("artificial_analysis") if isinstance(benchmarks, dict) else None
        raw_score = aa.get("intelligence_index") if isinstance(aa, dict) else None
        if raw_score is None or not isinstance(raw_score, (int, float)) or isinstance(raw_score, bool):
            excluded_unscored += 1
            continue
        score = float(raw_score)
        if not math.isfinite(score):
            excluded_unscored += 1
            continue
        if ":batch" in model_id:
            excluded_batch += 1
            continue

        pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else {}
        input_p = _decimal_per_million(pricing.get("prompt"))
        output_p = _decimal_per_million(pricing.get("completion"))
        if input_p is None or output_p is None:
            excluded_unpriced += 1
            continue
        reasoning_p = _decimal_per_million(pricing.get("internal_reasoning"))
        cache_read_p = _decimal_per_million(pricing.get("input_cache_read"))
        cache_write_p = _decimal_per_million(pricing.get("input_cache_write"))
        comp = composite_price(
            input_price=input_p,
            output_price=output_p,
            cache_read_price=cache_read_p,
            cache_write_price=cache_write_p,
            weights=weights,
        )
        canonical_slug = str(item.get("canonical_slug") or model_id)
        # Only attach the effort to the same reference version and score. Do
        # not inherit it from similar names or from a different evaluation.
        efforts = telemetry["benchmark_efforts"].get((model_id.lower(), canonical_slug.lower(), score), set())
        benchmark_effort = next(iter(efforts)) if len(efforts) == 1 else None
        is_free = input_p == 0.0 and output_p == 0.0
        or_tokens, or_cpr = _lookup_telemetry(model_id, canonical_slug, is_free, telemetry)
        vendor, _, slug = model_id.partition("/")
        scored.append(
            {
                "id": model_id,
                "canonical_slug": canonical_slug,
                "name": str(item.get("name") or model_id),
                "provider": vendor if slug else "other",
                "intelligence_index": round(score, 4),
                "benchmark_reasoning_effort": benchmark_effort,
                "input_usd_per_million": round(input_p, 6),
                "output_usd_per_million": round(output_p, 6),
                "reasoning_usd_per_million": round(reasoning_p, 6) if reasoning_p is not None else None,
                "cache_read_usd_per_million": round(cache_read_p, 6) if cache_read_p is not None else None,
                "cache_write_usd_per_million": round(cache_write_p, 6) if cache_write_p is not None else None,
                "composite_usd_per_million": round(comp, 6),
                "openrouter_tokens_per_100_requests": or_tokens,
                "openrouter_usd_per_100_requests": or_cpr,
                "is_free": is_free,
            }
        )

    pricing_summary = _apply_per_100_request_pricing(scored, weights=weights, usage=usage)
    return {
        "models": scored,
        "total_catalog": len(items),
        "excluded_batch": excluded_batch,
        "excluded_unscored": excluded_unscored,
        "excluded_unpriced": excluded_unpriced,
        "with_request_tokens": sum(1 for m in scored if m["openrouter_tokens_per_100_requests"] is not None),
        "with_openrouter_request_cost": sum(
            1 for m in scored if m["openrouter_usd_per_100_requests"] is not None
        ),
        "pricing": pricing_summary,
    }


def _apply_per_100_request_pricing(
    scored: list[dict[str, Any]],
    *,
    weights: dict[str, float],
    usage: UsageWeightsResult | None,
) -> dict[str, Any]:
    """Populate `usd_per_100_requests`, `tokens_per_100_requests` and `cost_source` in place."""
    with_or_tokens = [m for m in scored if isinstance(m.get("openrouter_tokens_per_100_requests"), dict)]
    has_or_cpr = any(m.get("openrouter_usd_per_100_requests") is not None for m in scored)
    usage_has_data = bool(usage and usage.get("source") == "usage" and (usage.get("requests") or 0) > 0)
    ws_per_100 = (usage or {}).get("per_100_requests") or {}

    if with_or_tokens:
        med_or_in = float(
            statistics.median(m["openrouter_tokens_per_100_requests"]["input"] for m in with_or_tokens)
        )
        med_or_cr = float(
            statistics.median(m["openrouter_tokens_per_100_requests"]["cache_read"] for m in with_or_tokens)
        )
        med_or_out = float(
            statistics.median(m["openrouter_tokens_per_100_requests"]["output"] for m in with_or_tokens)
        )
        med_or_reas = float(
            statistics.median(m["openrouter_tokens_per_100_requests"]["reasoning"] for m in with_or_tokens)
        )
        if usage_has_data:
            base_in = float(ws_per_100.get("input") or 0.0)
            base_cr = float(ws_per_100.get("cache_read") or 0.0)
            base_cw = float(ws_per_100.get("cache_write") or 0.0)
            cost_basis = "workspace_and_openrouter_tokens"
        else:
            base_in = med_or_in
            base_cr = med_or_cr
            base_cw = 0.0
            cost_basis = "openrouter_tokens"

        for model in scored:
            or_tok = model["openrouter_tokens_per_100_requests"]
            if or_tok is not None:
                eff_out = float(or_tok["output"])
                eff_reas = min(eff_out, float(or_tok["reasoning"]))
                source = cost_basis
            elif not usage_has_data and model["openrouter_usd_per_100_requests"] is not None:
                model["tokens_per_100_requests"] = None
                model["usd_per_100_requests"] = round(float(model["openrouter_usd_per_100_requests"]), 6)
                model["cost_source"] = "openrouter_requests"
                continue
            else:
                eff_out = med_or_out
                eff_reas = min(eff_out, med_or_reas)
                source = f"{cost_basis}_median_fallback"

            bundle = {
                "input": round(base_in, 2),
                "cache_read": round(base_cr, 2),
                "cache_write": round(base_cw, 2),
                "output": round(eff_out, 2),
                "reasoning": round(eff_reas, 2),
                "total": round(base_in + base_cr + base_cw + eff_out, 2),
            }
            usd_100 = request_bundle_cost(
                input_price=model["input_usd_per_million"],
                output_price=model["output_usd_per_million"],
                reasoning_price=model["reasoning_usd_per_million"],
                cache_read_price=model["cache_read_usd_per_million"],
                cache_write_price=model["cache_write_usd_per_million"],
                input_tokens_per_100=base_in,
                output_tokens_per_100=eff_out,
                reasoning_tokens_per_100=eff_reas,
                cache_read_tokens_per_100=base_cr,
                cache_write_tokens_per_100=base_cw,
            )
            model["tokens_per_100_requests"] = bundle
            model["usd_per_100_requests"] = round(usd_100, 6)
            model["cost_source"] = source

        return {
            "cost_basis": cost_basis,
            "prompt_per_100_requests": {
                "input": round(base_in, 2),
                "cache_read": round(base_cr, 2),
                "cache_write": round(base_cw, 2),
                "total": round(base_in + base_cr + base_cw, 2),
            },
        }

    if has_or_cpr:
        cpr_values = [
            float(m["openrouter_usd_per_100_requests"])
            for m in scored
            if m["openrouter_usd_per_100_requests"] is not None and not m["is_free"]
        ]
        fallback_in = float(ws_per_100.get("input", 1_000_000.0 * weights["input"]))
        fallback_cr = float(ws_per_100.get("cache_read", 1_000_000.0 * weights["cache_read"]))
        fallback_cw = float(ws_per_100.get("cache_write", 1_000_000.0 * weights["cache_write"]))
        fallback_out = float(ws_per_100.get("output", 1_000_000.0 * weights["output"]))
        for model in scored:
            if model["openrouter_usd_per_100_requests"] is not None:
                model["tokens_per_100_requests"] = None
                model["usd_per_100_requests"] = round(float(model["openrouter_usd_per_100_requests"]), 6)
                model["cost_source"] = "openrouter_requests"
            else:
                usd_100 = request_bundle_cost(
                    input_price=model["input_usd_per_million"],
                    output_price=model["output_usd_per_million"],
                    reasoning_price=model["reasoning_usd_per_million"],
                    cache_read_price=model["cache_read_usd_per_million"],
                    cache_write_price=model["cache_write_usd_per_million"],
                    input_tokens_per_100=fallback_in,
                    output_tokens_per_100=fallback_out,
                    cache_read_tokens_per_100=fallback_cr,
                    cache_write_tokens_per_100=fallback_cw,
                )
                model["tokens_per_100_requests"] = {
                    "input": round(fallback_in, 2),
                    "cache_read": round(fallback_cr, 2),
                    "cache_write": round(fallback_cw, 2),
                    "output": round(fallback_out, 2),
                    "reasoning": 0.0,
                    "total": round(fallback_in + fallback_cr + fallback_cw + fallback_out, 2),
                }
                model["usd_per_100_requests"] = round(usd_100, 6)
                model["cost_source"] = "workspace_tokens" if usage_has_data else "default_tokens"
        return {
            "cost_basis": "openrouter_requests" if cpr_values or scored else "default_tokens",
            "prompt_per_100_requests": None,
        }

    # Pure `/api/v1/models` fallback when neither optional telemetry feed is available.
    if usage_has_data:
        base_in = float(ws_per_100.get("input") or 0.0)
        base_cr = float(ws_per_100.get("cache_read") or 0.0)
        base_cw = float(ws_per_100.get("cache_write") or 0.0)
        base_out = float(ws_per_100.get("output") or 0.0)
        cost_basis = "workspace_tokens"
    else:
        base_in = 1_000_000.0 * weights["input"]
        base_cr = 1_000_000.0 * weights["cache_read"]
        base_cw = 1_000_000.0 * weights["cache_write"]
        base_out = 1_000_000.0 * weights["output"]
        cost_basis = "default_tokens"

    bundle = {
        "input": round(base_in, 2),
        "cache_read": round(base_cr, 2),
        "cache_write": round(base_cw, 2),
        "output": round(base_out, 2),
        "reasoning": 0.0,
        "total": round(base_in + base_cr + base_cw + base_out, 2),
    }
    for model in scored:
        usd_100 = request_bundle_cost(
            input_price=model["input_usd_per_million"],
            output_price=model["output_usd_per_million"],
            reasoning_price=model["reasoning_usd_per_million"],
            cache_read_price=model["cache_read_usd_per_million"],
            cache_write_price=model["cache_write_usd_per_million"],
            input_tokens_per_100=base_in,
            output_tokens_per_100=base_out,
            cache_read_tokens_per_100=base_cr,
            cache_write_tokens_per_100=base_cw,
        )
        model["tokens_per_100_requests"] = dict(bundle)
        model["usd_per_100_requests"] = round(usd_100, 6)
        model["cost_source"] = cost_basis
    return {
        "cost_basis": cost_basis,
        "prompt_per_100_requests": {
            "input": round(base_in, 2),
            "cache_read": round(base_cr, 2),
            "cache_write": round(base_cw, 2),
            "total": round(base_in + base_cr + base_cw, 2),
        },
    }


def _dominates(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """True when model `a` is strictly Pareto-better than `b` (smarter and cheaper/equal per 100 req)."""
    a_score, b_score = a["intelligence_index"], b["intelligence_index"]
    a_price, b_price = effective_cost_per_100_requests(a), effective_cost_per_100_requests(b)
    return bool((a_score >= b_score and a_price <= b_price) and (a_score > b_score or a_price < b_price))


def pareto_order(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order eligible models by cost per 100 requests, retaining Pareto-layer diagnostics.

    After a failed cheapest model is removed, the next cheapest qualifying
    model belongs to the remaining Pareto frontier. Intelligence breaks cost
    ties; the stable ID makes selection deterministic.
    """
    remaining = list(models)
    ordered: list[dict[str, Any]] = []
    layer = 0
    while remaining:
        layer += 1
        frontier: list[dict[str, Any]] = []
        rest: list[dict[str, Any]] = []
        for candidate in remaining:
            if any(_dominates(other, candidate) for other in remaining if other is not candidate):
                rest.append(candidate)
            else:
                frontier.append(candidate)
        frontier.sort(
            key=lambda m: (
                -m["intelligence_index"],
                effective_cost_per_100_requests(m),
                str(m.get("id", "")),
            )
        )
        for item in frontier:
            ordered.append(
                {
                    **item,
                    "pareto_layer": layer,
                    "pareto_frontier": layer == 1,
                    "pareto_rank": len(ordered) + 1,
                }
            )
        remaining = rest
    # Lowest cost per 100 requests first, then move right in cost on fallback.
    # Pareto labels remain useful diagnostics; recomputing the frontier after
    # removing each failed cheapest model produces this same cost-first order.
    ordered.sort(key=lambda m: (effective_cost_per_100_requests(m), -m["intelligence_index"], m["id"]))
    return [{**model, "pareto_rank": rank} for rank, model in enumerate(ordered, 1)]


# ------------------------------------------------------- provider model mapping

_DATE_SUFFIX = re.compile(r"(?:[-_](?:20\d{2}[-_]?\d{2}[-_]?\d{2}|\d{4}))+$")
_VARIANT_SUFFIX = re.compile(r":(?:free|beta|extended|thinking|exacto|nitro|floor)$")


def _normalize_slug(value: str) -> str:
    """Canonical comparison key for matching provider IDs to OpenRouter IDs."""
    text = value.strip().lower()
    text = _VARIANT_SUFFIX.sub("", text)
    # Unify dots/underscores/hyphens only in secondary lookups; keep exact form first.
    return text


def _loose_slug(value: str) -> str:
    text = _normalize_slug(value)
    text = _DATE_SUFFIX.sub("", text)
    # Normalize separator variations like claude-sonnet-4-5 vs claude-sonnet-4.5
    text = re.sub(r"(\d)-(\d)", r"\1.\2", text)
    text = re.sub(r"[^a-z0-9.]+", "-", text).strip("-")
    return text


def _build_openrouter_index(or_models: list[dict[str, Any]]) -> OpenRouterIndex:
    exact_id: dict[str, dict[str, Any]] = {}
    by_slug: dict[str, list[dict[str, Any]]] = {}
    by_loose: dict[str, list[dict[str, Any]]] = {}
    by_vendor_loose: dict[tuple[str, str], list[dict[str, Any]]] = {}

    for model in or_models:
        mid = model["id"].lower()
        exact_id[mid] = model
        # Prefer non-free canonical entries when matching by slug so paid provider
        # routes don't accidentally inherit $0 pricing from a `:free` OpenRouter twin.
        if model["id"].endswith(":free"):
            continue
        vendor, _, tail = mid.partition("/")
        slug = tail or mid
        by_slug.setdefault(slug, []).append(model)
        loose = _loose_slug(slug)
        by_loose.setdefault(loose, []).append(model)
        if tail:
            by_vendor_loose.setdefault((vendor, loose), []).append(model)
            # Also index canonical_slug if distinct
            canonical = str(model.get("canonical_slug") or "").lower()
            if canonical and canonical != mid:
                exact_id.setdefault(canonical, model)
                c_vendor, _, c_tail = canonical.partition("/")
                if c_tail:
                    c_loose = _loose_slug(c_tail)
                    by_loose.setdefault(c_loose, []).append(model)
                    by_vendor_loose.setdefault((c_vendor, c_loose), []).append(model)

    return {
        "exact_id": exact_id,
        "by_slug": by_slug,
        "by_loose": by_loose,
        "by_vendor_loose": by_vendor_loose,
    }


def _pick_single(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not candidates:
        return None
    unique = {c["id"]: c for c in candidates}
    if len(unique) == 1:
        return next(iter(unique.values()))
    return None


def match_catalog_model(
    catalog_model: dict[str, Any],
    index: OpenRouterIndex,
) -> tuple[dict[str, Any] | None, str | None]:
    """Reliably map a Denkzeug catalog model onto an OpenRouter analyzed entry.

    Returns (openrouter_entry, match_reason) or (None, None) when no reliable match exists.
    Never guesses ambiguously across vendors or unrelated model families.
    """
    model_id = str(catalog_model.get("id") or "")
    if not model_id or model_id.startswith(("~", TIER_PREFIX)) or ":batch" in model_id:
        return None, None

    integration = str(catalog_model.get("integration") or "")
    int_type = integration_type(integration) if integration else None
    provider = str(catalog_model.get("provider") or "").lower()

    lower_id = model_id.lower()
    # 1. Exact OpenRouter ID match (OpenRouter integration or already vendor/model).
    if lower_id in index["exact_id"]:
        return index["exact_id"][lower_id], "exact_id"

    # Strip the integration prefix (e.g. copilot/, openai/, anthropic/, groq/, custom-x/).
    _, sep, bare = lower_id.partition("/")
    bare_id = bare if sep else lower_id

    # If the bare ID itself is an exact OpenRouter ID (e.g., custom/openai/gpt-6.2-sol)
    if bare_id in index["exact_id"]:
        return index["exact_id"][bare_id], "exact_bare_id"

    # 2. Direct vendor/bare match when provider slug is known.
    vendor_aliases = {
        "openai": ("openai",),
        "anthropic": ("anthropic",),
        "google": ("google",),
        "deepseek": ("deepseek",),
        "mistral": ("mistralai", "mistral"),
        "xai": ("x-ai", "xai"),
        "x-ai": ("x-ai", "xai"),
        "meta": ("meta-llama", "meta"),
        "qwen": ("qwen",),
        "moonshotai": ("moonshotai",),
        "cohere": ("cohere",),
        "nvidia": ("nvidia",),
    }
    candidate_vendors = list(vendor_aliases.get(provider, (provider,) if provider else ()))
    if int_type in vendor_aliases:
        for v in vendor_aliases[int_type]:
            if v not in candidate_vendors:
                candidate_vendors.append(v)

    for vendor in candidate_vendors:
        key = f"{vendor}/{bare_id}"
        if key in index["exact_id"]:
            return index["exact_id"][key], "vendor_exact"

    # 3. Exact slug match (unambiguous across OpenRouter).
    if matched := _pick_single(index["by_slug"].get(bare_id, [])):
        return matched, "exact_slug"

    # 4. Normalized loose slug with vendor constraint (handles date suffixes & 4-5 vs 4.5).
    loose = _loose_slug(bare_id)
    for vendor in candidate_vendors:
        if matched := _pick_single(index["by_vendor_loose"].get((vendor, loose), [])):
            return matched, "vendor_normalized"

    # 5. Unambiguous normalized slug across OpenRouter (e.g., Copilot exposes `claude-sonnet-5.5`
    #    with provider `copilot` when metadata is missing).
    if matched := _pick_single(index["by_loose"].get(loose, [])):
        return matched, "normalized_slug"

    return None, None


def map_providers(
    catalog_models: list[dict[str, Any]],
    analyzed_models: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Map each configured integration's catalog models onto the global tiers and Pareto order."""
    index = _build_openrouter_index(analyzed_models)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for model in catalog_models:
        integration = model.get("integration")
        if not integration:
            continue
        grouped.setdefault(str(integration), []).append(model)

    providers: dict[str, dict[str, Any]] = {}
    for integration, models in sorted(grouped.items()):
        by_tier: dict[str, list[dict[str, Any]]] = {tier: [] for tier in TIERS}
        levels = model_levels.current()
        labels = {level["key"]: level["name"] for level in levels}
        unmatched: list[dict[str, Any]] = []
        matched_count = 0

        for model in models:
            or_entry, reason = match_catalog_model(model, index)
            if or_entry is None:
                unmatched.append({"id": model["id"], "name": model.get("name") or model["id"]})
                continue
            matched_count += 1
            cost_100 = effective_cost_per_100_requests(or_entry)
            eligible = [level for level in levels if or_entry["intelligence_index"] >= level["min_score"]]
            for level in eligible:
                by_tier[level["key"]].append(
                    {
                        "id": model["id"],
                        "name": model.get("name") or model["id"],
                        "provider": model.get("provider") or or_entry["provider"],
                        "integration": integration,
                        "openrouter_id": or_entry["id"],
                        "match_reason": reason,
                        "tier": level["key"],
                        "intelligence_index": or_entry["intelligence_index"],
                        "input_usd_per_million": or_entry["input_usd_per_million"],
                        "output_usd_per_million": or_entry["output_usd_per_million"],
                        "reasoning_usd_per_million": or_entry.get("reasoning_usd_per_million"),
                        "cache_read_usd_per_million": or_entry["cache_read_usd_per_million"],
                        "cache_write_usd_per_million": or_entry["cache_write_usd_per_million"],
                        "composite_usd_per_million": or_entry["composite_usd_per_million"],
                        "usd_per_100_requests": cost_100,
                        "openrouter_usd_per_100_requests": or_entry.get("openrouter_usd_per_100_requests"),
                        "tokens_per_100_requests": or_entry.get("tokens_per_100_requests"),
                        "openrouter_tokens_per_100_requests": or_entry.get(
                            "openrouter_tokens_per_100_requests"
                        ),
                        "cost_source": or_entry.get("cost_source"),
                        "is_free": or_entry["is_free"],
                        "api": model.get("api"),
                        "supports_images": model.get("supports_images"),
                        "context_length": model.get("context_length"),
                        "max_input_tokens": model.get("max_input_tokens"),
                        "max_output_tokens": model.get("max_output_tokens"),
                        "supports_reasoning": model.get("supports_reasoning"),
                        "reasoning_efforts": model.get("reasoning_efforts", []),
                        "reasoning_format": model.get("reasoning_format", "openai"),
                        "benchmark_reasoning_effort": or_entry.get("benchmark_reasoning_effort"),
                    }
                )

        # Minimums overlap: stronger models also satisfy weaker levels. No
        # statistical reassignment or cross-level suppression is needed.
        tiers_summary: dict[str, dict[str, Any]] = {}
        for tier in TIERS:
            ordered = pareto_order(by_tier[tier])
            tiers_summary[tier] = {
                "tier": tier,
                "label": labels[tier],
                "min_score": next(level["min_score"] for level in levels if level["key"] == tier),
                "selection_id": tier_selection_id(integration, tier),
                "available": bool(ordered),
                "disabled_reason": None if ordered else "unmapped",
                "count": len(ordered),
                "primary": ordered[0] if ordered else None,
                "fallbacks": ordered[1:],
                "models": ordered,
            }

        providers[integration] = {
            "integration": integration,
            "label": instance_label(integration),
            "total_models": len(models),
            "matched_models": matched_count,
            "unmatched_models": len(unmatched),
            "available_tiers": [tier for tier in TIERS if tiers_summary[tier]["available"]],
            "tiers": tiers_summary,
        }

    return providers


# --------------------------------------------------------- persistence & refresh


def benchmark_snapshot() -> tier_benchmarks.BenchmarkSnapshot | None:
    raw = db.get_setting(BENCHMARK_KEY, None)
    if raw is None:
        return None
    try:
        return tier_benchmarks.snapshot_adapter.validate_python(raw, strict=True)
    except ValidationError:
        raise HTTPException(
            503, "The benchmark snapshot is invalid. Refresh or reconnect Artificial Analysis."
        ) from None


def _benchmark_routes(
    models: list[dict[str, Any]], benchmark: tier_benchmarks.BenchmarkSnapshot
) -> dict[str, dict[str, Any]]:
    by_reference: dict[str, list[tier_benchmarks.BenchmarkPoint]] = {}
    for point in benchmark["points"]:
        if point["reference_id"] and point["benchmark_reasoning_effort"] is not None:
            for reference in {point["reference_id"], point["canonical_id"]}:
                if reference:
                    by_reference.setdefault(reference, []).append(point)

    grouped: dict[str, list[dict[str, Any]]] = {}
    counts: dict[str, int] = {}
    for model in models:
        integration = model.get("integration")
        if not integration:
            continue
        counts[integration] = counts.get(integration, 0) + 1
        route_id = str(model["id"]).casefold()
        if route_id.startswith("~") or ":" in route_id:
            continue
        _, _, bare = route_id.partition("/")
        vendor = tier_benchmarks.vendor_id(str(model.get("provider") or ""))
        # Only exact serving IDs or vendor + exact native ID; no date stripping,
        # approximate names or cross-vendor matches for benchmark routing.
        references = (route_id, bare) if "/" in bare else (route_id, f"{vendor}/{bare}")
        mapped = next((by_reference[key] for key in references if key in by_reference), [])
        for point in mapped:
            effort = point["benchmark_reasoning_effort"]
            if model.get("supports_reasoning") is False or effort not in (
                model.get("reasoning_efforts") or []
            ):
                continue
            grouped.setdefault(integration, []).append({**model, **point, "name": model["name"]})

    providers: dict[str, dict[str, Any]] = {}
    levels = model_levels.current()
    for integration, total in sorted(counts.items()):
        pairs = sorted(
            grouped.get(integration, []),
            key=lambda p: (p["usd_per_100_tasks"], -p["intelligence_index"], p["id"], p["pair_id"]),
        )
        tiers: dict[str, dict[str, Any]] = {}
        for level in levels:
            key = level["key"]
            ordered: list[dict[str, Any]] = []
            seen: set[str] = set()
            for pair in pairs:
                if pair["intelligence_index"] < level["min_score"] or pair["id"] in seen:
                    continue
                seen.add(pair["id"])
                # A fallback is another route, not another attempt on a failed model.
                ordered.append({**pair, "pareto_rank": len(ordered) + 1})
            tiers[key] = {
                "tier": key,
                "label": level["name"],
                "min_score": level["min_score"],
                "selection_id": tier_selection_id(integration, key),
                "available": bool(ordered),
                "disabled_reason": None if ordered else "unmapped",
                "count": len(ordered),
                "primary": ordered[0] if ordered else None,
                "fallbacks": ordered[1:],
                "models": ordered,
            }
        matched = len({pair["id"] for pair in pairs})
        providers[integration] = {
            "integration": integration,
            "label": instance_label(integration),
            "total_models": total,
            "matched_models": matched,
            "unmatched_models": total - matched,
            "benchmark_pairs": pairs,
            "available_tiers": [key for key, tier in tiers.items() if tier["available"]],
            "tiers": tiers,
        }
    return providers


async def _fetch_benchmark(api_key: str) -> tier_benchmarks.BenchmarkSnapshot:
    (version, rows), references, rankings = await asyncio.gather(
        tier_benchmarks.fetch(api_key),
        _optional_payload(OPENROUTER_MODELS_URL),
        _optional_payload(OPENROUTER_BENCHMARKS_URL),
    )
    if references is None or not isinstance(references.get("data"), list) or rankings is None:
        raise ValueError("Could not load OpenRouter model references. Try again.")
    snapshot = tier_benchmarks.build_snapshot(rows, version, references["data"], rankings)
    if not snapshot["points"]:
        raise ValueError("Artificial Analysis returned no scores with benchmark costs.")
    now = time.time()
    return {**snapshot, "fetched_at": now, "last_attempt_at": now, "last_error": None}


async def configure_benchmarks(api_key: str) -> ModelTiersView:
    async with _refresh_lock:
        try:
            snapshot = await _fetch_benchmark(api_key)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        models = await load_catalog_models()
        if not any(provider["available_tiers"] for provider in _benchmark_routes(models, snapshot).values()):
            raise HTTPException(
                422, "No connected provider can run a benchmarked model and effort that meets a tier minimum."
            )
        db.save_settings(
            {
                BENCHMARK_KEY: snapshot,
                BENCHMARK_CREDENTIAL_KEY: seal({"key": api_key}, namespace=BENCHMARK_NAMESPACE),
            }
        )
        _notify_routing_changed()
        return await view(catalog_models=models)


async def disconnect_benchmarks() -> None:
    async with _refresh_lock:
        db.save_settings({BENCHMARK_KEY: None, BENCHMARK_CREDENTIAL_KEY: None})
        _notify_routing_changed()


async def disconnect_feed() -> None:
    async with _refresh_lock:
        db.save_settings({SNAPSHOT_KEY: None, BENCHMARK_KEY: None, BENCHMARK_CREDENTIAL_KEY: None})
        _notify_routing_changed()


def _notify_routing_changed() -> None:
    forget_catalog()
    bus.publish("model_tiers.changed", {})


async def _refresh_benchmark(previous: tier_benchmarks.BenchmarkSnapshot) -> None:
    # Called under the same lock as enable/disable, so a refresh cannot restore a removed key.
    try:
        sealed = db.get_setting(BENCHMARK_CREDENTIAL_KEY, None)
        key = unseal(sealed, namespace=BENCHMARK_NAMESPACE).get("key") if isinstance(sealed, str) else None
        if not isinstance(key, str) or not key:
            raise ValueError("Add an Artificial Analysis API key again to refresh benchmarks.")
        updated = await _fetch_benchmark(key)
        if not any(p["reference_id"] and p["benchmark_reasoning_effort"] for p in updated["points"]):
            raise ValueError("No benchmarked efforts could be matched to model references.")
    except (ValueError, HTTPException) as exc:
        updated = {
            **previous,
            "last_attempt_at": time.time(),
            "last_error": str(exc.detail) if isinstance(exc, HTTPException) else str(exc),
        }
    db.set_setting(BENCHMARK_KEY, updated)
    _notify_routing_changed()


def stored_snapshot() -> dict[str, Any] | None:
    raw = db.get_setting(SNAPSHOT_KEY, None)
    return raw if isinstance(raw, dict) and isinstance(raw.get("models"), list) else None


def pricing_index(snapshot: dict[str, Any] | None = None) -> PricingLookup | None:
    """Build an OpenRouter pricing lookup index from the stored model-tiers snapshot."""
    snap = stored_snapshot() if snapshot is None else snapshot
    if not isinstance(snap, dict) or not isinstance(snap.get("models"), list) or not snap["models"]:
        return None
    fetched_at = snap.get("fetched_at")
    return {
        "index": _build_openrouter_index(snap["models"]),
        "fetched_at": float(fetched_at) if isinstance(fetched_at, (int, float)) else None,
    }


def match_model_pricing(model_id: str | None, lookup: PricingLookup | None) -> dict[str, Any] | None:
    """Resolve OpenRouter per-million USD rates for a saved usage model ID."""
    if not model_id or not lookup:
        return None
    text = str(model_id).strip()
    if not text:
        return None
    integration, sep, _ = text.partition("/")
    catalog_model = {"id": text, "integration": integration if sep else ""}
    matched, _ = match_catalog_model(catalog_model, lookup["index"])
    return matched


def token_cost_usd(tokens: dict[str, int] | None, rates: dict[str, Any] | None) -> dict[str, float] | None:
    """Compute estimated USD cost per token category from OpenRouter per-million rates."""
    if not isinstance(tokens, dict) or not isinstance(rates, dict):
        return None
    input_p = _finite_nonneg(rates.get("input_usd_per_million"))
    output_p = _finite_nonneg(rates.get("output_usd_per_million"))
    if input_p is None or output_p is None:
        return None
    cache_read_p = _finite_nonneg(rates.get("cache_read_usd_per_million"))
    cache_write_p = _finite_nonneg(rates.get("cache_write_usd_per_million"))
    eff_cache_read = input_p if cache_read_p is None else cache_read_p
    eff_cache_write = input_p if cache_write_p is None else cache_write_p
    return {
        "input": max(0, int(tokens.get("input") or 0)) * input_p / 1_000_000.0,
        "output": max(0, int(tokens.get("output") or 0)) * output_p / 1_000_000.0,
        "cacheRead": max(0, int(tokens.get("cacheRead") or 0)) * eff_cache_read / 1_000_000.0,
        "cacheWrite": max(0, int(tokens.get("cacheWrite") or 0)) * eff_cache_write / 1_000_000.0,
    }


def snapshot_is_stale(snapshot: dict[str, Any] | None, *, now: float | None = None) -> bool:
    if not snapshot or snapshot.get("version") != SNAPSHOT_VERSION:
        return True
    fetched_at = snapshot.get("fetched_at")
    if not isinstance(fetched_at, (int, float)):
        return True
    current = time.time() if now is None else float(now)
    return (current - float(fetched_at)) >= REFRESH_INTERVAL_SECONDS


async def _optional_payload(url: str) -> dict[str, Any] | None:
    try:
        data = await model_catalog.payload(url)
        return data if isinstance(data, dict) else None
    except Exception as exc:
        log.warning("Optional OpenRouter telemetry fetch failed (%s): %s", url, exc)
        return None


async def refresh(
    *,
    catalog_models: list[dict[str, Any]] | None = None,
    openrouter_payload: dict[str, Any] | None = None,
    find_payload: dict[str, Any] | None = None,
    benchmarks_payload: dict[str, Any] | None = None,
    force: bool = True,
    enabled_only: bool = False,
) -> ModelTiersView:
    """Fetch scored OpenRouter models + request telemetry, compute 100-request costs, and persist."""
    async with _refresh_lock:
        existing = stored_snapshot()
        benchmark = benchmark_snapshot()
        if enabled_only and not (existing or benchmark):
            return await view(catalog_models=catalog_models)
        if benchmark:
            if force or _benchmark_due(benchmark):
                await _refresh_benchmark(benchmark)
            if not existing and enabled_only:
                return await view(catalog_models=catalog_models)
        if not force and not snapshot_is_stale(existing):
            assert existing is not None
            return await view(catalog_models=catalog_models, snapshot=existing)

        now = time.time()
        usage_info = usage_weights(now=now)
        try:
            if openrouter_payload is not None:
                payload = openrouter_payload
                resolved_find = find_payload
                resolved_benchmarks = benchmarks_payload
            else:
                payload, resolved_find, resolved_benchmarks = await asyncio.gather(
                    model_catalog.payload(OPENROUTER_MODELS_URL),
                    _optional_payload(OPENROUTER_FIND_URL)
                    if find_payload is None
                    else asyncio.sleep(0, result=find_payload),
                    _optional_payload(OPENROUTER_BENCHMARKS_URL)
                    if benchmarks_payload is None
                    else asyncio.sleep(0, result=benchmarks_payload),
                )
            extracted = extract_openrouter_models(
                payload,
                usage_info["weights"],
                find_payload=resolved_find,
                benchmarks_payload=resolved_benchmarks,
                usage=usage_info,
            )
            if not extracted["models"]:
                raise ValueError("The catalog returned no scored, priced models")
            tagged, clusters, method = model_levels.classify(pareto_order(extracted["models"]))
        except Exception as exc:
            log.warning("Model tier refresh failed: %s", exc)
            if existing is not None:
                updated = {
                    **existing,
                    "last_attempt_at": now,
                    "last_error": str(exc) or type(exc).__name__,
                }
                db.save_settings({SNAPSHOT_KEY: updated})
                return await view(catalog_models=catalog_models, snapshot=updated)
            if benchmark_snapshot() is not None:
                return await view(catalog_models=catalog_models)
            raise HTTPException(503, f"Could not fetch OpenRouter benchmark catalog: {exc}") from exc

        usage_info = {**usage_info, **extracted["pricing"]}

        snapshot = {
            "version": SNAPSHOT_VERSION,
            "fetched_at": now,
            "fetched_at_iso": datetime.fromtimestamp(now, tz=UTC).isoformat(),
            "next_refresh_at": now + REFRESH_INTERVAL_SECONDS,
            "next_refresh_at_iso": datetime.fromtimestamp(now + REFRESH_INTERVAL_SECONDS, tz=UTC).isoformat(),
            "last_attempt_at": now,
            "last_error": None,
            "source_url": OPENROUTER_MODELS_URL,
            "usage": usage_info,
            "method": method,
            "stats": {
                "total_catalog": extracted["total_catalog"],
                "scored_models": len(tagged),
                "excluded_batch": extracted["excluded_batch"],
                "excluded_unscored": extracted["excluded_unscored"],
                "excluded_unpriced": extracted["excluded_unpriced"],
                "with_request_tokens": extracted["with_request_tokens"],
                "with_openrouter_request_cost": extracted["with_openrouter_request_cost"],
            },
            "clusters": clusters,
            "models": tagged,
        }
        db.save_settings({SNAPSHOT_KEY: snapshot})
        _notify_routing_changed()
        return await view(catalog_models=catalog_models, snapshot=snapshot)


async def load_catalog_models() -> list[dict[str, Any]]:
    from . import catalog

    models = catalog.cached_models()
    if models is not None:
        return models
    built = await catalog.build(refresh=False)
    return list(built.get("models") or [])


async def view(
    *,
    catalog_models: list[dict[str, Any]] | None = None,
    snapshot: dict[str, Any] | None = None,
) -> ModelTiersView:
    """Build the API view combining the stored global analysis with live per-provider mappings."""
    snap = snapshot if snapshot is not None else stored_snapshot()
    models = catalog_models if catalog_models is not None else await load_catalog_models()
    if benchmark := benchmark_snapshot():
        fetched = benchmark.get("fetched_at")
        next_refresh = benchmark.get("last_attempt_at", fetched or 0) + REFRESH_INTERVAL_SECONDS
        return {
            "ready": True,
            "stale": bool(benchmark.get("last_error")) or _benchmark_due(benchmark),
            "fetched_at": fetched,
            "fetched_at_iso": datetime.fromtimestamp(fetched, tz=UTC).isoformat() if fetched else None,
            "next_refresh_at": next_refresh,
            "next_refresh_at_iso": datetime.fromtimestamp(next_refresh, tz=UTC).isoformat(),
            "last_error": benchmark.get("last_error"),
            "source_url": tier_benchmarks.SOURCE_URL,
            "usage": None,
            "method": None,
            "stats": None,
            "tiers": list(TIERS),
            "tier_labels": model_levels.names(),
            "levels": model_levels.current(),
            "failover": failover_settings(),
            "clusters": [],
            "models": [],
            "providers": _benchmark_routes(models, benchmark),
            "benchmark": benchmark,
        }
    if snap is None:
        return {
            "ready": False,
            "stale": True,
            "fetched_at": None,
            "fetched_at_iso": None,
            "next_refresh_at": None,
            "next_refresh_at_iso": None,
            "last_error": None,
            "source_url": OPENROUTER_MODELS_URL,
            "usage": usage_weights(),
            "method": None,
            "stats": None,
            "tiers": list(TIERS),
            "tier_labels": model_levels.names(),
            "levels": model_levels.current(),
            "failover": failover_settings(),
            "clusters": [],
            "models": [],
            "providers": {},
        }

    normalized = [{**m, "usd_per_100_requests": effective_cost_per_100_requests(m)} for m in snap["models"]]
    tagged, clusters, method = model_levels.classify(pareto_order(normalized))
    providers = map_providers(models, tagged)
    return {
        "ready": True,
        "stale": snapshot_is_stale(snap),
        "fetched_at": snap.get("fetched_at"),
        "fetched_at_iso": snap.get("fetched_at_iso"),
        "next_refresh_at": snap.get("next_refresh_at"),
        "next_refresh_at_iso": snap.get("next_refresh_at_iso"),
        "last_attempt_at": snap.get("last_attempt_at"),
        "last_error": snap.get("last_error"),
        "source_url": snap.get("source_url", OPENROUTER_MODELS_URL),
        "usage": snap.get("usage"),
        "method": method,
        "stats": snap.get("stats"),
        "tiers": list(TIERS),
        "tier_labels": model_levels.names(),
        "levels": model_levels.current(),
        "failover": failover_settings(),
        "clusters": clusters,
        "models": tagged,
        "providers": providers,
    }


def _automatic_reasoning_effort(candidate: dict[str, Any]) -> ReasoningEffort | None:
    """Use the benchmark setting only if the serving route advertises it."""
    if candidate.get("supports_reasoning") is False:
        return None
    benchmark = candidate.get("benchmark_reasoning_effort")
    advertised = candidate.get("reasoning_efforts") or []
    return next((effort for effort in EFFORTS if effort == benchmark and effort in advertised), None)


_MANUAL_GROUPS = TypeAdapter(dict[str, list[str]])


def manual_groups() -> dict[str, list[str]]:
    return _MANUAL_GROUPS.validate_python(db.get_setting(MANUAL_GROUPS_KEY, {}))


def validate_manual_groups(value: object, models: list[dict[str, Any]]) -> dict[str, list[str]]:
    if not isinstance(value, dict) or len(value) > 100:
        raise HTTPException(422, "Provide up to 100 manual model groups.")
    integrations = {model["id"]: model.get("integration") for model in models}
    result: dict[str, list[str]] = {}
    for selection, ids in value.items():
        parsed = parse_tier_selection(selection)
        if (
            not parsed
            or not isinstance(ids, list)
            or not 1 <= len(ids) <= 10
            or any(not isinstance(item, str) or not item or len(item) > 256 for item in ids)
            or len(set(ids)) != len(ids)
        ):
            raise HTTPException(422, "Each manual group needs one to ten distinct models.")
        if any(integrations.get(item) != parsed[0] for item in ids) and manual_groups().get(selection) != ids:
            raise HTTPException(422, "Select discovered models from the same provider as the group.")
        result[selection] = list(ids)
    return result


def _manual_route(selection: str, models: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    ids = manual_groups().get(selection)
    if ids is None:
        return None
    by_id = {model["id"]: model for model in models}
    return [by_id[item] for item in ids if item in by_id]


async def tier_options(catalog_models: list[dict[str, Any]] | None = None) -> list[TierOption]:
    """Flat list of selectable provider/tier options for pickers and catalog API."""
    models = catalog_models if catalog_models is not None else await load_catalog_models()
    benchmark = benchmark_snapshot()
    snap = stored_snapshot() if benchmark is None else None
    providers = (
        _benchmark_routes(models, benchmark)
        if benchmark
        else map_providers(models, (snap or {}).get("models", []))
    )
    options: list[TierOption] = []
    for integration, provider in providers.items():
        for tier in TIERS:
            entry = provider["tiers"][tier]
            if not entry["available"] or not entry["primary"]:
                continue
            primary = entry["primary"]
            options.append(
                {
                    "id": entry["selection_id"],
                    "integration": integration,
                    "gateway": provider["label"],
                    "tier": tier,
                    "tier_label": entry["label"],
                    "min_score": entry["min_score"],
                    "name": f"{entry['label']} ({provider['label']})",
                    "primary_model": primary["id"],
                    "primary_name": primary["name"],
                    "benchmark_reasoning_effort": primary.get("benchmark_reasoning_effort"),
                    "automatic_reasoning_effort": _automatic_reasoning_effort(primary),
                    "fallback_models": [m["id"] for m in entry["fallbacks"]],
                    "count": entry["count"],
                    "intelligence_index": primary["intelligence_index"],
                    "composite_usd_per_million": primary.get("composite_usd_per_million"),
                    "usd_per_100_requests": None if benchmark else effective_cost_per_100_requests(primary),
                    **({"usd_per_100_tasks": primary["usd_per_100_tasks"]} if benchmark else {}),
                    "supports_images": primary.get("supports_images"),
                    "supports_reasoning": primary.get("supports_reasoning"),
                    "reasoning_efforts": primary.get("reasoning_efforts", []),
                    "reasoning_format": primary.get("reasoning_format", "openai"),
                    "api": primary.get("api"),
                    "context_length": primary.get("context_length"),
                    "max_input_tokens": primary.get("max_input_tokens"),
                    "max_output_tokens": primary.get("max_output_tokens"),
                }
            )
    configured = manual_groups()
    options = [item for item in options if item["id"] not in configured]
    for selection in configured:
        parsed = parse_tier_selection(selection)
        route = _manual_route(selection, models)
        if not parsed or not route:
            continue
        integration, tier = parsed
        primary, *rest = route
        label = instance_label(integration)
        tier_label = model_levels.names()[tier]
        options.append(
            {
                "id": selection,
                "integration": integration,
                "gateway": label,
                "tier": tier,
                "tier_label": tier_label,
                "min_score": 0,
                "name": f"{tier_label} ({label})",
                "primary_model": primary["id"],
                "primary_name": primary.get("name") or primary["id"],
                "fallback_models": [model["id"] for model in rest],
                "count": len(route),
                "benchmark_reasoning_effort": None,
                "automatic_reasoning_effort": None,
                "intelligence_index": None,
                "composite_usd_per_million": None,
                "usd_per_100_requests": None,
                "supports_images": primary.get("supports_images"),
                "supports_reasoning": primary.get("supports_reasoning"),
                "reasoning_efforts": primary.get("reasoning_efforts", []),
                "reasoning_format": primary.get("reasoning_format", "openai"),
                "api": primary.get("api"),
                "context_length": primary.get("context_length"),
                "max_input_tokens": primary.get("max_input_tokens"),
                "max_output_tokens": primary.get("max_output_tokens"),
            }
        )
    return options


async def resolve_selection(
    model_or_tier: str | None,
    *,
    catalog_models: list[dict[str, Any]] | None = None,
) -> ResolvedModelSelection:
    """Resolve a model ID or `tier:<integration>:<tier>` into concrete model + fallback chain.

    Returns:
      {
        "requested": model_or_tier,
        "is_tier": bool,
        "integration": str | None,
        "tier": str | None,
        "primary_model": str,
        "model_info": dict,
        "fallbacks": list[dict],   # each has id + capability metadata for Pi
      }
    """
    if not model_or_tier:
        raise HTTPException(409, "Choose a model or set a default in Settings → Agents & models.")
    parsed = parse_tier_selection(model_or_tier)
    if not parsed:
        from . import catalog

        info = await catalog.model_info(model_or_tier)
        return {
            "requested": model_or_tier,
            "is_tier": False,
            "integration": info.get("integration"),
            "tier": None,
            "primary_model": model_or_tier,
            "model_info": info,
            "fallbacks": [],
        }

    integration, tier = parsed
    models = catalog_models if catalog_models is not None else await load_catalog_models()
    route = _manual_route(model_or_tier, models)
    if route is not None:
        if not route:
            raise HTTPException(
                409, "No models in this manual group are connected. Edit the group in Settings."
            )
        primary, *rest = route
        return {
            "requested": model_or_tier,
            "is_tier": True,
            "integration": integration,
            "tier": tier,
            "integration_label": instance_label(integration),
            "tier_label": model_levels.names()[tier],
            "primary_model": primary["id"],
            "tier_primary_model": primary["id"],
            "model_info": primary,
            "fallbacks": [
                {
                    "id": item["id"],
                    "name": item.get("name") or item["id"],
                    "api": item.get("api") or "openai-completions",
                    "supports_images": item.get("supports_images"),
                    "image_support_reason": item.get("image_support_reason"),
                    "context_length": item.get("context_length"),
                    "max_input_tokens": item.get("max_input_tokens"),
                    "max_output_tokens": item.get("max_output_tokens"),
                    "supports_reasoning": item.get("supports_reasoning"),
                    "reasoning_efforts": item.get("reasoning_efforts", []),
                    "reasoning_format": item.get("reasoning_format", "openai"),
                }
                for item in rest
            ],
        }
    # Read again after discovery, which can yield to an enable/disable request.
    benchmark = benchmark_snapshot()
    if benchmark:
        providers = _benchmark_routes(models, benchmark)
    else:
        snap = stored_snapshot()
        if snap is None:
            raise HTTPException(
                503, "Model tier analysis is not available yet. Open Settings → Model tiers and refresh."
            )
        providers = map_providers(models, snap["models"])
    provider = providers.get(integration)
    if not provider:
        raise HTTPException(
            422,
            f"Provider '{integration}' has no discovered models for level '{model_levels.names()[tier]}'.",
        )
    tier_group = provider["tiers"][tier]
    if not tier_group["available"] or not tier_group["primary"]:
        raise HTTPException(
            422,
            f"No {provider['label']} models reach the {tier_group['label']} minimum.",
        )

    by_id = {m["id"]: m for m in models}
    primary_id = tier_group["primary"]["id"]
    primary_info = by_id.get(primary_id, {})
    fallbacks: list[FallbackModelInfo] = []
    for candidate in tier_group["fallbacks"]:
        info = by_id.get(candidate["id"], {})
        fallbacks.append(
            {
                "id": candidate["id"],
                "name": candidate["name"],
                "api": info.get("api") or candidate.get("api") or "openai-completions",
                "supports_images": info.get("supports_images"),
                "image_support_reason": info.get("image_support_reason"),
                "context_length": info.get("context_length"),
                "max_input_tokens": info.get("max_input_tokens"),
                "max_output_tokens": info.get("max_output_tokens"),
                "supports_reasoning": info.get("supports_reasoning"),
                "reasoning_efforts": info.get("reasoning_efforts", []),
                "reasoning_format": info.get("reasoning_format", "openai"),
                "intelligence_index": candidate["intelligence_index"],
                "pareto_rank": candidate["pareto_rank"],
                **(
                    {"automatic_reasoning_effort": candidate["benchmark_reasoning_effort"]}
                    if benchmark
                    else {
                        "composite_usd_per_million": candidate["composite_usd_per_million"],
                        "usd_per_100_requests": effective_cost_per_100_requests(candidate),
                        "pareto_frontier": candidate["pareto_frontier"],
                    }
                ),
            }
        )
    return {
        "requested": model_or_tier,
        "is_tier": True,
        "integration": integration,
        "integration_label": provider["label"],
        "tier": tier,
        "tier_label": tier_group["label"],
        "primary_model": primary_id,
        "tier_primary_model": primary_id,
        "sticky_failover": False,
        "benchmark_routing": benchmark is not None,
        "automatic_reasoning_effort": _automatic_reasoning_effort(tier_group["primary"]),
        "model_info": primary_info,
        "fallbacks": fallbacks,
    }


type GenerationCandidate = tuple[str, str | None, ReasoningEffort | None]


def generation_candidates(
    resolved: ResolvedModelSelection, *, reasoning_effort: ReasoningEffort | None = None
) -> list[GenerationCandidate]:
    """Use only the effort supported by each route; benchmark routing owns its model/effort pairs."""
    primary = resolved["model_info"]
    fallbacks = resolved["fallbacks"]
    if resolved.get("benchmark_routing"):
        primary_effort = resolved.get("automatic_reasoning_effort")
        fallback_efforts = [fb.get("automatic_reasoning_effort") for fb in fallbacks]
    else:
        primary_effort = (
            reasoning_effort if reasoning_effort in primary.get("reasoning_efforts", []) else None
        )
        fallback_efforts = [
            reasoning_effort if reasoning_effort in fb.get("reasoning_efforts", []) else None
            for fb in fallbacks
        ]
    return [
        (resolved["primary_model"], primary.get("api"), primary_effort),
        *((fb["id"], fb.get("api"), effort) for fb, effort in zip(fallbacks, fallback_efforts, strict=True)),
    ]


def failover_settings() -> FailoverSettings:
    enabled = db.get_setting(STICKY_FAILOVER_ENABLED_KEY, DEFAULT_STICKY_FAILOVER_ENABLED)
    minutes = db.get_setting(STICKY_FAILOVER_MINUTES_KEY, DEFAULT_STICKY_FAILOVER_MINUTES)
    return {
        "sticky_enabled": bool(enabled),
        "sticky_minutes": (
            minutes
            if type(minutes) is int and 1 <= minutes <= MAX_STICKY_FAILOVER_MINUTES
            else DEFAULT_STICKY_FAILOVER_MINUTES
        ),
    }


def validate_failover_settings(value: Any) -> FailoverSettings:
    if not isinstance(value, dict):
        raise HTTPException(422, "Failover settings must be an object")
    unknown = set(value) - {"sticky_enabled", "sticky_minutes"}
    if unknown:
        raise HTTPException(422, f"Unknown failover setting(s): {', '.join(sorted(unknown))}")
    current = failover_settings()
    enabled = value.get("sticky_enabled", current["sticky_enabled"])
    minutes = value.get("sticky_minutes", current["sticky_minutes"])
    if type(enabled) is not bool:
        raise HTTPException(422, "sticky_enabled must be a boolean")
    if type(minutes) is not int or not 1 <= minutes <= MAX_STICKY_FAILOVER_MINUTES:
        raise HTTPException(
            422, f"sticky_minutes must be an integer between 1 and {MAX_STICKY_FAILOVER_MINUTES}"
        )
    return {"sticky_enabled": enabled, "sticky_minutes": minutes}


def sticky_failover_model(
    chat_id: str,
    selection: str,
    *,
    now: float | None = None,
) -> str | None:
    """Return the working failover model from the latest assistant message if still fresh."""
    cfg = failover_settings()
    if not cfg["sticky_enabled"]:
        return None
    row = db.one(
        "SELECT created_at, meta FROM messages WHERE chat_id = ? AND role = 'assistant' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (chat_id,),
    )
    if not row:
        return None
    created_at = row.get("created_at")
    current_time = time.time() if now is None else now
    if created_at is None or current_time - float(created_at) > cfg["sticky_minutes"] * 60:
        return None
    raw_meta = row.get("meta")
    if isinstance(raw_meta, str):
        try:
            meta = json.loads(raw_meta)
        except json.JSONDecodeError:
            return None
    elif isinstance(raw_meta, dict):
        meta = raw_meta
    else:
        return None
    if meta.get("error") or meta.get("interrupted"):
        return None
    tier_state = meta.get("model_tier")
    if not isinstance(tier_state, dict):
        return None
    if tier_state.get("selection") != selection or not tier_state.get("failed_over"):
        return None
    working_model = tier_state.get("model")
    return working_model if isinstance(working_model, str) and working_model else None


def apply_sticky_failover(
    resolved: ResolvedModelSelection,
    sticky_model: str | None,
    *,
    require_images: bool = False,
) -> ResolvedModelSelection:
    """Rotate a resolved tier selection to start from a recently working failover model."""
    if not resolved.get("is_tier") or not sticky_model or sticky_model == resolved.get("primary_model"):
        return resolved
    fallbacks = list(resolved.get("fallbacks") or [])
    idx = next((i for i, fb in enumerate(fallbacks) if fb.get("id") == sticky_model), None)
    if idx is None:
        return resolved
    target = fallbacks[idx]
    if require_images and target.get("supports_images") is False:
        return resolved
    orig_info = resolved.get("model_info") or {}
    orig_primary: FallbackModelInfo = {
        "id": resolved["primary_model"],
        "name": orig_info.get("name") or resolved["primary_model"],
        "api": orig_info.get("api") or "openai-completions",
        "supports_images": orig_info.get("supports_images"),
        "image_support_reason": orig_info.get("image_support_reason"),
        "context_length": orig_info.get("context_length"),
        "max_input_tokens": orig_info.get("max_input_tokens"),
        "max_output_tokens": orig_info.get("max_output_tokens"),
        "supports_reasoning": orig_info.get("supports_reasoning"),
        "reasoning_efforts": orig_info.get("reasoning_efforts", []),
        "reasoning_format": orig_info.get("reasoning_format", "openai"),
    }
    if (
        resolved.get("benchmark_routing")
        and (effort := resolved.get("automatic_reasoning_effort")) is not None
    ):
        orig_primary["automatic_reasoning_effort"] = effort
    rotated_fallbacks: list[FallbackModelInfo] = [*fallbacks[idx + 1 :], orig_primary, *fallbacks[:idx]]
    updated: ResolvedModelSelection = {
        **resolved,
        "primary_model": target["id"],
        "tier_primary_model": resolved.get("tier_primary_model") or resolved["primary_model"],
        "sticky_failover": True,
        "automatic_reasoning_effort": target.get("automatic_reasoning_effort"),
        "model_info": dict(target),
        "fallbacks": rotated_fallbacks,
    }
    return updated


def apply_sticky_failover_to_job(
    chat_id: str,
    job: dict[str, Any],
    *,
    now: float | None = None,
) -> bool:
    """Update a queued tier job in place if a prior turn just failed over to a working model."""
    tier = job.get("model_tier")
    if not isinstance(tier, dict) or not isinstance(tier.get("selection"), str):
        return False
    sticky_model = sticky_failover_model(chat_id, tier["selection"], now=now)
    if not sticky_model or sticky_model == job.get("model"):
        return False
    fallbacks = list(job.get("model_fallbacks") or [])
    idx = next((i for i, fb in enumerate(fallbacks) if fb.get("id") == sticky_model), None)
    if idx is None:
        return False
    target = fallbacks[idx]
    from . import chat_attachments
    from .reasoning import validate_effort

    has_images = any(chat_attachments.is_image(item) for item in (job.get("attachments") or []))
    if has_images and target.get("supports_images") is False:
        return False
    orig_primary = {
        "id": job["model"],
        "name": job["model"],
        "api": job.get("model_api") or "openai-completions",
        "supports_images": job.get("supports_images"),
        "limits": dict(job.get("model_limits") or {}),
        "reasoning": dict(job.get("model_reasoning") or {}),
    }
    job["model"] = target["id"]
    job["model_api"] = target.get("api") or "openai-completions"
    job["supports_images"] = target.get("supports_images")
    job["model_limits"] = dict(target.get("limits") or {})
    target_reasoning = dict(target.get("reasoning") or {})
    job["model_reasoning"] = target_reasoning
    if target.get("reasoning_effort") in EFFORTS:
        orig_primary["reasoning_effort"] = job.get("reasoning_effort")
        job["reasoning_effort"] = target["reasoning_effort"]
    elif orig_primary["reasoning"].pop("tier_auto", None) is True:
        job["reasoning_effort"] = None  # The benchmark effort belongs to the original primary.
    else:
        try:
            job["reasoning_effort"] = validate_effort(
                job.get("reasoning_effort"),
                {
                    "supports_reasoning": target_reasoning.get("supported"),
                    "reasoning_efforts": target_reasoning.get("efforts", []),
                },
            )
        except ValueError:
            job["reasoning_effort"] = None
    job["model_fallbacks"] = [*fallbacks[idx + 1 :], orig_primary, *fallbacks[:idx]]
    job["model_tier"] = {
        **tier,
        "primary_model": target["id"],
        "tier_primary_model": (
            tier.get("tier_primary_model") or tier.get("primary_model") or orig_primary["id"]
        ),
        "sticky_failover": True,
    }
    return True


def _benchmark_due(snapshot: tier_benchmarks.BenchmarkSnapshot) -> bool:
    return time.time() >= snapshot.get("last_attempt_at", 0) + REFRESH_INTERVAL_SECONDS


async def maintenance() -> None:
    """Check both feeds daily; keep the last complete snapshot on failure."""
    # Give integration bootstrap a brief head start on cold boot.
    await asyncio.sleep(10)
    while True:
        try:
            snap = stored_snapshot()
            benchmark = benchmark_snapshot()
            if (snap and snapshot_is_stale(snap)) or (benchmark and _benchmark_due(benchmark)):
                # Recheck under the refresh lock: a concurrent disconnect must
                # not restart networking or recreate a deleted snapshot.
                async with wait_to_write():
                    await refresh(force=False, enabled_only=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("Scheduled model tier refresh failed; will retry later", exc_info=True)
        await asyncio.sleep(3600)
