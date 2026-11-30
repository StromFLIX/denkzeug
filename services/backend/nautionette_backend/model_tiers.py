"""Daily OpenRouter benchmark analysis, usage-weighted pricing, k-means tiers & Pareto routing.

The global k-means (k=4: cheap, general, smart, genius) is computed once from the
non-batch scored OpenRouter catalog using the instance's actual reported token
mix (input, output, cache read, cache write). Individual provider integrations
are then mapped onto that global clustering without re-clustering per provider,
so a provider with only cheap models never invents a "genius" tier.

Within each (integration, tier) group, models are ordered by Pareto efficiency
(non-dominated frontier first, ordered by intelligence descending then composite
price ascending, followed by subsequent Pareto layers). Selecting a tier token
such as `tier:<integration>:<tier>` resolves to the primary model plus its
ordered same-provider fallback chain for automatic in-session recovery.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import re
import statistics
import time
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import HTTPException

from .clients import model_catalog
from .db import db
from .events import bus
from .integrations.registry import instance_label, integration_type
from .usage import _facts, _metrics

log = logging.getLogger("nautionette.model_tiers")

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
TIERS = ("cheap", "general", "smart", "genius")
TIER_LABELS = {
    "cheap": "Cheap",
    "general": "General",
    "smart": "Smart",
    "genius": "Genius",
}
TIER_PREFIX = "tier:"
TIER_PATTERN = re.compile(r"^tier:([a-z0-9][a-z0-9-]{0,39}):(cheap|general|smart|genius)$")

SNAPSHOT_KEY = "model_tiers_snapshot_v1"
REFRESH_INTERVAL_SECONDS = 86_400.0  # 24 hours
USAGE_LOOKBACK_DAYS = 30
# Fallback token mix when the instance has no reported usage yet (90% input, 10% output).
DEFAULT_WEIGHTS = {
    "input": 0.90,
    "output": 0.10,
    "cache_read": 0.0,
    "cache_write": 0.0,
}

_refresh_lock = asyncio.Lock()


def parse_tier_selection(value: str | None) -> tuple[str, str] | None:
    """Parse `tier:<integration>:<tier>` -> (integration, tier), or None."""
    if not isinstance(value, str) or not value.startswith(TIER_PREFIX):
        return None
    match = TIER_PATTERN.fullmatch(value.strip())
    if not match:
        return None
    return match.group(1), match.group(2)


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


def usage_weights(*, days: int = USAGE_LOOKBACK_DAYS, now: float | None = None) -> dict[str, Any]:
    """Compute token mix weights from saved usage observations over the last N days."""
    end_ts = time.time() if now is None else float(now)
    start_ts = end_ts - days * 86_400.0
    try:
        facts = _facts(start_ts, end_ts, None, db.query)
        metrics = _metrics(facts)
    except Exception:
        log.warning("Could not read usage observations for tier pricing; using defaults", exc_info=True)
        metrics = {"tokens": None, "executions": 0, "responses": 0, "reports": 0}

    tokens = metrics.get("tokens") or {}
    total = int(tokens.get("total") or 0)
    if total <= 0:
        return {
            "source": "default",
            "days": days,
            "window_start": datetime.fromtimestamp(start_ts, tz=UTC).isoformat(),
            "window_end": datetime.fromtimestamp(end_ts, tz=UTC).isoformat(),
            "executions": int(metrics.get("executions") or 0),
            "responses": int(metrics.get("responses") or 0),
            "tokens": {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "total": 0},
            "weights": dict(DEFAULT_WEIGHTS),
            "uses_cache_pricing": False,
        }

    input_t = int(tokens.get("input") or 0)
    output_t = int(tokens.get("output") or 0)
    cache_read_t = int(tokens.get("cacheRead") or 0)
    cache_write_t = int(tokens.get("cacheWrite") or 0)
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
        "tokens": {
            "input": input_t,
            "output": output_t,
            "cache_read": cache_read_t,
            "cache_write": cache_write_t,
            "total": total,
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


def extract_openrouter_models(payload: dict[str, Any], weights: dict[str, float]) -> dict[str, Any]:
    """Filter OpenRouter models to scored, non-batch entries with valid pricing."""
    items = payload.get("data") if isinstance(payload, dict) else []
    if not isinstance(items, list):
        items = []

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
        cache_read_p = _decimal_per_million(pricing.get("input_cache_read"))
        cache_write_p = _decimal_per_million(pricing.get("input_cache_write"))
        comp = composite_price(
            input_price=input_p,
            output_price=output_p,
            cache_read_price=cache_read_p,
            cache_write_price=cache_write_p,
            weights=weights,
        )
        vendor, _, slug = model_id.partition("/")
        scored.append(
            {
                "id": model_id,
                "canonical_slug": item.get("canonical_slug") or model_id,
                "name": str(item.get("name") or model_id),
                "provider": vendor if slug else "other",
                "intelligence_index": round(score, 4),
                "input_usd_per_million": round(input_p, 6),
                "output_usd_per_million": round(output_p, 6),
                "cache_read_usd_per_million": round(cache_read_p, 6) if cache_read_p is not None else None,
                "cache_write_usd_per_million": round(cache_write_p, 6) if cache_write_p is not None else None,
                "composite_usd_per_million": round(comp, 6),
                "is_free": input_p == 0.0 and output_p == 0.0,
            }
        )

    return {
        "models": scored,
        "total_catalog": len(items),
        "excluded_batch": excluded_batch,
        "excluded_unscored": excluded_unscored,
        "excluded_unpriced": excluded_unpriced,
    }


def _sq_dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2


def cluster_models(
    models: list[dict[str, Any]],
    *,
    k: int = 4,
    restarts: int = 120,
    max_iterations: int = 200,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Deterministic k-means++ on standardized (ln(1 + composite_price), intelligence_index)."""
    if len(models) < k:
        raise ValueError(f"Need at least {k} scored models to build {k} tiers; got {len(models)}")

    raw_features = [(math.log1p(m["composite_usd_per_million"]), m["intelligence_index"]) for m in models]
    means = [statistics.mean(f[j] for f in raw_features) for j in range(2)]
    stds = [statistics.pstdev(f[j] for f in raw_features) or 1.0 for j in range(2)]
    scaled = [((f[0] - means[0]) / stds[0], (f[1] - means[1]) / stds[1]) for f in raw_features]

    best: tuple[float, list[tuple[float, float]], list[int]] | None = None
    for run in range(restarts):
        rng = random.Random(42 + run)  # noqa: S311 - deterministic clustering seed
        centers = [scaled[rng.randrange(len(scaled))]]
        while len(centers) < k:
            distances = [min(_sq_dist(pt, c) for c in centers) for pt in scaled]
            total_d = sum(distances)
            if total_d <= 0:
                centers.append(scaled[rng.randrange(len(scaled))])
            else:
                centers.append(rng.choices(scaled, weights=distances, k=1)[0])

        labels = [0] * len(scaled)
        for _ in range(max_iterations):
            labels = [min(range(k), key=lambda idx: _sq_dist(pt, centers[idx])) for pt in scaled]
            next_centers: list[tuple[float, float]] = []
            for idx in range(k):
                members = [pt for pt, lbl in zip(scaled, labels, strict=True) if lbl == idx]
                if members:
                    next_centers.append(
                        (
                            statistics.mean(pt[0] for pt in members),
                            statistics.mean(pt[1] for pt in members),
                        )
                    )
                else:
                    farthest = max(scaled, key=lambda pt: min(_sq_dist(pt, c) for c in centers))
                    next_centers.append(farthest)
            shift = sum(_sq_dist(a, b) for a, b in zip(centers, next_centers, strict=True))
            centers = next_centers
            if shift < 1e-12:
                break

        labels = [min(range(k), key=lambda idx: _sq_dist(pt, centers[idx])) for pt in scaled]
        inertia = sum(_sq_dist(pt, centers[lbl]) for pt, lbl in zip(scaled, labels, strict=True))
        if best is None or inertia < best[0]:
            best = (inertia, centers, labels)

    assert best is not None
    inertia, centers, labels = best
    # Order clusters by ascending centroid intelligence (tie-break by price ascending).
    order = sorted(range(k), key=lambda idx: (centers[idx][1], centers[idx][0]))
    tier_by_cluster = {cluster_idx: TIERS[pos] for pos, cluster_idx in enumerate(order)}

    tagged: list[dict[str, Any]] = []
    for model, lbl in zip(models, labels, strict=True):
        tagged.append({**model, "tier": tier_by_cluster[lbl]})

    # Compute Pareto rank globally within each tier so the scatter plot can highlight them too.
    by_tier: dict[str, list[dict[str, Any]]] = {tier: [] for tier in TIERS}
    for model in tagged:
        by_tier[model["tier"]].append(model)
    for _tier, group in by_tier.items():
        ranked = pareto_order(group)
        rank_map = {item["id"]: (item["pareto_rank"], item["pareto_frontier"]) for item in ranked}
        for model in group:
            p_rank, p_front = rank_map[model["id"]]
            model["pareto_rank"] = p_rank
            model["pareto_frontier"] = p_front

    clusters: list[dict[str, Any]] = []
    for pos, cluster_idx in enumerate(order):
        tier = TIERS[pos]
        members = by_tier[tier]
        scores = [m["intelligence_index"] for m in members]
        prices = [m["composite_usd_per_million"] for m in members]
        clusters.append(
            {
                "tier": tier,
                "label": TIER_LABELS[tier],
                "count": len(members),
                "centroid_intelligence": round(centers[cluster_idx][1] * stds[1] + means[1], 2),
                "centroid_composite_usd_per_million": round(
                    max(0.0, math.expm1(centers[cluster_idx][0] * stds[0] + means[0])), 4
                ),
                "mean_composite_usd_per_million": round(statistics.mean(prices), 4) if prices else 0.0,
                "score_range": [min(scores), max(scores)] if scores else [0.0, 0.0],
                "price_range": [min(prices), max(prices)] if prices else [0.0, 0.0],
                "frontier_count": sum(1 for m in members if m.get("pareto_frontier")),
            }
        )

    method = {
        "k": k,
        "initialization": "k-means++",
        "restarts": restarts,
        "max_iterations": max_iterations,
        "features": ["ln(1 + composite_usd_per_million)", "intelligence_index"],
        "scaling": "z-score (population std, equal weights)",
        "inertia": round(inertia, 4),
    }
    return tagged, clusters, method


def _dominates(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """True when model `a` is strictly Pareto-better than `b` (higher intelligence, lower/equal price)."""
    a_score, b_score = a["intelligence_index"], b["intelligence_index"]
    a_price, b_price = a["composite_usd_per_million"], b["composite_usd_per_million"]
    return (a_score >= b_score and a_price <= b_price) and (a_score > b_score or a_price < b_price)


def pareto_order(models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Peel Pareto frontiers layer by layer.

    Layer 1 is the non-dominated Pareto frontier; Layer 2 is the frontier after
    removing Layer 1, and so on. Within each layer, models are ordered by highest
    intelligence first, then lowest composite price, then stable ID.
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
                m["composite_usd_per_million"],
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
    return ordered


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


def _build_openrouter_index(or_models: list[dict[str, Any]]) -> dict[str, Any]:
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
    index: dict[str, Any],
) -> tuple[dict[str, Any] | None, str | None]:
    """Reliably map a Denkzeug catalog model onto an OpenRouter analyzed entry.

    Returns (openrouter_entry, match_reason) or (None, None) when no reliable match exists.
    Never guesses ambiguously across vendors or unrelated model families.
    """
    model_id = str(catalog_model.get("id") or "")
    if not model_id or model_id.startswith("~") or ":batch" in model_id:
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
        unmatched: list[dict[str, Any]] = []
        matched_count = 0

        for model in models:
            or_entry, reason = match_catalog_model(model, index)
            if or_entry is None:
                unmatched.append({"id": model["id"], "name": model.get("name") or model["id"]})
                continue
            matched_count += 1
            by_tier[or_entry["tier"]].append(
                {
                    "id": model["id"],
                    "name": model.get("name") or model["id"],
                    "provider": model.get("provider") or or_entry["provider"],
                    "integration": integration,
                    "openrouter_id": or_entry["id"],
                    "match_reason": reason,
                    "tier": or_entry["tier"],
                    "intelligence_index": or_entry["intelligence_index"],
                    "input_usd_per_million": or_entry["input_usd_per_million"],
                    "output_usd_per_million": or_entry["output_usd_per_million"],
                    "cache_read_usd_per_million": or_entry["cache_read_usd_per_million"],
                    "cache_write_usd_per_million": or_entry["cache_write_usd_per_million"],
                    "composite_usd_per_million": or_entry["composite_usd_per_million"],
                    "is_free": or_entry["is_free"],
                    "api": model.get("api"),
                    "supports_images": model.get("supports_images"),
                    "context_length": model.get("context_length"),
                    "max_input_tokens": model.get("max_input_tokens"),
                    "max_output_tokens": model.get("max_output_tokens"),
                    "supports_reasoning": model.get("supports_reasoning"),
                    "reasoning_efforts": model.get("reasoning_efforts", []),
                    "reasoning_format": model.get("reasoning_format", "openai"),
                }
            )

        tiers_summary: dict[str, dict[str, Any]] = {}
        for tier in TIERS:
            ordered = pareto_order(by_tier[tier])
            tiers_summary[tier] = {
                "tier": tier,
                "label": TIER_LABELS[tier],
                "selection_id": tier_selection_id(integration, tier),
                "available": bool(ordered),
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


def stored_snapshot() -> dict[str, Any] | None:
    raw = db.get_setting(SNAPSHOT_KEY, None)
    return raw if isinstance(raw, dict) and isinstance(raw.get("models"), list) else None


def snapshot_is_stale(snapshot: dict[str, Any] | None, *, now: float | None = None) -> bool:
    if not snapshot:
        return True
    fetched_at = snapshot.get("fetched_at")
    if not isinstance(fetched_at, (int, float)):
        return True
    current = time.time() if now is None else float(now)
    return (current - float(fetched_at)) >= REFRESH_INTERVAL_SECONDS


async def refresh(
    *,
    catalog_models: list[dict[str, Any]] | None = None,
    openrouter_payload: dict[str, Any] | None = None,
    force: bool = True,
) -> dict[str, Any]:
    """Fetch OpenRouter models, compute usage-weighted k-means tiers, and persist."""
    async with _refresh_lock:
        existing = stored_snapshot()
        if not force and not snapshot_is_stale(existing):
            assert existing is not None
            return await view(catalog_models=catalog_models, snapshot=existing)

        now = time.time()
        usage_info = usage_weights(now=now)
        try:
            payload = (
                openrouter_payload
                if openrouter_payload is not None
                else await model_catalog.payload(OPENROUTER_MODELS_URL)
            )
            extracted = extract_openrouter_models(payload, usage_info["weights"])
            tagged, clusters, method = cluster_models(extracted["models"])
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
            raise HTTPException(503, f"Could not fetch OpenRouter benchmark catalog: {exc}") from exc

        snapshot = {
            "version": 1,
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
            },
            "clusters": clusters,
            "models": tagged,
        }
        db.save_settings({SNAPSHOT_KEY: snapshot})
        bus.publish("model_tiers.changed", {"fetched_at": now, "scored_models": len(tagged)})
        return await view(catalog_models=catalog_models, snapshot=snapshot)


async def _load_catalog_models() -> list[dict[str, Any]]:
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
) -> dict[str, Any]:
    """Build the API view combining the stored global analysis with live per-provider mappings."""
    snap = snapshot if snapshot is not None else stored_snapshot()
    models = catalog_models if catalog_models is not None else await _load_catalog_models()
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
            "tier_labels": dict(TIER_LABELS),
            "clusters": [],
            "models": [],
            "providers": {},
        }

    providers = map_providers(models, snap["models"])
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
        "method": snap.get("method"),
        "stats": snap.get("stats"),
        "tiers": list(TIERS),
        "tier_labels": dict(TIER_LABELS),
        "clusters": snap.get("clusters", []),
        "models": snap.get("models", []),
        "providers": providers,
    }


async def tier_options(catalog_models: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Flat list of selectable provider/tier options for pickers and catalog API."""
    snap = stored_snapshot()
    if not snap:
        return []
    models = catalog_models if catalog_models is not None else await _load_catalog_models()
    providers = map_providers(models, snap["models"])
    options: list[dict[str, Any]] = []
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
                    "tier_label": TIER_LABELS[tier],
                    "name": f"{TIER_LABELS[tier]} ({provider['label']})",
                    "primary_model": primary["id"],
                    "primary_name": primary["name"],
                    "fallback_models": [m["id"] for m in entry["fallbacks"]],
                    "count": entry["count"],
                    "intelligence_index": primary["intelligence_index"],
                    "composite_usd_per_million": primary["composite_usd_per_million"],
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
    model_or_tier: str,
    *,
    catalog_models: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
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
    snap = stored_snapshot()
    if snap is None:
        try:
            await refresh(catalog_models=catalog_models, force=True)
            snap = stored_snapshot()
        except HTTPException:
            snap = None
    if snap is None:
        raise HTTPException(
            503,
            "Model tier analysis is not available yet. Open Settings → Model tiers and refresh.",
        )

    models = catalog_models if catalog_models is not None else await _load_catalog_models()
    providers = map_providers(models, snap["models"])
    provider = providers.get(integration)
    if not provider:
        raise HTTPException(
            422,
            f"Provider '{integration}' has no discovered models for tier '{TIER_LABELS[tier]}'.",
        )
    tier_group = provider["tiers"][tier]
    if not tier_group["available"] or not tier_group["primary"]:
        raise HTTPException(
            422,
            f"Provider '{provider['label']}' has no models in the {TIER_LABELS[tier]} tier.",
        )

    by_id = {m["id"]: m for m in models}
    primary_id = tier_group["primary"]["id"]
    primary_info = by_id.get(primary_id, {})
    fallbacks = []
    for candidate in tier_group["fallbacks"]:
        info = by_id.get(candidate["id"], {})
        fallbacks.append(
            {
                "id": candidate["id"],
                "name": candidate["name"],
                "api": info.get("api") or candidate.get("api") or "openai-completions",
                "supports_images": info.get("supports_images"),
                "context_length": info.get("context_length"),
                "max_input_tokens": info.get("max_input_tokens"),
                "max_output_tokens": info.get("max_output_tokens"),
                "supports_reasoning": info.get("supports_reasoning"),
                "reasoning_efforts": info.get("reasoning_efforts", []),
                "reasoning_format": info.get("reasoning_format", "openai"),
                "intelligence_index": candidate["intelligence_index"],
                "composite_usd_per_million": candidate["composite_usd_per_million"],
                "pareto_rank": candidate["pareto_rank"],
                "pareto_frontier": candidate["pareto_frontier"],
            }
        )
    return {
        "requested": model_or_tier,
        "is_tier": True,
        "integration": integration,
        "integration_label": provider["label"],
        "tier": tier,
        "tier_label": TIER_LABELS[tier],
        "primary_model": primary_id,
        "model_info": primary_info,
        "fallbacks": fallbacks,
    }


async def maintenance() -> None:
    """Background loop that refreshes OpenRouter benchmarks once every 24 hours."""
    # Give integration bootstrap a brief head start on cold boot.
    await asyncio.sleep(10)
    while True:
        try:
            snap = stored_snapshot()
            if snapshot_is_stale(snap):
                await refresh(force=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("Scheduled model tier refresh failed; will retry later", exc_info=True)
        await asyncio.sleep(3600)
