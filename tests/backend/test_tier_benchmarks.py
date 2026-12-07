"""The API key is write-only, and benchmark routing is a complete, opt-in mode."""

from __future__ import annotations

from urllib.parse import urlparse

import httpx
import pytest
from nautionette_backend import catalog, model_tiers, tier_benchmarks
from nautionette_backend.pi_package_secrets import unseal

PATH = "/api/model-tiers/benchmark"
KEY = "fixture-aa-key-not-a-credential"


def row(slug, name, score, cost, *, date="2026-10-26"):
    return {
        "name": name,
        "slug": slug,
        "release_date": date,
        "model_creator": {"name": "OpenAI"},
        "evaluations": {"artificial_analysis_intelligence_index": score},
        "artificial_analysis_intelligence_index_cost": {"cost_per_task": {"total_cost": cost}},
    }


ROWS = [
    row("terra-low", "Terra (Low)", 32, 0.001),
    row("terra-high", "Terra (High)", 46, 0.02),
    row("terra-xhigh", "Terra (Xhigh)", 51, 0.04),
    row("terra", "Terra (Max)", 58, 0.05),
    row("unknown-effort", "Terra (Reasoning)", 85, 0.001),
    row("sol-medium", "Sol (Medium)", 48, 0.03),
    row("sol", "Sol (Max, Default Fallback)", 61, 0.08),
    row("missing-price", "Sol (High)", 54, None),
    row("other-configuration", "Terra (High, Based on Sol)", 90, 0.001),
]
REFERENCES = [
    {"id": f"openai/{name}", "canonical_slug": f"openai/{name}-20261026"} for name in ("terra", "sol")
]
RANKINGS = {
    "data": {
        "aaData": {
            "indexes": {
                "intelligence_index": [
                    {
                        "openrouter_slug": ref["id"],
                        "permaslug": ref["canonical_slug"],
                        "aa_name": f"{name} (Max)",
                    }
                    for name, ref in zip(("Terra", "Sol"), REFERENCES, strict=True)
                ]
            }
        }
    }
}
ROUTES = [
    {
        "id": f"{provider}/{name}",
        "name": name.title(),
        "integration": provider,
        "provider": "openai",
        "api": "openai-responses",
        "supports_reasoning": True,
        "reasoning_efforts": efforts,
    }
    for provider, name, efforts in (
        ("copilot", "terra", ["low", "high", "xhigh"]),
        ("copilot", "sol", ["medium", "max"]),
        ("openai", "terra", ["low", "high", "max"]),
        ("copilot", "terra-20260501", ["low", "high", "max"]),  # different release
    )
]


def page(number, models, *, version=5):
    return httpx.Response(
        200,
        json={
            "intelligence_index_version": version,
            "pagination": {"page": number, "total_pages": 2, "has_more": number == 1},
            "data": models,
        },
    )


@pytest.fixture
def benchmark_feed(monkeypatch, http):
    requests = []

    async def references(url):
        return RANKINGS if url == model_tiers.OPENROUTER_BENCHMARKS_URL else {"data": REFERENCES}

    async def catalog_models():
        return ROUTES

    def reply(request):
        assert request.url.host == urlparse(tier_benchmarks.API_URL).hostname
        requests.append(int(request.url.params["page"]))
        if request.headers["x-api-key"] != KEY:
            return httpx.Response(401, text=f"Rejecting {request.headers['x-api-key']}")
        return page(1, ROWS[:4]) if requests[-1] == 1 else page(2, ROWS[4:])

    monkeypatch.setattr(model_tiers.model_catalog, "payload", references)
    monkeypatch.setattr(model_tiers, "_load_catalog_models", catalog_models)
    monkeypatch.setattr(catalog, "cached_models", lambda: ROUTES)
    http[tier_benchmarks.API_URL] = reply
    return requests


def test_enable_refresh_replacement_disconnect_are_atomic(client, db, http, benchmark_feed):
    assert client.get("/api/model-tiers").json().get("benchmark") is None
    failed = client.put(PATH, json={"api_key": "rejected-fixture"})
    assert failed.status_code == 422
    assert "rejected the key" in failed.text and "rejected-fixture" not in failed.text
    assert db.get_setting(model_tiers.BENCHMARK_CREDENTIAL_KEY) is None

    response = client.put(PATH, json={"api_key": KEY})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    view = response.json()
    assert KEY not in response.text
    assert len(view["benchmark"]["points"]) == len(ROWS) - 1
    assert view["models"] == []  # never mix OpenRouter estimates into this chart
    chain = view["providers"]["copilot"]["tiers"]["smart"]
    assert [(m["id"], m["benchmark_reasoning_effort"]) for m in chain["models"]] == [
        ("copilot/terra", "high"),
        ("copilot/sol", "medium"),
    ]
    assert chain["primary"]["usd_per_100_tasks"] == 2
    assert "usd_per_100_requests" not in chain["primary"]
    assert view["providers"]["copilot"]["tiers"]["genius"]["primary"]["id"] == "copilot/sol"
    stored_key = db.get_setting(model_tiers.BENCHMARK_CREDENTIAL_KEY)
    assert KEY not in stored_key
    assert unseal(stored_key, namespace=model_tiers.BENCHMARK_NAMESPACE) == {"key": KEY}
    assert benchmark_feed == [1, 1, 2]

    replacement = client.put(PATH, json={"api_key": "bad-replacement"})
    assert replacement.status_code == 422
    assert db.get_setting(model_tiers.BENCHMARK_CREDENTIAL_KEY) == stored_key
    assert client.get("/api/model-tiers").json()["benchmark"] == view["benchmark"]

    refreshed = client.post("/api/model-tiers/refresh")
    assert refreshed.status_code == 200 and refreshed.json()["last_error"] is None
    assert benchmark_feed[-2:] == [1, 2]
    http[tier_benchmarks.API_URL] = lambda _: httpx.Response(429, text=KEY)
    refreshed = client.post("/api/model-tiers/refresh")
    assert refreshed.status_code == 200
    assert KEY not in refreshed.text
    assert "rate limit" in refreshed.json()["last_error"]
    assert refreshed.json()["benchmark"]["points"] == view["benchmark"]["points"]
    assert refreshed.json()["stale"] is True

    assert client.delete(PATH).status_code == 204
    assert client.get("/api/model-tiers").json().get("benchmark") is None
    assert db.get_setting(model_tiers.BENCHMARK_CREDENTIAL_KEY) is None
    assert db.get_setting(model_tiers.BENCHMARK_KEY) is None


def test_enable_rejects_empty_coverage_and_partial_pagination(client, db, http, benchmark_feed, monkeypatch):
    async def unsupported():
        return [{**route, "reasoning_efforts": []} for route in ROUTES]

    monkeypatch.setattr(model_tiers, "_load_catalog_models", unsupported)
    error = client.put(PATH, json={"api_key": KEY})
    assert error.status_code == 422 and "No connected provider" in error.text
    assert model_tiers.benchmark_snapshot() is None
    assert db.get_setting(model_tiers.BENCHMARK_CREDENTIAL_KEY) is None

    http[tier_benchmarks.API_URL] = lambda req: (
        page(1, ROWS[:4]) if req.url.params["page"] == "1" else page(2, ROWS[4:], version=6)
    )
    error = client.put(PATH, json={"api_key": KEY})
    assert error.status_code == 422 and "changed during pagination" in error.text
    assert db.get_setting(model_tiers.BENCHMARK_KEY) is None


def test_only_admin_sessions_can_set_a_key(client, anonymous, db, benchmark_feed):
    assert anonymous.put(PATH, json={"api_key": KEY}).status_code == 401
    assert client.put(PATH, json={"api_key": KEY + "\ninvalid"}).status_code == 422
    assert client.put(PATH, json={"api_key": "x" * 5000}).status_code == 413
    token = client.post(
        "/api/tokens", json={"name": "test token", "grants": [{"scope": "integrations:manage"}]}
    ).json()
    assert (
        anonymous.put(
            PATH, json={"api_key": KEY}, headers={"Authorization": f"Bearer {token['secret']}"}
        ).status_code
        == 403
    )
    db.execute("UPDATE auth_users SET role='member' WHERE id='test-admin'")
    assert client.put(PATH, json={"api_key": KEY}).status_code == 403
    assert client.delete(PATH).status_code == 403
    assert benchmark_feed == []


@pytest.mark.asyncio
async def test_live_pairs_drive_options_and_sticky_fallback(db, monkeypatch):
    db.set_setting(model_tiers.BENCHMARK_KEY, tier_benchmarks.build_snapshot(ROWS, 5, REFERENCES, RANKINGS))
    selection = "tier:copilot:smart"
    options = await model_tiers.tier_options(ROUTES)
    (option,) = (item for item in options if item["id"] == selection)
    assert option["primary_model"] == "copilot/terra"
    assert option["automatic_reasoning_effort"] == "high"
    assert option["usd_per_100_tasks"] == 2 and option["usd_per_100_requests"] is None
    resolved = await model_tiers.resolve_selection(selection, catalog_models=ROUTES)
    assert model_tiers.generation_candidates(resolved) == [
        ("copilot/terra", "openai-responses", "high"),
        ("copilot/sol", "openai-responses", "medium"),
    ]
    sticky = model_tiers.apply_sticky_failover(resolved, "copilot/sol")
    assert sticky["automatic_reasoning_effort"] == "medium"
    assert sticky["fallbacks"][0]["automatic_reasoning_effort"] == "high"

    job = {
        "model": "copilot/terra",
        "model_tier": {"selection": selection},
        "reasoning_effort": "high",
        "model_reasoning": {"efforts": ["high"]},
        "model_fallbacks": [
            {"id": "copilot/sol", "reasoning_effort": "medium", "reasoning": {"efforts": ["medium"]}}
        ],
    }
    monkeypatch.setattr(model_tiers, "sticky_failover_model", lambda *a, **k: "copilot/sol")
    assert model_tiers.apply_sticky_failover_to_job("test-chat", job)
    assert job["reasoning_effort"] == "medium"
    assert job["model_fallbacks"][0]["reasoning_effort"] == "high"


def test_chat_admission_pins_each_effort_and_ignores_saved_tier_overrides(client, backend, benchmark_feed):
    assert client.put(PATH, json={"api_key": KEY}).status_code == 200
    response = client.post("/api/chats", json={"model": "tier:copilot:smart", "reasoning_effort": "max"})
    assert response.status_code == 200, response.text
    chat = response.json()
    turn = client.post(f"/api/chats/{chat['id']}/messages", json={"text": "Hello"})
    assert turn.status_code == 200, turn.text
    job = backend.broker.jobs[-1]
    assert job["model"] == "copilot/terra"
    assert job["reasoning_effort"] == "high"
    assert [(fb["id"], fb["reasoning_effort"]) for fb in job["model_fallbacks"]] == [
        ("copilot/sol", "medium")
    ]
    assert KEY not in str(job)


def test_ambiguous_releases_and_efforts_are_reference_only():
    rows = [
        *ROWS,
        row("terra-old", "Terra (Max)", 58, 0.05, date="2026-10-25"),
        row("sol-duplicate", "Sol (Medium, Default Fallback)", 40, 0.01),
    ]
    result = tier_benchmarks.build_snapshot(rows, 5, REFERENCES, RANKINGS)
    by_id = {p["pair_id"]: p for p in result["points"]}
    assert by_id["aa:terra"]["reference_id"] is None
    assert by_id["aa:terra-high"]["reference_id"] is None
    assert by_id["aa:sol-medium"]["reference_id"] is None
    assert by_id["aa:sol"]["reference_id"] == "openai/sol"
