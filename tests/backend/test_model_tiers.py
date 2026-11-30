"""Tests for OpenRouter benchmark clustering, per-provider Pareto mapping, and tier resolution."""

from __future__ import annotations

from typing import Any

import pytest
from nautionette_backend import model_tiers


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
    assert [m["id"] for m in ordered] == ["a", "b", "c", "d"]
    assert ordered[0]["pareto_frontier"] is True
    assert ordered[1]["pareto_frontier"] is True
    assert ordered[2]["pareto_frontier"] is False
    assert ordered[2]["pareto_layer"] == 2
    assert ordered[3]["pareto_frontier"] is False


def test_per_provider_mapping_does_not_recluster_cheap_provider():
    extracted = model_tiers.extract_openrouter_models(
        _sample_openrouter_payload(), model_tiers.DEFAULT_WEIGHTS
    )
    tagged, clusters, _ = model_tiers.cluster_models(extracted["models"])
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
    assert groq["tiers"]["cheap"]["primary"]["id"] == "groq/gemma-4-26b-a4b-it"
    assert [m["id"] for m in groq["tiers"]["cheap"]["fallbacks"]] == ["groq/gpt-oss-120b"]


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
    # Primary is highest intelligence on the Pareto frontier in Smart tier (Gemini 4 Carbon = 60.1)
    assert resolved["primary_model"] == "copilot/gemini-4-carbon"
    # All fallbacks come from the same provider (copilot)
    fallback_ids = [fb["id"] for fb in resolved["fallbacks"]]
    assert all(fid.startswith("copilot/") for fid in fallback_ids)
    # GPT-6.1 Terra is on the Pareto frontier (cheaper than Carbon), so it comes before dominated Sol/Sonnet
    assert fallback_ids[0] == "copilot/gpt-6.1-terra"
    assert set(fallback_ids) == {"copilot/gpt-6.1-terra", "copilot/gpt-6.2-sol", "copilot/claude-sonnet-5.5"}

    # Snapshot staleness check respects 24h interval
    snap = model_tiers.stored_snapshot()
    assert snap is not None
    assert model_tiers.snapshot_is_stale(snap, now=snap["fetched_at"] + 3600) is False
    assert model_tiers.snapshot_is_stale(snap, now=snap["fetched_at"] + 86_401) is True


def test_model_tiers_api_endpoints(client, monkeypatch):
    async def fake_payload(url: str) -> dict[str, Any]:
        assert url == model_tiers.OPENROUTER_MODELS_URL
        return _sample_openrouter_payload()

    monkeypatch.setattr(model_tiers.model_catalog, "payload", fake_payload)

    res = client.get("/api/model-tiers")
    assert res.status_code == 200
    assert res.json()["ready"] is False

    refreshed = client.post("/api/model-tiers/refresh")
    assert refreshed.status_code == 200
    body = refreshed.json()
    assert body["ready"] is True
    assert body["stats"]["excluded_batch"] == 1
    assert len(body["clusters"]) == 4

    # Subsequent GET returns persisted snapshot
    again = client.get("/api/model-tiers")
    assert again.status_code == 200
    assert again.json()["ready"] is True
    assert again.json()["fetched_at"] == body["fetched_at"]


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
