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

    result = await model_tiers.refresh(
        catalog_models=catalog_models,
        openrouter_payload=_sample_openrouter_payload(),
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
