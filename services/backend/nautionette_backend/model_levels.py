"""Editable intelligence floors. Stable keys preserve existing agent selections."""

import math
from typing import Any, TypedDict

from fastapi import HTTPException

from .db import db

KEYS = ("cheap", "general", "smart", "genius")
SETTING = "model_intelligence_levels_v1"


class IntelligenceLevel(TypedDict):
    key: str
    name: str
    min_score: int | float


class TierLevelSummary(TypedDict):
    tier: str
    label: str
    min_score: int | float
    count: int


class TierMethodology(TypedDict):
    kind: str
    eligibility: str
    order: str
    levels: list[IntelligenceLevel]


DEFAULTS: list[IntelligenceLevel] = [
    {"key": "cheap", "name": "Basic", "min_score": 0},
    {"key": "general", "name": "General", "min_score": 20},
    {"key": "smart", "name": "Smart", "min_score": 40},
    {"key": "genius", "name": "Genius", "min_score": 55},
]


def validate(value: Any) -> list[IntelligenceLevel]:
    if not isinstance(value, list) or len(value) != 4:
        raise HTTPException(422, "Provide exactly four intelligence levels")
    result: list[IntelligenceLevel] = []
    for key, item in zip(KEYS, value, strict=True):
        if not isinstance(item, dict) or set(item) != {"key", "name", "min_score"} or item["key"] != key:
            raise HTTPException(422, "Keep the four stable level keys in order")
        name, score = item["name"], item["min_score"]
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 32:
            raise HTTPException(422, "Level names must contain 1–32 characters")
        if type(score) not in (int, float) or not math.isfinite(score) or not 0 <= score <= 100:
            raise HTTPException(422, "Intelligence minimums must be numbers between 0 and 100")
        result.append({"key": key, "name": name.strip(), "min_score": score})
    if any(a["min_score"] >= b["min_score"] for a, b in zip(result, result[1:], strict=False)):
        raise HTTPException(422, "Intelligence minimums must strictly increase")
    if len({item["name"].casefold() for item in result}) != 4:
        raise HTTPException(422, "Choose distinct level names")
    return result


def current() -> list[IntelligenceLevel]:
    return validate(db.get_setting(SETTING, DEFAULTS))


def names() -> dict[str, str]:
    return {item["key"]: item["name"] for item in current()}


def classify(
    models: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[TierLevelSummary], TierMethodology]:
    """Dot colors show the highest floor met; routing eligibility overlaps."""
    levels = current()
    tagged: list[dict[str, Any]] = []
    for model in models:
        eligible = [level for level in levels if model["intelligence_index"] >= level["min_score"]]
        tagged.append({**model, "tier": eligible[-1]["key"] if eligible else None})
    summaries: list[TierLevelSummary] = []
    for level in levels:
        members = [m for m in models if m["intelligence_index"] >= level["min_score"]]
        summaries.append(
            {
                "tier": level["key"],
                "label": level["name"],
                "min_score": level["min_score"],
                "count": len(members),
            }
        )
    return (
        tagged,
        summaries,
        {
            "kind": "intelligence_breakpoints",
            "eligibility": "score >= minimum",
            "order": "usd_per_100_requests ascending, intelligence descending, stable model ID",
            "levels": levels,
        },
    )
