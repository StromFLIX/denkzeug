"""Tests for OpenRouter benchmark clustering, per-provider Pareto mapping, and tier resolution."""

from __future__ import annotations

from typing import Any

import pytest
from nautionette_backend import model_levels, model_tiers


def _sample_openrouter_payload() -> dict[str, Any]:
    return {
        "data": [
            # Cheap cluster
            {
                "id": "openai/gpt-oss-120b",
                "name": "OpenAI: gpt-oss-120b",
                "pricing": {"prompt": "0.00000005", "completion": "0.00000025"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 3.8}},
            },
            {
                "id": "google/gemma-4-26b-a4b-it",
                "name": "Google: Gemma 4 26B",
                "pricing": {"prompt": "0.00000009", "completion": "0.00000030"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 4.0}},
            },
            {
                "id": "nvidia/nemotron-3.5-super-vl",
                "name": "NVIDIA: Nemotron 3.5",
                "pricing": {"prompt": "0.00000015", "completion": "0.00000045"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 13.6}},
            },
            # General cluster
            {
                "id": "anthropic/claude-haiku-5.5",
                "name": "Anthropic: Claude Haiku 5.5",
                "pricing": {
                    "prompt": "0.0000001",
                    "completion": "0.0000005",
                    "input_cache_read": "0.00000001",
                    "input_cache_write": "0.000000125",
                },
                "benchmarks": {"artificial_analysis": {"intelligence_index": 36.5}},
            },
            {
                "id": "openai/gpt-6-luna",
                "name": "OpenAI: GPT-6 Luna",
                "pricing": {"prompt": "0.0000001", "completion": "0.0000005"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 27.9}},
            },
            {
                "id": "z-ai/glm-5.3-flash",
                "name": "Z.ai: GLM 5.3 Flash",
                "pricing": {"prompt": "0.0000000356", "completion": "0.0000000815"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 27.7}},
            },
            # Smart cluster
            {
                "id": "google/gemini-4-carbon",
                "name": "Google: Gemini 4 Carbon",
                "pricing": {"prompt": "0.000002", "completion": "0.000010"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 60.1}},
            },
            {
                "id": "openai/gpt-6.2-sol",
                "name": "OpenAI: GPT-6.2 Sol",
                "pricing": {"prompt": "0.000002", "completion": "0.000010"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 57.3}},
            },
            {
                "id": "anthropic/claude-sonnet-5.5",
                "name": "Anthropic: Claude Sonnet 5.5",
                "pricing": {"prompt": "0.000002", "completion": "0.000010"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 54.7}},
            },
            {
                "id": "openai/gpt-6.1-terra",
                "name": "OpenAI: GPT-6.1 Terra",
                "pricing": {"prompt": "0.000001", "completion": "0.000005"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 51.4}},
            },
            # Genius cluster
            {
                "id": "anthropic/claude-fable-5.2",
                "name": "Anthropic: Claude Fable 5.2",
                "pricing": {"prompt": "0.000008", "completion": "0.000040"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 64.8}},
            },
            {
                "id": "openai/gpt-6.2-astra",
                "name": "OpenAI: GPT-6.2 Astra",
                "pricing": {"prompt": "0.000008", "completion": "0.000040"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 62.2}},
            },
            {
                "id": "anthropic/claude-opus-5.5",
                "name": "Anthropic: Claude Opus 5.5",
                "pricing": {"prompt": "0.000004", "completion": "0.000020"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 59.1}},
            },
            # Batch variant — must be excluded
            {
                "id": "anthropic/claude-fable-5.2:batch",
                "name": "Anthropic: Claude Fable 5.2 (batch)",
                "pricing": {"prompt": "0.000004", "completion": "0.000020"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 64.8}},
            },
            # Unscored — must be excluded
            {
                "id": "vendor/unscored-model",
                "name": "Vendor: Unscored",
                "pricing": {"prompt": "0.000001", "completion": "0.000002"},
                "benchmarks": {},
            },
        ]
    }


def test_extract_excludes_batches_and_uses_cache_weights():
    weights = {"input": 0.5, "output": 0.1, "cache_read": 0.3, "cache_write": 0.1}
    extracted = model_tiers.extract_openrouter_models(_sample_openrouter_payload(), weights)
    ids = [m["id"] for m in extracted["models"]]
    assert "anthropic/claude-fable-5.2:batch" not in ids
    assert "vendor/unscored-model" not in ids
    assert extracted["excluded_batch"] == 1
    assert extracted["excluded_unscored"] == 1

    haiku = next(m for m in extracted["models"] if m["id"] == "anthropic/claude-haiku-5.5")
    # input=0.1, output=0.5, cache_read=0.01, cache_write=0.125
    expected = 0.5 * 0.1 + 0.1 * 0.5 + 0.3 * 0.01 + 0.1 * 0.125
    assert abs(haiku["composite_usd_per_million"] - expected) < 1e-6


def _rankings(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"data": {"aaData": {"indexes": {"intelligence_index": list(rows)}}}}


@pytest.mark.parametrize(
    "changes,conflict,expected",
    [
        ({}, False, "max"),
        ({"aa_name": "Test (High)"}, False, "high"),
        ({"aa_name": "Test (Reasoning)"}, False, None),
        ({"aa_name": "Test (Unreleased Max)"}, False, None),
        ({"permaslug": "test/other-version"}, False, None),
        ({"score": 55}, False, None),
        ({"openrouter_slug": None, "heuristic_openrouter_slug": "test/model"}, False, None),
        ({}, True, None),
    ],
)
def test_only_unambiguous_effort_for_the_same_benchmark_is_used(changes, conflict, expected):
    model = {
        "id": "test/model",
        "canonical_slug": "test/model-v1",
        "pricing": {"prompt": "0.000002", "completion": "0.000010"},
        "benchmarks": {"artificial_analysis": {"intelligence_index": 56}},
    }
    row = {"openrouter_slug": model["id"], "permaslug": model["canonical_slug"], "score": 56}
    rows = [{**row, "aa_name": "Test (Max, Default Fallback)", **changes}]
    if conflict:
        rows.append({**row, "aa_name": "Test (Low)"})
    extracted = model_tiers.extract_openrouter_models(
        {"data": [model]}, model_tiers.DEFAULT_WEIGHTS, benchmarks_payload=_rankings(*rows)
    )
    assert extracted["models"][0]["benchmark_reasoning_effort"] == expected


def test_pareto_order_peels_frontiers_correctly():
    models = [
        {"id": "a", "intelligence_index": 60.0, "composite_usd_per_million": 2.0},
        {"id": "b", "intelligence_index": 55.0, "composite_usd_per_million": 1.0},  # frontier (cheaper)
        {"id": "c", "intelligence_index": 58.0, "composite_usd_per_million": 2.5},  # dominated by a
        {"id": "d", "intelligence_index": 50.0, "composite_usd_per_million": 1.5},  # dominated by b
    ]
    ordered = model_tiers.pareto_order(models)
    assert [m["id"] for m in ordered] == ["b", "d", "a", "c"]
    assert [m["pareto_frontier"] for m in ordered] == [True, False, True, False]


def test_per_provider_mapping_does_not_recluster_cheap_provider():
    extracted = model_tiers.extract_openrouter_models(
        _sample_openrouter_payload(), model_tiers.DEFAULT_WEIGHTS
    )
    tagged, clusters, _ = model_levels.classify(extracted["models"])
    assert [c["tier"] for c in clusters] == ["cheap", "general", "smart", "genius"]

    # A provider that only offers two cheap models must NOT invent smart/genius tiers.
    cheap_only_catalog = [
        {"id": "groq/gpt-oss-120b", "name": "gpt-oss-120b", "provider": "openai", "integration": "groq"},
        {"id": "groq/gemma-4-26b-a4b-it", "name": "Gemma 4 26B", "provider": "google", "integration": "groq"},
    ]
    mapped = model_tiers.map_providers(cheap_only_catalog, tagged)
    groq = mapped["groq"]
    assert groq["matched_models"] == 2
    assert groq["available_tiers"] == ["cheap"]
    assert groq["tiers"]["genius"]["available"] is False
    assert groq["tiers"]["smart"]["available"] is False
    assert groq["tiers"]["cheap"]["primary"]["id"] == "groq/gpt-oss-120b"
    assert [m["id"] for m in groq["tiers"]["cheap"]["fallbacks"]] == ["groq/gemma-4-26b-a4b-it"]


@pytest.mark.asyncio
async def test_refresh_and_resolve_same_provider_fallback_chain(client):
    catalog_models = [
        {
            "id": "copilot/gemini-4-carbon",
            "name": "Google: Gemini 4 Carbon",
            "provider": "google",
            "integration": "copilot",
            "api": "openai-completions",
            "supports_images": True,
            "context_length": 1_000_000,
        },
        {
            "id": "copilot/gpt-6.2-sol",
            "name": "OpenAI: GPT-6.2 Sol",
            "provider": "openai",
            "integration": "copilot",
            "api": "openai-responses",
            "supports_images": True,
            "context_length": 400_000,
        },
        {
            "id": "copilot/claude-sonnet-5.5",
            "name": "Anthropic: Claude Sonnet 5.5",
            "provider": "anthropic",
            "integration": "copilot",
            "api": "openai-completions",
            "supports_images": True,
            "context_length": 1_000_000,
        },
        {
            "id": "copilot/gpt-6.1-terra",
            "name": "OpenAI: GPT-6.1 Terra",
            "provider": "openai",
            "integration": "copilot",
            "api": "openai-responses",
            "supports_images": True,
            "context_length": 400_000,
        },
        {
            "id": "copilot/claude-fable-5.2",
            "name": "Anthropic: Claude Fable 5.2",
            "provider": "anthropic",
            "integration": "copilot",
            "api": "openai-completions",
            "supports_images": True,
            "context_length": 1_000_000,
        },
    ]

    primary = catalog_models[3]
    primary.update(supports_reasoning=True, reasoning_efforts=["low", "high", "max"])
    result = await model_tiers.refresh(
        catalog_models=catalog_models,
        openrouter_payload=_sample_openrouter_payload(),
        benchmarks_payload=_rankings(
            {
                "openrouter_slug": "openai/gpt-6.1-terra",
                "permaslug": "openai/gpt-6.1-terra",
                "score": 51.4,
                "aa_name": "GPT-6.1 Terra (Max)",
            }
        ),
        force=True,
    )
    assert result["ready"] is True
    assert "copilot" in result["providers"]

    resolved = await model_tiers.resolve_selection("tier:copilot:smart", catalog_models=catalog_models)
    assert resolved["is_tier"] is True
    assert resolved["integration"] == "copilot"
    assert resolved["tier"] == "smart"
    # Cheapest model meeting the Smart minimum leads; higher scores also qualify.
    assert resolved["primary_model"] == "copilot/gpt-6.1-terra"
    assert resolved["automatic_reasoning_effort"] == "max"
    option = next(
        option for option in await model_tiers.tier_options(catalog_models) if option["tier"] == "smart"
    )
    assert option["benchmark_reasoning_effort"] == option["automatic_reasoning_effort"] == "max"
    assert option["reasoning_efforts"] == ["low", "high", "max"]

    primary["reasoning_efforts"] = ["low", "high"]
    unsupported = await model_tiers.resolve_selection("tier:copilot:smart", catalog_models=catalog_models)
    assert unsupported["automatic_reasoning_effort"] is None
    assert unsupported["primary_model"] == resolved["primary_model"]
    assert unsupported["fallbacks"] == resolved["fallbacks"]
    option = next(
        option for option in await model_tiers.tier_options(catalog_models) if option["tier"] == "smart"
    )
    assert option["benchmark_reasoning_effort"] == "max"
    assert option["automatic_reasoning_effort"] is None

    # All fallbacks come from the same provider (copilot)
    fallback_ids = [fb["id"] for fb in resolved["fallbacks"]]
    assert all(fid.startswith("copilot/") for fid in fallback_ids)
    # At the same price, the higher intelligence wins. Fable also meets the floor.
    assert fallback_ids[0] == "copilot/gemini-4-carbon"
    assert set(fallback_ids) == {
        "copilot/gemini-4-carbon",
        "copilot/gpt-6.2-sol",
        "copilot/claude-sonnet-5.5",
        "copilot/claude-fable-5.2",
    }

    # Snapshot staleness check respects 24h interval
    snap = model_tiers.stored_snapshot()
    assert snap is not None
    assert model_tiers.snapshot_is_stale(snap, now=snap["fetched_at"] + 3600) is False
    assert model_tiers.snapshot_is_stale(snap, now=snap["fetched_at"] + 86_401) is True


def test_model_tiers_api_endpoints(client, monkeypatch):
    seen_urls: list[str] = []

    async def fake_payload(url: str) -> dict[str, Any]:
        seen_urls.append(url)
        if url == model_tiers.OPENROUTER_MODELS_URL:
            return _sample_openrouter_payload()
        if url == model_tiers.OPENROUTER_FIND_URL:
            return {
                "data": {
                    "models": [
                        {"slug": "openai/gpt-6.2-sol", "permaslug": "openai/gpt-6.2-sol-20261101"},
                        {"slug": "google/gemini-4-carbon", "permaslug": "google/gemini-4-carbon-20261101"},
                    ],
                    "analytics": {
                        "openai/gpt-6.2-sol-20261101": {
                            "count": 1000,
                            "total_prompt_tokens": 40_000_000,
                            "total_native_tokens_cached": 35_000_000,
                            "total_completion_tokens": 440_000,
                            "total_native_tokens_reasoning": 170_000,
                        },
                        "google/gemini-4-carbon-20261101": {
                            "count": 1000,
                            "total_prompt_tokens": 40_000_000,
                            "total_native_tokens_cached": 35_000_000,
                            "total_completion_tokens": 2_000_000,
                            "total_native_tokens_reasoning": 1_200_000,
                        },
                    },
                }
            }
        if url == model_tiers.OPENROUTER_BENCHMARKS_URL:
            return {
                "data": {
                    "aaData": {"indexes": {"intelligence_index": []}},
                    "costPerRequest": {
                        "openai/gpt-6.2-sol-20261101": 2.31,
                        "google/gemini-4-carbon-20261101": 5.43,
                    },
                }
            }
        raise AssertionError(f"Unexpected URL {url}")

    monkeypatch.setattr(model_tiers.model_catalog, "payload", fake_payload)

    res = client.get("/api/model-tiers")
    assert res.status_code == 200
    assert res.json()["ready"] is False

    refreshed = client.post("/api/model-tiers/refresh")
    assert refreshed.status_code == 200
    body = refreshed.json()
    assert body["ready"] is True
    assert set(seen_urls) == {
        model_tiers.OPENROUTER_MODELS_URL,
        model_tiers.OPENROUTER_FIND_URL,
        model_tiers.OPENROUTER_BENCHMARKS_URL,
    }
    assert body["stats"]["excluded_batch"] == 1
    assert body["stats"]["with_request_tokens"] == 2
    assert body["stats"]["with_openrouter_request_cost"] == 2
    assert len(body["clusters"]) == 4

    # Subsequent GET returns persisted snapshot
    again = client.get("/api/model-tiers")
    assert again.status_code == 200
    assert again.json()["ready"] is True
    assert again.json()["fetched_at"] == body["fetched_at"]


@pytest.mark.asyncio
async def test_per_100_requests_penalizes_verbose_model_directly_from_openrouter_tokens(client):
    """A model emitting 5x more output/reasoning tokens must not win even when workspace output was tiny."""
    or_payload = {
        "data": [
            {
                "id": "openai/gpt-6.2-sol",
                "canonical_slug": "openai/gpt-6.2-sol-20261101",
                "name": "OpenAI: GPT-6.2 Sol",
                "pricing": {
                    "prompt": "0.000002",
                    "completion": "0.000010",
                    "input_cache_read": "0.0000002",
                    "input_cache_write": "0.000002",
                },
                "benchmarks": {"artificial_analysis": {"intelligence_index": 57.3}},
            },
            {
                "id": "google/gemini-4-carbon",
                "canonical_slug": "google/gemini-4-carbon-20261101",
                "name": "Google: Gemini 4 Carbon",
                "pricing": {
                    "prompt": "0.000002",
                    "completion": "0.000010",
                    "input_cache_read": "0.0000001",
                    "input_cache_write": "0.0000001",
                },
                "benchmarks": {"artificial_analysis": {"intelligence_index": 60.1}},
            },
        ]
    }
    find_payload = {
        "data": {
            "models": [],
            "analytics": {
                "openai/gpt-6.2-sol-20261101": {
                    "count": 10_000,
                    "total_prompt_tokens": 500_000_000,
                    "total_native_tokens_cached": 450_000_000,
                    "total_completion_tokens": 4_400_000,  # 440 out/req -> 44,000 / 100 req
                    "total_native_tokens_reasoning": 1_700_000,
                },
                "google/gemini-4-carbon-20261101": {
                    "count": 10_000,
                    "total_prompt_tokens": 500_000_000,
                    "total_native_tokens_cached": 450_000_000,
                    "total_completion_tokens": 22_000_000,  # 2,200 out/req -> 220,000 / 100 req
                    "total_native_tokens_reasoning": 14_000_000,
                },
            },
        }
    }
    usage = {
        "source": "usage",
        "requests": 2,
        "per_100_requests": {
            "input": 1_000_000.0,
            "cache_read": 5_000_000.0,
            "cache_write": 200_000.0,
            "output": 500.0,  # Even with tiny workspace output, OpenRouter's full output volume applies!
            "total": 6_200_500.0,
        },
        "weights": {
            "input": 1_000_000 / 6_200_500,
            "cache_read": 5_000_000 / 6_200_500,
            "cache_write": 200_000 / 6_200_500,
            "output": 500 / 6_200_500,
        },
    }
    extracted = model_tiers.extract_openrouter_models(
        or_payload,
        usage["weights"],
        find_payload=find_payload,
        usage=usage,
    )
    assert extracted["pricing"]["cost_basis"] == "workspace_and_openrouter_tokens"
    assert "output_scale" not in extracted["pricing"]

    by_id = {m["id"]: m for m in extracted["models"]}
    sol = by_id["openai/gpt-6.2-sol"]
    carbon = by_id["google/gemini-4-carbon"]
    # Exact untouched OpenRouter output tokens per 100 requests are preserved on each model.
    assert sol["tokens_per_100_requests"]["output"] == 44_000.0
    assert carbon["tokens_per_100_requests"]["output"] == 220_000.0
    # Per-million rate alone favored verbose carbon, but 100-request cost rightly favors concise sol!
    assert carbon["composite_usd_per_million"] < sol["composite_usd_per_million"]
    assert sol["usd_per_100_requests"] < carbon["usd_per_100_requests"]

    catalog = [
        {"id": "copilot/gpt-6.2-sol", "integration": "copilot"},
        {"id": "copilot/gemini-4-carbon", "integration": "copilot"},
    ]
    mapped = model_tiers.map_providers(catalog, extracted["models"])["copilot"]["tiers"]["genius"]
    assert mapped["primary"]["id"] == "copilot/gpt-6.2-sol"
    assert mapped["fallbacks"][0]["id"] == "copilot/gemini-4-carbon"


def test_falls_back_to_openrouter_cost_per_100_requests_and_keeps_free_models_zero():
    or_payload = {
        "data": [
            {
                "id": "openai/gpt-6.2-sol",
                "canonical_slug": "openai/gpt-6.2-sol-20261101",
                "name": "OpenAI: GPT-6.2 Sol",
                "pricing": {"prompt": "0.000002", "completion": "0.000010"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 57.3}},
            },
            {
                "id": "google/gemini-4-carbon",
                "canonical_slug": "google/gemini-4-carbon-20261101",
                "name": "Google: Gemini 4 Carbon",
                "pricing": {"prompt": "0.000002", "completion": "0.000010"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 60.1}},
            },
            {
                "id": "liquid/lfm-3-1.7b:free",
                "canonical_slug": "liquid/lfm-3-1.7b-20261106",
                "name": "Liquid: LFM 3 (free)",
                "pricing": {"prompt": "0", "completion": "0"},
                "benchmarks": {"artificial_analysis": {"intelligence_index": 12.0}},
            },
        ]
    }
    benchmarks_payload = {
        "data": {
            "aaData": {"indexes": {"intelligence_index": []}},
            "costPerRequest": {
                "openai/gpt-6.2-sol-20261101": 2.318,
                "google/gemini-4-carbon-20261101": 5.426,
                "liquid/lfm-3-1.7b-20261106": 0.0325,
            },
        }
    }
    extracted = model_tiers.extract_openrouter_models(
        or_payload,
        model_tiers.DEFAULT_WEIGHTS,
        find_payload=None,
        benchmarks_payload=benchmarks_payload,
    )
    assert extracted["pricing"]["cost_basis"] == "openrouter_requests"
    by_id = {m["id"]: m for m in extracted["models"]}
    assert by_id["openai/gpt-6.2-sol"]["usd_per_100_requests"] == 2.318
    assert by_id["google/gemini-4-carbon"]["usd_per_100_requests"] == 5.426
    assert by_id["liquid/lfm-3-1.7b:free"]["usd_per_100_requests"] == 0.0
    assert by_id["liquid/lfm-3-1.7b:free"]["openrouter_usd_per_100_requests"] == 0.0


@pytest.mark.asyncio
async def test_legacy_v1_snapshot_is_stale_but_serves_cleanly(client):
    now = 1_796_000_000.0
    legacy = {
        "version": 1,
        "fetched_at": now,
        "models": [
            {
                "id": "openai/gpt-6.2-sol",
                "canonical_slug": "openai/gpt-6.2-sol",
                "name": "GPT-6.2 Sol",
                "provider": "openai",
                "intelligence_index": 57.3,
                "input_usd_per_million": 2.0,
                "output_usd_per_million": 10.0,
                "cache_read_usd_per_million": None,
                "cache_write_usd_per_million": None,
                "composite_usd_per_million": 2.8,
                "is_free": False,
            }
        ],
    }
    assert model_tiers.snapshot_is_stale(legacy, now=now + 60) is True
    rendered = await model_tiers.view(
        catalog_models=[{"id": "copilot/gpt-6.2-sol", "integration": "copilot"}],
        snapshot=legacy,
    )
    assert rendered["ready"] is True
    assert rendered["stale"] is True
    assert rendered["models"][0]["usd_per_100_requests"] == 2.8
    assert rendered["providers"]["copilot"]["tiers"]["genius"]["primary"]["usd_per_100_requests"] == 2.8


def test_agent_profile_accepts_tier_selection(client, monkeypatch):
    async def fake_payload(url: str) -> dict[str, Any]:
        return _sample_openrouter_payload()

    monkeypatch.setattr(model_tiers.model_catalog, "payload", fake_payload)
    client.post("/api/model-tiers/refresh")

    created = client.post(
        "/api/agents",
        json={
            "name": "Tiered Agent",
            "description": "Uses Smart tier",
            "config": {"model": "tier:copilot:smart"},
        },
    )
    assert created.status_code == 201
    assert created.json()["config"]["model"] == "tier:copilot:smart"
    assert created.json()["resolved"]["model"] == "tier:copilot:smart"


def test_model_tier_failover_settings_api(client, monkeypatch):
    async def fake_payload(url: str) -> dict[str, Any]:
        return _sample_openrouter_payload()

    monkeypatch.setattr(model_tiers.model_catalog, "payload", fake_payload)
    client.post("/api/model-tiers/refresh")

    initial = client.get("/api/model-tiers").json()
    assert initial["failover"] == {"sticky_enabled": True, "sticky_minutes": 60}

    updated = client.put(
        "/api/model-tiers/settings",
        json={"failover": {"sticky_enabled": False, "sticky_minutes": 30}},
    )
    assert updated.status_code == 200
    assert updated.json()["failover"] == {"sticky_enabled": False, "sticky_minutes": 30}
    settings_payload = client.get("/api/settings").json()["settings"]
    assert settings_payload["model_failover_sticky_enabled"] is False
    assert settings_payload["model_failover_sticky_minutes"] == 30

    bad_minutes = client.put("/api/model-tiers/settings", json={"failover": {"sticky_minutes": 0}})
    assert bad_minutes.status_code == 422
    bad_enabled = client.put("/api/model-tiers/settings", json={"failover": {"sticky_enabled": "no"}})
    assert bad_enabled.status_code == 422
    assert client.put("/api/model-tiers/settings", json={}).status_code == 422


def _sample_copilot_catalog() -> list[dict[str, Any]]:
    return [
        {
            "id": "copilot/gpt-6.1-terra",
            "name": "OpenAI: GPT-6.1 Terra",
            "provider": "openai",
            "integration": "copilot",
            "api": "openai-responses",
            "supports_images": True,
            "context_length": 400_000,
        },
        {
            "id": "copilot/gemini-4-carbon",
            "name": "Google: Gemini 4 Carbon",
            "provider": "google",
            "integration": "copilot",
            "api": "openai-completions",
            "supports_images": True,
            "context_length": 1_000_000,
        },
        {
            "id": "copilot/gpt-6.2-sol",
            "name": "OpenAI: GPT-6.2 Sol",
            "provider": "openai",
            "integration": "copilot",
            "api": "openai-responses",
            "supports_images": True,
            "context_length": 400_000,
        },
        {
            "id": "copilot/claude-sonnet-5.5",
            "name": "Anthropic: Claude Sonnet 5.5",
            "provider": "anthropic",
            "integration": "copilot",
            "api": "openai-completions",
            "supports_images": True,
            "context_length": 1_000_000,
        },
    ]


def test_sticky_failover_resumes_from_working_model_until_window_expires(client, monkeypatch):
    import json
    import time

    from nautionette_backend import conversations
    from nautionette_backend.db import db

    async def fake_payload(url: str) -> dict[str, Any]:
        if url == model_tiers.OPENROUTER_BENCHMARKS_URL:
            return _rankings(
                *[
                    {"openrouter_slug": model, "permaslug": model, "score": score, "aa_name": "Test (Max)"}
                    for model, score in [
                        ("openai/gpt-6.1-terra", 51.4),
                        ("google/gemini-4-carbon", 60.1),
                        ("openai/gpt-6.2-sol", 57.3),
                        ("anthropic/claude-sonnet-5.5", 54.7),
                    ]
                ]
            )
        return _sample_openrouter_payload()

    async def fake_catalog_models() -> list[dict[str, Any]]:
        return [
            {**model, "supports_reasoning": True, "reasoning_efforts": ["low", "max"]}
            for model in _sample_copilot_catalog()
        ]

    monkeypatch.setattr(model_tiers.model_catalog, "payload", fake_payload)
    monkeypatch.setattr(model_tiers, "_load_catalog_models", fake_catalog_models)
    client.post("/api/model-tiers/refresh")

    chat = client.post("/api/chats", json={"title": "Sticky", "model": "tier:copilot:smart"}).json()
    chat_id = chat["id"]

    # Determine the normal Smart chain for copilot from the refreshed snapshot.
    tier_info = client.get("/api/model-tiers").json()["providers"]["copilot"]["tiers"]["smart"]
    chain = [m["id"] for m in tier_info["models"]]
    assert len(chain) >= 3
    primary, second, third = chain[0], chain[1], chain[2]

    captured_jobs: list[dict[str, Any]] = []
    turn_index = 0

    async def fake_stream_agent(job: dict[str, Any]):
        nonlocal turn_index
        turn_index += 1
        captured_jobs.append(dict(job))
        if turn_index == 1:
            # First turn fails over from primary -> second -> third and succeeds on third.
            yield {
                "type": "recovery",
                "attempt": 1,
                "max_attempts": 3,
                "reason": "temporary model service failure",
                "detail": "503 Service Unavailable",
                "fallback_model": second,
                "message": f"Automatic fallback 1/3 to {second}",
            }
            yield {
                "type": "recovery",
                "attempt": 2,
                "max_attempts": 3,
                "reason": "temporary model service failure",
                "fallback_model": third,
                "message": f"Automatic fallback 2/3 to {third}",
            }
        yield {"type": "delta", "text": f"Answer {turn_index}"}
        yield {"type": "result", "ok": True, "text": f"Answer {turn_index}"}

    monkeypatch.setattr(conversations, "stream_agent", fake_stream_agent)

    # Turn 1: starts from primary, fails over to third.
    r1 = client.post(f"/api/chats/{chat_id}/messages", json={"text": "Turn 1"})
    assert r1.status_code == 200
    assert captured_jobs[0]["model"] == primary
    assert captured_jobs[0]["reasoning_effort"] == "max"
    assert captured_jobs[0]["model_reasoning"]["tier_auto"] is True
    assert [fb["id"] for fb in captured_jobs[0]["model_fallbacks"]] == chain[1:]
    assert all("tier_auto" not in fb["reasoning"] for fb in captured_jobs[0]["model_fallbacks"])
    saved = client.get(f"/api/chats/{chat_id}").json()["messages"][-1]
    recovery_steps = [s for s in saved["meta"]["steps"] if s.get("kind") == "recovery"]
    assert recovery_steps[0]["detail"] == "503 Service Unavailable"

    # Turn 2 (immediately after): starts from working model `third` with rotated fallbacks.
    r2 = client.post(f"/api/chats/{chat_id}/messages", json={"text": "Turn 2"})
    assert r2.status_code == 200
    assert captured_jobs[1]["model"] == third
    assert captured_jobs[1]["reasoning_effort"] is None
    assert captured_jobs[1]["model_tier"]["sticky_failover"] is True
    queued_job = captured_jobs[0].copy()
    assert model_tiers.apply_sticky_failover_to_job(chat_id, queued_job) is True
    assert queued_job["reasoning_effort"] is None
    assert queued_job["model"] == third
    assert queued_job["model_fallbacks"][-2]["id"] == primary
    assert "tier_auto" not in queued_job["model_fallbacks"][-2]["reasoning"]
    assert captured_jobs[1]["model_tier"]["tier_primary_model"] == primary
    expected_rotated = [*chain[3:], primary, second]
    assert [fb["id"] for fb in captured_jobs[1]["model_fallbacks"]] == expected_rotated

    # Turn 3 (still within window, even though Turn 2 had no recovery event): stays on `third`.
    r3 = client.post(f"/api/chats/{chat_id}/messages", json={"text": "Turn 3"})
    assert r3.status_code == 200
    assert captured_jobs[2]["model"] == third

    # Disable sticky failover in settings -> Turn 4 resets to primary even though last reply is fresh.
    assert client.put("/api/settings", json={"model_failover_sticky_enabled": False}).status_code == 200
    r4 = client.post(f"/api/chats/{chat_id}/messages", json={"text": "Turn 4"})
    assert r4.status_code == 200
    assert captured_jobs[3]["model"] == primary

    # Re-enable sticky failover with a 10-minute window and backdate the last assistant message by 11 minutes.
    assert (
        client.put(
            "/api/settings",
            json={"model_failover_sticky_enabled": True, "model_failover_sticky_minutes": 10},
        ).status_code
        == 200
    )
    last_msg = db.one(
        "SELECT id, meta FROM messages WHERE chat_id = ? AND role = 'assistant' "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (chat_id,),
    )
    assert last_msg is not None
    # Simulate a recent failover message that is 11 minutes old (> 10 min window).
    stale_meta = json.loads(last_msg["meta"])
    stale_meta["model_tier"] = {
        "selection": "tier:copilot:smart",
        "model": third,
        "tier_primary_model": primary,
        "failed_over": True,
    }
    db.execute(
        "UPDATE messages SET created_at = ? WHERE chat_id = ? AND role = 'assistant'",
        (time.time() - 11 * 60, chat_id),
    )
    db.execute(
        "UPDATE messages SET meta = ? WHERE id = ?",
        (json.dumps(stale_meta), last_msg["id"]),
    )
    r5 = client.post(f"/api/chats/{chat_id}/messages", json={"text": "Turn 5"})
    assert r5.status_code == 200
    assert captured_jobs[4]["model"] == primary
    assert captured_jobs[4]["reasoning_effort"] == "max"

    # A saved override still wins over the benchmark recommendation.
    db.update_chat(chat_id, {"reasoning_effort": "low"})
    assert client.post(f"/api/chats/{chat_id}/messages", json={"text": "Turn 6"}).is_success
    assert captured_jobs[5]["reasoning_effort"] == "low"
    assert "tier_auto" not in captured_jobs[5]["model_reasoning"]


def test_sticky_failover_skips_errored_message_and_updates_queued_job(client, monkeypatch):
    import json
    import time

    from nautionette_backend.db import db

    async def fake_payload(url: str) -> dict[str, Any]:
        return _sample_openrouter_payload()

    async def fake_catalog_models() -> list[dict[str, Any]]:
        return _sample_copilot_catalog()

    monkeypatch.setattr(model_tiers.model_catalog, "payload", fake_payload)
    monkeypatch.setattr(model_tiers, "_load_catalog_models", fake_catalog_models)
    client.post("/api/model-tiers/refresh")

    chat = client.post("/api/chats", json={"title": "Queued", "model": "tier:copilot:smart"}).json()
    chat_id = chat["id"]
    tier_info = client.get("/api/model-tiers").json()["providers"]["copilot"]["tiers"]["smart"]
    chain = [m["id"] for m in tier_info["models"]]
    primary, second = chain[0], chain[1]

    # An errored assistant message must not trigger sticky failover.
    db.execute(
        "INSERT INTO messages (id, chat_id, role, content, meta, created_at) VALUES (?,?,?,?,?,?)",
        (
            "msg-err",
            chat_id,
            "assistant",
            "Failed",
            json.dumps(
                {
                    "error": "Upstream failed",
                    "model_tier": {
                        "selection": "tier:copilot:smart",
                        "model": second,
                        "tier_primary_model": primary,
                        "failed_over": True,
                    },
                }
            ),
            time.time(),
        ),
    )
    assert model_tiers.sticky_failover_model(chat_id, "tier:copilot:smart") is None

    # A clean assistant message after failover updates a queued job in place.
    db.execute(
        "INSERT INTO messages (id, chat_id, role, content, meta, created_at) VALUES (?,?,?,?,?,?)",
        (
            "msg-ok",
            chat_id,
            "assistant",
            "Worked",
            json.dumps(
                {
                    "error": None,
                    "model_tier": {
                        "selection": "tier:copilot:smart",
                        "model": second,
                        "tier_primary_model": primary,
                        "failed_over": True,
                    },
                }
            ),
            time.time() + 1,
        ),
    )
    queued_job = {
        "model": primary,
        "model_api": "openai-completions",
        "supports_images": True,
        "model_limits": {"context_window": 128000},
        "model_reasoning": {"supported": True, "efforts": ["low", "high"], "format": "openai"},
        "reasoning_effort": "high",
        "attachments": [],
        "model_tier": {
            "selection": "tier:copilot:smart",
            "primary_model": primary,
            "tier_primary_model": primary,
            "sticky_failover": False,
        },
        "model_fallbacks": [
            {
                "id": second,
                "name": second,
                "api": "openai-responses",
                "supports_images": False,
                "limits": {"context_window": 200000},
                "reasoning": {"supported": False, "efforts": [], "format": "openai"},
            }
        ],
    }
    assert model_tiers.apply_sticky_failover_to_job(chat_id, queued_job) is True
    assert queued_job["model"] == second
    assert queued_job["model_api"] == "openai-responses"
    assert queued_job["reasoning_effort"] is None
    assert [fb["id"] for fb in queued_job["model_fallbacks"]] == [primary]
    assert queued_job["model_tier"]["sticky_failover"] is True

    # Image attachment skips a text-only sticky fallback model.
    image_job = {
        "model": primary,
        "model_api": "openai-completions",
        "supports_images": True,
        "model_limits": {},
        "model_reasoning": {},
        "reasoning_effort": None,
        "attachments": [{"mime_type": "image/png"}],
        "model_tier": {"selection": "tier:copilot:smart", "primary_model": primary},
        "model_fallbacks": [{"id": second, "supports_images": False}],
    }
    assert model_tiers.apply_sticky_failover_to_job(chat_id, image_job) is False
    assert image_job["model"] == primary


def test_model_health_tracks_consecutive_failures_and_resets_on_success(client):
    from nautionette_backend import model_health

    m1 = "copilot/adaptive-a"
    m2 = "copilot/adaptive-b"
    assert model_health.consecutive_failures(m1) == 0
    assert model_health.is_degraded(m1) is False
    assert model_health.fast_fail_models([m1, m2]) == []

    assert model_health.record_failure(m1, reason="temporary model service failure") == 1
    assert model_health.record_failure(m1, reason="temporary model service failure") == 2
    assert model_health.is_degraded(m1) is False

    assert model_health.record_failure(m1, reason="model rate limit") == 3
    assert model_health.is_degraded(m1) is True
    assert model_health.fast_fail_models([m1, m2]) == [m1]
    degraded = model_health.list_degraded()
    assert len(degraded) == 1
    assert degraded[0]["model"] == m1
    assert degraded[0]["consecutive_failures"] == 3
    assert degraded[0]["last_reason"] == "model rate limit"

    # Without fallbacks, adaptive fast-fail is not attached to the job.
    standalone_job: dict[str, Any] = {"model": m1}
    assert model_health.apply_adaptive_fallback_to_job(standalone_job) == []
    assert "fast_fail_models" not in standalone_job

    # With fallbacks, degraded models are attached.
    tier_job: dict[str, Any] = {"model": m1, "model_fallbacks": [{"id": m2}]}
    assert model_health.apply_adaptive_fallback_to_job(tier_job) == [m1]
    assert tier_job["fast_fail_models"] == [m1]

    # A single successful call resets the model's failure counter.
    model_health.record_success(m1)
    assert model_health.consecutive_failures(m1) == 0
    assert model_health.is_degraded(m1) is False
    assert model_health.fast_fail_models([m1, m2]) == []
    assert model_health.apply_adaptive_fallback_to_job(tier_job) == []
    assert "fast_fail_models" not in tier_job


def test_cross_chat_adaptive_fallback_and_recovery_reset(client, monkeypatch):
    from nautionette_backend import conversations, model_health, model_tiers

    async def fake_payload(url: str) -> dict[str, Any]:
        return _sample_openrouter_payload()

    async def fake_catalog_models() -> list[dict[str, Any]]:
        return _sample_copilot_catalog()

    monkeypatch.setattr(model_tiers.model_catalog, "payload", fake_payload)
    monkeypatch.setattr(model_tiers, "_load_catalog_models", fake_catalog_models)
    assert client.post("/api/model-tiers/refresh").status_code == 200

    tier_info = client.get("/api/model-tiers").json()["providers"]["copilot"]["tiers"]["smart"]
    chain = [m["id"] for m in tier_info["models"]]
    assert len(chain) >= 3
    primary, second = chain[0], chain[1]

    captured_jobs: list[dict[str, Any]] = []
    call_index = 0

    async def fake_stream_agent(job: dict[str, Any]):
        nonlocal call_index
        call_index += 1
        captured_jobs.append(dict(job))
        if call_index == 1:
            # Chat 1: primary fails initial attempt + 3 retries, then falls back to second.
            for _ in range(4):
                yield {
                    "type": "model_outcome",
                    "model": primary,
                    "ok": False,
                    "reason": "temporary model service failure",
                }
            yield {
                "type": "recovery",
                "attempt": 1,
                "max_attempts": 2,
                "reason": "temporary model service failure",
                "fallback_model": second,
                "message": f"Automatic fallback 1/2 to {second}",
            }
            yield {"type": "model_outcome", "model": second, "ok": True}
        elif call_index == 2:
            # Chat 2: probes primary once, primary is still failing, falls back to second.
            yield {
                "type": "model_outcome",
                "model": primary,
                "ok": False,
                "reason": "temporary model service failure",
            }
            yield {
                "type": "recovery",
                "attempt": 1,
                "max_attempts": 2,
                "reason": "temporary model service failure",
                "fallback_model": second,
                "message": f"Automatic fallback 1/2 to {second}",
            }
            yield {"type": "model_outcome", "model": second, "ok": True}
        elif call_index == 3:
            # Chat 3: probes primary once, primary succeeds -> table resets!
            yield {"type": "model_outcome", "model": primary, "ok": True}
        else:
            # Chat 4: primary is healthy again.
            yield {"type": "model_outcome", "model": primary, "ok": True}
        yield {"type": "delta", "text": f"Reply {call_index}"}
        yield {"type": "result", "ok": True, "text": f"Reply {call_index}"}

    monkeypatch.setattr(conversations, "stream_agent", fake_stream_agent)

    # Chat 1: primary is healthy initially, fails 4 times and falls back.
    c1 = client.post("/api/chats", json={"title": "Adaptive 1", "model": "tier:copilot:smart"}).json()["id"]
    assert client.post(f"/api/chats/{c1}/messages", json={"text": "First chat"}).status_code == 200
    assert "fast_fail_models" not in captured_jobs[0]
    assert model_health.consecutive_failures(primary) == 4
    assert model_health.consecutive_failures(second) == 0

    # Chat 2 (a separate chat!): knows primary already failed -> fast_fail_models includes primary.
    c2 = client.post("/api/chats", json={"title": "Adaptive 2", "model": "tier:copilot:smart"}).json()["id"]
    assert client.post(f"/api/chats/{c2}/messages", json={"text": "Second chat"}).status_code == 200
    assert captured_jobs[1]["model"] == primary
    assert captured_jobs[1].get("fast_fail_models") == [primary]
    assert model_health.consecutive_failures(primary) == 5

    # Chat 3 (a separate chat!): still probes primary once; this time primary succeeds and resets.
    c3 = client.post("/api/chats", json={"title": "Adaptive 3", "model": "tier:copilot:smart"}).json()["id"]
    assert client.post(f"/api/chats/{c3}/messages", json={"text": "Third chat"}).status_code == 200
    assert captured_jobs[2].get("fast_fail_models") == [primary]
    assert model_health.consecutive_failures(primary) == 0

    # Chat 4: primary is healthy again -> no fast_fail_models, gets full normal retry budget.
    c4 = client.post("/api/chats", json={"title": "Adaptive 4", "model": "tier:copilot:smart"}).json()["id"]
    assert client.post(f"/api/chats/{c4}/messages", json={"text": "Fourth chat"}).status_code == 200
    assert "fast_fail_models" not in captured_jobs[3]
