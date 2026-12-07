"""Per-configuration Intelligence Index data from the official Artificial Analysis API."""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from typing import Any, NotRequired, TypedDict

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from .clients.http import shared
from .reasoning import ReasoningEffort

API_URL = "https://artificialanalysis.ai/api/v2/language/models/free"
SOURCE_URL = "https://artificialanalysis.ai/evaluations/artificial-analysis-intelligence-index"


class _ApiModel(BaseModel):
    model_config = ConfigDict(strict=True, allow_inf_nan=False)


class _Creator(_ApiModel):
    name: str


class _Evaluations(_ApiModel):
    artificial_analysis_intelligence_index: float | None = Field(ge=0, le=100)


class _PerTask(_ApiModel):
    total_cost: float | None = Field(ge=0, le=1_000_000)


class _Cost(_ApiModel):
    cost_per_task: _PerTask | None


class _Model(_ApiModel):
    slug: str
    name: str
    release_date: str | None
    model_creator: _Creator | None
    evaluations: _Evaluations
    artificial_analysis_intelligence_index_cost: _Cost | None


class _Pagination(_ApiModel):
    page: int
    total_pages: int = Field(ge=1, le=20)
    has_more: bool


class _Page(_ApiModel):
    intelligence_index_version: float = Field(gt=0)
    pagination: _Pagination
    data: list[dict[str, Any]] = Field(max_length=250)


class BenchmarkPoint(TypedDict):
    pair_id: str
    model_key: str
    name: str
    provider: str
    intelligence_index: float
    usd_per_100_tasks: float
    benchmark_reasoning_effort: ReasoningEffort | None
    reference_id: str | None
    canonical_id: str | None


class BenchmarkSnapshot(TypedDict):
    version: float
    points: list[BenchmarkPoint]
    fetched_at: NotRequired[float]
    last_attempt_at: NotRequired[float]
    last_error: NotRequired[str | None]


snapshot_adapter = TypeAdapter(BenchmarkSnapshot)


_EFFORT_LABELS: dict[str, ReasoningEffort | None] = {
    "non-reasoning": "none",
    "off": "none",
    "none": "none",
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "extra high": "xhigh",
    "max": "max",
    "reasoning": None,
}
_SUFFIX = re.compile(r"\s*\(([^(),]+)(?:, Default Fallback)?\)\s*$", re.IGNORECASE)
_VENDOR_ALIASES = {
    "zai": "z-ai",
    "xai": "x-ai",
    "mistralai": "mistralai",
    "mistral": "mistralai",
    "alibaba": "qwen",
    "meta": "meta-llama",
    "moonshot": "moonshotai",
    "thinkingmachineslab": "thinkingmachines",
    "nvidia": "nvidia",
    "thinkingmachines": "thinkingmachines",
    "moonshotai": "moonshotai",
    "baidu": "baidu",
    "stepfun": "stepfun",
}


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def vendor_id(name: str) -> str:
    return _VENDOR_ALIASES.get(_key(name), name.strip().casefold())


def _identity(name: str) -> tuple[str, ReasoningEffort | None]:
    match = _SUFFIX.search(name)
    if match and (label := match[1].casefold()) in _EFFORT_LABELS:
        return name[: match.start()].strip(), _EFFORT_LABELS[label]
    return name.strip(), None


def _ranking_label(name: str) -> str:
    return re.sub(r", default fallback\)$", ")", name.strip().casefold())


def build_snapshot(
    raw_rows: list[dict[str, Any]], version: float, references: list[dict[str, Any]], rankings: object
) -> BenchmarkSnapshot:
    """Join only unambiguous benchmark releases to a versioned OpenRouter reference.

    The API doesn't currently expose release IDs for this endpoint. Group by
    creator, effort-stripped label and release date. An exact ranking label
    must link the group to the same OpenRouter canonical slug; never use the
    rankings' heuristic slug. Distinct dates with the same label are ambiguous.
    """
    groups: dict[tuple[str, str, str | None], list[_Model]] = defaultdict(list)
    seen: set[str] = set()
    for raw in raw_rows:
        try:
            row = _Model.model_validate(raw)
        except ValidationError:
            continue
        if not row.slug or not row.name or row.slug in seen:
            continue
        seen.add(row.slug)
        vendor = vendor_id(row.model_creator.name) if row.model_creator else ""
        groups[vendor, _identity(row.name)[0].casefold(), row.release_date].append(row)

    by_id = {
        m["id"]: m
        for m in references
        if isinstance(m, dict) and isinstance(m.get("id"), str) and ":" not in m["id"]
    }
    data = rankings.get("data") if isinstance(rankings, dict) else None
    aa = data.get("aaData") if isinstance(data, dict) else None
    indexes = aa.get("indexes") if isinstance(aa, dict) else None
    rows = indexes.get("intelligence_index") if isinstance(indexes, dict) else None
    by_name: dict[str, list[str]] = defaultdict(list)
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("aa_name"), str):
            continue
        identifier = row.get("openrouter_slug")
        ref = by_id.get(identifier) if isinstance(identifier, str) else None
        canonical = ref.get("canonical_slug") if ref else None
        if ref and isinstance(canonical, str) and canonical and canonical == row.get("permaslug"):
            # OpenRouter strips the benchmark's Default Fallback qualifier.
            by_name[_ranking_label(row["aa_name"])].append(ref["id"])

    offers: dict[tuple[str, str, str | None], set[str]] = {}
    for group, models in groups.items():
        vendor = group[0]
        offers[group] = {
            ref_id
            for row in models
            for ref_id in by_name[_ranking_label(row.name)]
            if vendor and ref_id.partition("/")[0] == vendor
        }
    ref_counts: dict[str, int] = defaultdict(int)
    for candidates in offers.values():
        for ref_id in candidates:
            ref_counts[ref_id] += 1

    points: list[BenchmarkPoint] = []
    for group, models in groups.items():
        vendor, label, date = group
        ref_ids = offers[group]
        ref_id = next(iter(ref_ids)) if len(ref_ids) == 1 else None
        if ref_id and ref_counts[ref_id] != 1:
            ref_id = None
        # Multiple rows labelled with the same effort might be distinct
        # configurations. Keep visible, but do not assume interchangeability.
        effort_counts: dict[ReasoningEffort | None, int] = defaultdict(int)
        for row in models:
            effort_counts[_identity(row.name)[1]] += 1
        for row in models:
            score = row.evaluations.artificial_analysis_intelligence_index
            api_cost = row.artificial_analysis_intelligence_index_cost
            cost = api_cost.cost_per_task.total_cost if api_cost and api_cost.cost_per_task else None
            if score is None or cost is None:
                continue
            name, effort = _identity(row.name)
            points.append(
                {
                    "pair_id": f"aa:{row.slug}",
                    "model_key": f"{vendor}/{label}/{date or ''}",
                    "name": name,
                    "provider": vendor,
                    "intelligence_index": score,
                    "usd_per_100_tasks": cost * 100,
                    "benchmark_reasoning_effort": effort,
                    "reference_id": ref_id if effort_counts[effort] == 1 else None,
                    "canonical_id": by_id[ref_id].get("canonical_slug") if ref_id else None,
                }
            )
    return {"version": version, "points": points}


async def fetch(api_key: str) -> tuple[float, list[dict[str, Any]]]:
    """Read an entire, single-version snapshot; never publish partial pages."""
    try:
        async with asyncio.timeout(35):
            return await _fetch_pages(api_key)
    except TimeoutError:
        raise ValueError("Artificial Analysis took too long to respond. Try again.") from None


async def _fetch_pages(api_key: str) -> tuple[float, list[dict[str, Any]]]:
    models: list[dict[str, Any]] = []
    version: float | None = None
    page_count: int | None = None
    for number in range(1, 21):
        try:
            response = await shared().get(
                API_URL,
                params={"page": number},
                headers={"x-api-key": api_key},
                timeout=12,
                follow_redirects=False,
            )
            response.raise_for_status()
            page = _Page.model_validate(response.json())
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in {401, 403}:
                raise ValueError("Artificial Analysis rejected the key. Check that it’s active.") from None
            if status == 429:
                raise ValueError("Artificial Analysis rate limit reached. Try again later.") from None
            raise ValueError(f"Artificial Analysis returned HTTP {status}.") from None
        except (httpx.RequestError, ValueError):
            raise ValueError("Artificial Analysis could not be reached or returned invalid data.") from None
        meta = page.pagination
        if (
            meta.page != number
            or (page_count is not None and meta.total_pages != page_count)
            or (version is not None and page.intelligence_index_version != version)
            or meta.has_more != (number < meta.total_pages)
        ):
            raise ValueError("Artificial Analysis changed during pagination; try refreshing again.")
        version = page.intelligence_index_version
        page_count = meta.total_pages
        models.extend(page.data)
        if not meta.has_more:
            return version, models
    raise ValueError("Artificial Analysis returned too many pages.")
