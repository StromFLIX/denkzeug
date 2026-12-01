"""Read-only token analytics from saved SQL observations, never model requests.

One chat execution or legacy workflow agent attempt contributes once. Response
usage wins over repeated final-result usage. Only metric metadata is projected;
no job, transcript, tool payload or native session leaves this module.
"""

from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException

from .db import db

if TYPE_CHECKING:
    from .security import Principal
from .run_statistics import TOKEN_FIELDS, token_counts

GROUPS = {"models", "agents", "workflows", "users", "executions", "runs"}
CHART_METRICS = {"tokens", "cost"}
CHART_KEYS = {
    "models": "model",
    "agents": "agent",
    "workflows": "workflow",
    "users": "user",
    "workload": "workload",
}
CHART_MISSING = {
    "models": ("__unknown__", "Unknown model"),
    "agents": ("__none__", "No saved profile"),
    "workflows": ("", "No workflow"),
    "users": ("__unknown__", "Unknown account"),
}
CHART_NAMED_SERIES = 4


def window(start: str, end: str, timezone: str) -> tuple[date, date, ZoneInfo, float, float]:
    try:
        first, last, zone = date.fromisoformat(start), date.fromisoformat(end), ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(422, "Choose valid dates and a supported timezone") from exc
    if not 0 <= (last - first).days < 366:
        raise HTTPException(422, "Choose a date range of at most 366 days")
    lower = datetime.combine(first, time.min, zone).timestamp()
    upper = datetime.combine(last + timedelta(days=1), time.min, zone).timestamp()
    return first, last, zone, lower, upper


def _json(value: Any) -> dict[str, Any]:
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def _integer(value: Any) -> int:
    return value if type(value) is int and value >= 0 else 0


def _counts(usage: Any, context: Any = None) -> dict[str, Any] | None:
    counts = token_counts(_json(usage))
    if counts is not None:
        return counts
    context = _json(context)
    keys = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    if context.get("source") == "provider" and all(type(context.get(k)) is int for k in keys):
        return token_counts(
            {
                "input": context["input_tokens"]
                - context["cache_read_tokens"]
                - context["cache_write_tokens"],
                "output": context["output_tokens"],
                "cacheRead": context["cache_read_tokens"],
                "cacheWrite": context["cache_write_tokens"],
            }
        )
    return None


def _workflow(origin: dict[str, Any]) -> dict[str, Any]:
    if origin.get("kind") == "workflow":
        return origin
    root = origin.get("root")
    return root if isinstance(root, dict) and root.get("kind") == "workflow" else {}


def _facts(
    lower: float, upper: float, owner: str | None, query: Callable[..., list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    owner_sql = " AND c.owner_user_id = ?" if owner is not None else ""
    params = (lower, upper, owner) if owner is not None else (lower, upper)
    # Limit the expensive JSON event reads to executions in the selected window.
    # The projection deliberately omits chat titles and full job JSON.
    turns = query(
        "SELECT t.id, t.chat_id, t.state, m.created_at, c.owner_user_id AS user, "
        "COALESCE(u.display_name, u.username, 'Unknown account') AS user_name, "
        "json_extract(t.job, '$.model') AS model, "
        "json_extract(t.job, '$.agent_id') AS agent, "
        "json_extract(t.job, '$.agent_name') AS agent_name, "
        "json_extract(t.job, '$.agent_set') AS agent_set, "
        "COALESCE(json_extract(t.job, '$.origin'), json_extract(m.meta, '$.origin')) AS origin, "
        "json_extract(root.job, '$.origin') AS root_origin "
        "FROM messages m JOIN chat_turns t ON t.user_id = m.id "
        "JOIN chats c ON c.id = t.chat_id LEFT JOIN auth_users u ON u.id = c.owner_user_id "
        "LEFT JOIN agent_calls ac ON ac.child_turn_id = t.id "
        "LEFT JOIN chat_turns root ON root.id = ac.root_turn_id "
        "WHERE m.created_at >= ? AND m.created_at < ? AND t.state NOT IN ('queued','steered')" + owner_sql,
        params,
    )
    facts: dict[str, dict[str, Any]] = {}
    for turn in turns:
        origin = _workflow(_json(turn.pop("origin"))) or _workflow(_json(turn.pop("root_origin")))
        turn.pop("root_origin", None)
        facts[turn["id"]] = {
            **turn,
            "id": f"chat:{turn['id']}",
            "source": "chat",
            "workflow": origin.get("workflow") or "",
            "workflow_id": origin.get("workflow_id") or "",
            "trigger": origin.get("trigger") or "",
            "tokens": None,
            "responses": 0,
            "reports": 0,
            "fallback": None,
            "parts": {},
            "fallback_model": None,
        }
    observations = query(
        "SELECT e.turn_id, json_extract(e.payload, '$.type') AS type, "
        "json_extract(e.payload, '$.usage') AS usage, "
        "json_extract(e.payload, '$.context') AS context "
        "FROM messages m JOIN chat_turns t ON t.user_id = m.id "
        "JOIN chats c ON c.id = t.chat_id JOIN chat_turn_events e ON e.turn_id = t.id "
        "WHERE m.created_at >= ? AND m.created_at < ? AND t.state NOT IN ('queued','steered') "
        "AND json_extract(e.payload, '$.type') IN ('usage','result')" + owner_sql + " ORDER BY e.seq",
        params,
    )
    for event in observations:
        fact = facts.get(event["turn_id"])
        if fact is None:
            continue  # A chat may have been deleted between the bounded reads.
        counts = _counts(event["usage"], event["context"])
        model = _json(event["context"]).get("model") or fact["model"] or ""
        if event["type"] == "usage":
            part = fact["parts"].setdefault(
                model, {"model": model, "tokens": None, "responses": 0, "reports": 0}
            )
            part["responses"] += 1
            if counts is not None:
                part["reports"] += 1
                part["tokens"] = _sum(part["tokens"], counts)
                fact["reports"] += 1
        else:
            # Last terminal result only; a result repeats the last response.
            fact["fallback"] = counts
            fact["fallback_model"] = model
    chat_facts = []
    for fact in facts.values():
        if fact["reports"] == 0 and fact["fallback"]:
            model = fact["fallback_model"]
            part = fact["parts"].setdefault(
                model, {"model": model, "tokens": None, "responses": 0, "reports": 0}
            )
            part["tokens"] = fact["fallback"]
        if not fact["parts"]:
            fact["parts"][fact["model"] or ""] = {
                "model": fact["model"] or "",
                "tokens": None,
                "responses": 0,
                "reports": 0,
            }
        parts = fact.pop("parts")
        fact.pop("fallback")
        fact.pop("fallback_model")
        chat_facts.extend({**fact, **part} for part in parts.values())
    calls = query(
        "SELECT w.call_id, w.workflow_id, w.name AS agent_set, w.model, "
        "CASE WHEN w.status = 'running' AND r.status NOT IN ('running','started') "
        "THEN 'interrupted' ELSE w.status END AS state, "
        "r.created_at, r.workflow, r.trigger, r.owner_user_id AS user, "
        "COALESCE(u.display_name, u.username, 'Unknown account') AS user_name, "
        "json_extract(w.statistics, '$.tokens') AS tokens, "
        "json_extract(w.statistics, '$.model_requests') AS responses, "
        "json_extract(w.statistics, '$.usage_reports') AS reports "
        "FROM runs r JOIN workflow_calls w ON w.workflow_id = r.workflow_id "
        "LEFT JOIN auth_users u ON u.id = r.owner_user_id "
        "WHERE r.created_at >= ? AND r.created_at < ? AND w.kind = 'agent' "
        "AND r.rowid = (SELECT MIN(r2.rowid) FROM runs r2 WHERE r2.workflow_id = r.workflow_id) "
        "AND (? IS NULL OR r.owner_user_id = ?)",
        (lower, upper, owner, owner),
    )
    result = chat_facts
    for call in calls:
        result.append(
            {
                **call,
                "id": f"workflow:{call['workflow_id']}:{call['call_id']}",
                "source": "workflow",
                "chat_id": None,
                "agent": None,
                "agent_name": None,
                "tokens": token_counts(_json(call["tokens"])),
                "responses": _integer(call["responses"]),
                "reports": _integer(call["reports"]),
            }
        )
    return result


def _sum(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any] | None:
    if right is None:
        return left
    return {key: (left or {}).get(key, 0) + right.get(key, 0) for key in TOKEN_FIELDS}


def _sum_cost(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any] | None:
    if right is None:
        return left
    return {key: (left or {}).get(key, 0.0) + right.get(key, 0.0) for key in TOKEN_FIELDS}


def _round_cost(cost: dict[str, Any] | None) -> dict[str, Any] | None:
    if cost is None:
        return None
    rounded = {key: round(cost.get(key, 0.0), 6) for key in TOKEN_FIELDS}
    rounded["total"] = round(sum(cost.get(key, 0.0) for key in TOKEN_FIELDS), 6)
    return rounded


def _metrics(facts: list[dict[str, Any]]) -> dict[str, Any]:
    tokens = None
    cost = None
    for fact in facts:
        tokens = _sum(tokens, fact["tokens"])
        cost = _sum_cost(cost, fact.get("cost"))
    return {
        "tokens": {**tokens, "total": sum(tokens.values())} if tokens is not None else None,
        "cost": _round_cost(cost),
        "executions": len({f["id"] for f in facts}),
        "responses": sum(f["responses"] for f in facts),
        "reports": sum(f["reports"] for f in facts),
    }


def _options(facts: list[dict[str, Any]], key: str, label: str | None = None) -> list[dict[str, Any]]:
    options = {f.get(key) or "": f.get(label or key) or f.get(key) or "Unknown" for f in facts}
    return [
        {"id": k, "label": v}
        for k, v in sorted(options.items(), key=lambda item: (str(item[1]).lower(), item[0]))
    ]


def _workload(fact: dict[str, Any]) -> str:
    return "workflows" if fact["workflow"] or fact["source"] == "workflow" else "chats"


def _chart(
    group: str,
    days: list[dict[str, Any]],
    buckets: dict[str, Any],
    facets: dict[str, Any],
    metric: str = "tokens",
) -> dict[str, Any]:
    """Use one range-wide series order so the colors and totals reconcile every day."""
    key = CHART_KEYS[group]
    if group == "workload":
        missing = ""
        labels = {"chats": "Chats", "workflows": "Workflows"}
    else:
        missing, fallback = CHART_MISSING[group]
        labels = {item["id"]: item["label"] for item in facets[group]}
        labels.setdefault(missing, fallback)

    is_cost = metric == "cost"
    range_totals: dict[str, Any] = defaultdict(float if is_cost else int)
    day_totals = []
    for day in days:
        totals: dict[str, Any] = defaultdict(float if is_cost else int)
        for fact in buckets[day["date"]]:
            if is_cost:
                if fact.get("cost") is None:
                    continue
                amount = sum(fact["cost"].values())
            else:
                if not fact["tokens"]:
                    continue
                amount = sum(fact["tokens"].values())
            identity = _workload(fact) if group == "workload" else fact.get(key) or missing
            totals[identity] += amount
            range_totals[identity] += amount
        day_totals.append(totals)

    ordered = sorted(range_totals, key=lambda identity: (-range_totals[identity], identity))
    named = ordered[:CHART_NAMED_SERIES]
    rest = ordered[CHART_NAMED_SERIES:]
    fmt = (lambda v: round(v, 6)) if is_cost else (lambda v: v)
    series = [
        {"id": identity, "label": labels.get(identity, identity), "total": fmt(range_totals[identity])}
        for identity in named
    ]
    if rest:
        series.append(
            {
                "id": None,
                "label": "Other",
                "total": fmt(sum(range_totals[identity] for identity in rest)),
                "count": len(rest),
            }
        )
    for day, totals in zip(days, day_totals, strict=True):
        day["series"] = [fmt(totals.get(identity, 0.0 if is_cost else 0)) for identity in named]
        if rest:
            if is_cost:
                day["series"].append(round(sum(totals.get(identity, 0.0) for identity in rest), 6))
            else:
                # The remainder is already represented by this day's overall total.
                day["series"].append((day["tokens"] or {}).get("total", 0) - sum(day["series"]))
    return {"group": group, "metric": metric, "series": series}


def _row(fact: dict[str, Any], who: Principal) -> dict[str, Any]:
    own = fact["user"] == who.user_id
    return {
        "id": fact["id"],
        "created_at": fact["created_at"],
        "model": fact.get("model") or "Unknown model",
        "agent": fact.get("agent") or "",
        "agent_name": fact.get("agent_name") or "No saved profile",
        "agent_set": fact.get("agent_set") or "",
        "workflow": fact["workflow"],
        "trigger": fact["trigger"],
        "user": fact["user"] or "",
        "user_name": fact["user_name"],
        "state": fact["state"],
        "workload": _workload(fact),
        "href": (f"/chats/{fact['chat_id']}" if fact["source"] == "chat" else f"/runs/{fact['workflow_id']}")
        if own
        else None,
        **_metrics([fact]),
    }


def report(
    *,
    start: str,
    end: str,
    timezone: str,
    who: Principal,
    group: str = "models",
    user: str = "",
    model: str = "",
    agent: str = "",
    workflow: str = "",
    workload: str = "",
    offset: int = 0,
    limit: int = 50,
    sort: str = "tokens",
    chart_group: str | None = None,
    chart_metric: str = "tokens",
) -> dict[str, Any]:
    first, last, zone, lower, upper = window(start, end, timezone)
    if (
        group not in GROUPS
        or workload not in {"", "chats", "workflows"}
        or sort not in {"tokens", "cost", "newest", "name"}
    ):
        raise HTTPException(422, "Choose a supported breakdown, workload and sort order")
    if chart_group is not None and chart_group not in CHART_KEYS:
        raise HTTPException(422, "Choose a supported chart grouping")
    if chart_metric not in CHART_METRICS:
        raise HTTPException(422, "Choose a supported chart metric")
    if "users" in (group, chart_group) and who.role != "admin":
        raise HTTPException(403, "Account breakdown requires an administrator")
    # Even administrator API keys and delegated agents must not gain workspace
    # analytics through a broad settings grant. Routes require human sessions.
    if who.role != "admin" and user and user != who.user_id:
        raise HTTPException(403, "Usage belongs to your account")
    owner = who.user_id if who.role != "admin" else None
    with db.read_snapshot() as connection:
        facts = _facts(
            lower, upper, owner, lambda sql, params: [dict(row) for row in connection.execute(sql, params)]
        )
    facets = {
        "models": [
            {
                **item,
                "id": item["id"] or "__unknown__",
                "label": item["label"] if item["id"] else "Unknown model",
            }
            for item in _options(facts, "model")
        ],
        "agents": [
            {
                "id": "__none__" if not item["id"] else item["id"],
                "label": "No saved profile" if not item["id"] else item["label"],
            }
            for item in _options(facts, "agent", "agent_name")
        ],
        "workflows": _options([f for f in facts if f["workflow"]], "workflow"),
        "users": [
            {**item, "id": item["id"] or "__unknown__"} for item in _options(facts, "user", "user_name")
        ]
        if who.role == "admin"
        else [],
    }
    selected = [
        f
        for f in facts
        if (not user or (f["user"] or "__unknown__") == user)
        and (not model or (f.get("model") or "__unknown__") == model)
        and (not agent or (f.get("agent") or "__none__") == agent)
        and (not workflow or f["workflow"] == workflow)
        and (not workload or _workload(f) == workload)
    ]
    from . import model_tiers

    lookup = model_tiers.pricing_index()
    rate_cache: dict[str, dict[str, Any] | None] = {}
    priced_tokens = 0
    unpriced_tokens = 0
    unpriced_models: set[str] = set()
    for fact in selected:
        model_id = fact.get("model") or ""
        if model_id not in rate_cache:
            rate_cache[model_id] = model_tiers.match_model_pricing(model_id, lookup)
        fact["cost"] = model_tiers.token_cost_usd(fact["tokens"], rate_cache[model_id])
        if fact["tokens"]:
            tok_total = sum(fact["tokens"].values())
            if fact["cost"] is not None:
                priced_tokens += tok_total
            else:
                unpriced_tokens += tok_total
                unpriced_models.add(model_id or "Unknown model")
    pricing = {
        "available": lookup is not None,
        "source": "openrouter",
        "fetched_at": lookup["fetched_at"] if lookup else None,
        "priced_tokens": priced_tokens,
        "unpriced_tokens": unpriced_tokens,
        "unpriced_models": sorted(unpriced_models),
    }
    buckets = defaultdict(list)
    for fact in selected:
        day = datetime.fromtimestamp(fact["created_at"], zone).date().isoformat()
        buckets[day].append(fact)
    days = []
    for i in range((last - first).days + 1):
        day = (first + timedelta(days=i)).isoformat()
        daily = buckets[day]
        days.append(
            {
                "date": day,
                **_metrics(daily),
                "chats": _metrics([f for f in daily if _workload(f) == "chats"])["tokens"],
                "workflows": _metrics([f for f in daily if _workload(f) == "workflows"])["tokens"],
            }
        )
    rows = []
    if group in {"executions", "runs"}:
        executions = defaultdict(list)
        for fact in selected:
            identity = fact["workflow_id"] if group == "runs" else fact["id"]
            if identity:
                executions[identity].append(fact)
        for items in executions.values():
            row = _row(items[0], who)
            row.update(_metrics(items))
            if any(f["state"] == "running" for f in items):
                row["state"] = "running"
            models = sorted({f.get("model") or "Unknown model" for f in items})
            row["model"] = ", ".join(models)
            row["label"] = row["agent_name"]
            if group == "runs":
                row["id"] = items[0]["workflow_id"]
                row["label"] = items[0]["workflow"] or row["id"]
                row["created_at"] = min(f["created_at"] for f in items)
                row["agent_name"] = ", ".join(
                    sorted({f.get("agent_name") or "No saved profile" for f in items})
                )
                row["href"] = f"/runs/{row['id']}" if all(f["user"] == who.user_id for f in items) else None
            rows.append(row)
    else:
        key = {"models": "model", "agents": "agent", "workflows": "workflow", "users": "user"}[group]
        grouped = defaultdict(list)
        for fact in selected:
            if group == "workflows" and not fact["workflow"]:
                continue
            grouped[fact.get(key) or ""].append(fact)
        for identity, items in grouped.items():
            label = identity
            if group == "agents":
                label = next((f["agent_name"] for f in items if f.get("agent_name")), "No saved profile")
            elif group == "users":
                label = items[0]["user_name"]
            elif group == "models":
                label = identity or "Unknown model"
            rows.append(
                {
                    "id": identity or ("__none__" if group == "agents" else "__unknown__"),
                    "label": label,
                    "created_at": max(f["created_at"] for f in items),
                    **_metrics(items),
                }
            )
    if sort == "newest":
        rows.sort(key=lambda row: (-float(row["created_at"]), row["id"]))
    elif sort == "name":
        rows.sort(key=lambda row: (str(row["label"]).lower(), row["id"]))
    elif sort == "cost":
        rows.sort(
            key=lambda row: (
                -(cost["total"] if isinstance(cost := row.get("cost"), dict) else -1.0),
                row["id"],
            )
        )
    else:
        rows.sort(
            key=lambda row: (
                -(tokens["total"] if isinstance(tokens := row.get("tokens"), dict) else -1),
                row["id"],
            )
        )
    return {
        "start": start,
        "end": end,
        "timezone": timezone,
        "admin": who.role == "admin",
        "summary": _metrics(selected),
        "pricing": pricing,
        "daily": days,
        **(
            {"chart": _chart(chart_group, days, buckets, facets, metric=chart_metric)}
            if chart_group is not None
            else {}
        ),
        "facets": facets,
        "group": group,
        "rows": rows[offset : offset + limit],
        "count": len(rows),
        "offset": offset,
        "limit": limit,
    }


def export_csv(data: dict[str, Any]) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    fields = [
        "id",
        "label",
        "created_at",
        "model",
        "agent_name",
        "agent_set",
        "workflow",
        "trigger",
        "user_name",
        "state",
    ]
    cost_columns = [
        "cost_input_usd",
        "cost_output_usd",
        "cost_cache_read_usd",
        "cost_cache_write_usd",
        "cost_total_usd",
    ]
    writer.writerow(
        [
            "start",
            "end",
            "timezone",
            *fields,
            *TOKEN_FIELDS,
            "total",
            *cost_columns,
            "executions",
            "responses",
            "reports",
        ]
    )
    for row in data["rows"]:
        tokens = row.get("tokens") or {}
        cost = row.get("cost") or {}
        values = [
            data["start"],
            data["end"],
            data["timezone"],
            *[row.get(key, "") for key in fields],
            *[tokens.get(key, "") for key in (*TOKEN_FIELDS, "total")],
            *[cost.get(key, "") for key in (*TOKEN_FIELDS, "total")],
            row["executions"],
            row["responses"],
            row["reports"],
        ]
        writer.writerow(
            [
                "'" + value
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@"))
                else value
                for value in values
            ]
        )
    return output.getvalue()
