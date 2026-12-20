"""What a chat can be pointed at: models, tools and where each one is served from."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi import HTTPException
from nautionette_backend import catalog, main, runtime

OPENAI_ROUTE = {
    "id": "nautionette-integration-openai",
    "name": "openai/*",
    "provider": "openAI",
    "transformation": {"model": 'llmRequest.model.stripPrefix("openai/")'},
}


@pytest.fixture
def stocked(backend):
    """One configured integration serving two models, plus one MCP server."""
    backend.gateway.resources["llm.model"] = {OPENAI_ROUTE["id"]: OPENAI_ROUTE}
    backend.gateway.provider_payloads["openai"] = {
        "data": [
            {"id": "gpt-4o", "name": "GPT-4o"},
            {"id": "gpt-4o-mini", "name": "GPT-4o mini"},
        ]
    }
    backend.gateway.resources["mcp.target"] = {
        "linear": {"name": "linear", "mcp": {"host": "https://mcp.linear.test/mcp"}}
    }
    backend.gateway.tools = {"": [{"name": "linear_search", "description": "Find an issue"}]}
    backend.db.set_setting("model_integration:openai", {"api_key": ""})
    return backend


def test_models_are_labelled_with_the_integration_that_serves_them(client, stocked):
    payload = client.get("/api/catalog").json()
    assert payload["model_discovery_complete"] is True
    models = payload["models"]
    assert [model["id"] for model in models] == ["openai/gpt-4o", "openai/gpt-4o-mini"]
    assert {model["gateway"] for model in models} == {"OpenAI"}
    assert {model["integration"] for model in models} == {"openai"}
    assert models[0]["name"] == "GPT-4o"


def test_a_model_the_gateway_lists_but_nobody_claims_is_still_offered(client, stocked):
    stocked.gateway.served_models = [{"id": "local/llama"}]
    models = {model["id"]: model for model in client.get("/api/catalog").json()["models"]}
    assert models["local/llama"]["gateway"] == "gateway"
    assert models["local/llama"]["integration"] is None
    assert models["local/llama"]["provider"] == "local"


def test_an_always_latest_alias_is_marked_not_treated_as_a_vendor(client, stocked):
    stocked.gateway.served_models = [{"id": "~openai/gpt-4o"}]
    models = {model["id"]: model for model in client.get("/api/catalog").json()["models"]}
    assert models["~openai/gpt-4o"]["alias"] is True
    assert models["openai/gpt-4o"]["alias"] is False


def test_tools_are_attributed_to_the_server_that_federated_them(client, stocked):
    payload = client.get("/api/catalog").json()
    assert payload["tools"][0] == {
        "name": "linear_search",
        "description": "Find an issue",
        "server": "linear",
    }
    assert {tool["name"] for tool in payload["tools"] if tool["server"] == "Agents"} == {
        "list_subagents",
        "call_subagent",
        "wait_for_subagent",
    }
    assert payload["tool_servers"] == [
        {"name": "linear", "host": "https://mcp.linear.test/mcp", "count": 1},
        {"name": "Agents", "host": "", "count": 3},
    ]


def test_gateway_attribution_beats_an_overlapping_prefix(client, stocked):
    stocked.gateway.resources["mcp.target"]["linear_ops"] = {
        "name": "linear_ops",
        "mcp": {"host": "https://mcp.ops.test/mcp"},
    }
    stocked.gateway.tools = {"": [{"name": "linear_ops_search", "server": "linear_ops"}]}
    tool = client.get("/api/catalog").json()["tools"][0]
    assert tool["server"] == "linear_ops"


async def test_catalog_mcp_is_compact_without_changing_browser_catalog(stocked, monkeypatch):
    asset = "data:image/webp;base64," + "A" * 10000
    schema = {"type": "object", "description": "schema detail " * 1000}
    snapshot = {
        "agent_sets": [{"name": "default", "ready": True}],
        "models": [{"id": "some-model", "api": "openai-responses", "max_output_tokens": 32768}],
        "model_tiers": [{"id": "tier:test", "primary_model": "some-model", "fallback_models": ["backup"]}],
        "agents": [{"id": "one", "name": "Writer", "image": asset, "config": {"system_prompt": "persona"}}],
        "tools": [{"name": "linear_search", "server": "linear", "inputSchema": schema}],
        "tool_servers": [{"name": "linear", "host": "https://mcp.linear.test/mcp", "count": 1}],
    }

    async def build(refresh=False):
        return snapshot

    monkeypatch.setattr(catalog, "build", build)
    compact = json.loads((await main.backend_mcp.call("catalog", {})).content[0].text)
    full = json.loads((await main.backend_mcp.call("catalog", {"compact": False})).content[0].text)
    assert compact["agents"] == [{"id": "one", "name": "Writer"}]
    assert compact["tools"] == [{"name": "linear_search", "server": "linear"}]
    assert compact["models"][0]["api"] == "openai-responses"
    assert compact["models"][0]["max_output_tokens"] == 32768
    assert compact["model_tiers"][0]["fallback_models"] == ["backup"]
    assert full["agents"][0]["image"] == asset
    assert full["tools"][0]["inputSchema"] == schema
    assert len(json.dumps(compact)) < len(json.dumps(full)) / 10


def test_a_single_http_target_owns_unprefixed_tools_without_unauthenticated_probe(client, stocked):
    stocked.gateway.tools = {"": [{"name": "search", "description": ""}]}
    payload = client.get("/api/catalog").json()
    assert payload["tools"][0]["server"] == "linear"


def test_a_tool_nobody_owns_lands_in_other(client, stocked):
    stocked.gateway.resources["mcp.target"]["second"] = {
        "name": "second",
        "mcp": {"host": "https://mcp.second.test/mcp"},
    }
    stocked.gateway.tools = {
        "": [{"name": "search", "description": ""}],
        "https://mcp.linear.test/mcp": [],
        "https://mcp.second.test/mcp": [],
    }
    payload = client.get("/api/catalog").json()
    assert payload["tools"][0]["server"] == "other"
    assert {server["name"] for server in payload["tool_servers"]} == {"linear", "second", "other", "Agents"}


def test_the_catalog_is_cached_and_refresh_bypasses_it(client, stocked):
    assert len(client.get("/api/catalog").json()["models"]) == 2
    stocked.gateway.provider_payloads["openai"]["data"].append({"id": "o3", "name": "o3"})
    assert len(client.get("/api/catalog").json()["models"]) == 2
    assert len(client.get("/api/catalog", params={"refresh": "true"}).json()["models"]) == 3


@pytest.mark.asyncio
async def test_expired_catalog_serves_cached_value_and_coalesces_refreshes(db, monkeypatch):
    entered, finish = asyncio.Event(), asyncio.Event()
    calls = 0

    async def discover(_generation, *, strict):
        nonlocal calls
        assert strict
        calls += 1
        entered.set()
        await finish.wait()
        return {"tools": ["new"]}

    monkeypatch.setattr(catalog, "_discover", discover)
    previous = {"tools": ["old"]}
    monkeypatch.setattr(runtime, "_catalog_cache", (time.monotonic() - runtime.CATALOG_TTL, previous))

    assert await asyncio.gather(*(catalog.build() for _ in range(5))) == [previous] * 5
    await asyncio.wait_for(entered.wait(), 1)
    live = asyncio.create_task(catalog.build(refresh=True))
    await asyncio.sleep(0)
    assert not live.done()
    finish.set()
    assert await live == {"tools": ["new"]}
    assert await catalog.build() == {"tools": ["new"]}
    assert calls == 1


@pytest.mark.asyncio
async def test_catalog_invalidation_fences_inflight_results(db, monkeypatch):
    entered, finish = asyncio.Event(), asyncio.Event()
    generation = runtime.catalog_snapshot()[0]

    async def discover(started, *, strict):
        if started == generation:
            entered.set()
            await finish.wait()
            return {"tools": ["removed-tool"]}
        return {"tools": []}

    monkeypatch.setattr(catalog, "_discover", discover)
    first = asyncio.create_task(catalog.build())
    second = asyncio.create_task(catalog.build(refresh=True))
    await asyncio.wait_for(entered.wait(), 1)
    runtime.forget_catalog()
    assert await catalog.build() == {"tools": []}
    finish.set()
    assert await asyncio.gather(first, second) == [{"tools": []}, {"tools": []}]
    assert await catalog.build() == {"tools": []}


@pytest.mark.asyncio
async def test_failed_catalog_refresh_keeps_snapshot_and_backs_off(db, monkeypatch):
    async def unavailable(_generation, *, strict):
        assert strict
        raise RuntimeError("gateway unreachable")

    monkeypatch.setattr(catalog, "_discover", unavailable)
    previous = {"tools": ["known-tool"]}
    monkeypatch.setattr(runtime, "_catalog_cache", (time.monotonic() - runtime.CATALOG_TTL, previous))
    assert await catalog.build() == previous
    attempt = catalog._refresh[1]
    assert await attempt is None
    assert await catalog.build() == previous
    assert catalog._refresh[1] is attempt
    with pytest.raises(HTTPException) as exc:
        await catalog.build(refresh=True)
    assert exc.value.status_code == 503
    assert await catalog.build() == previous


def test_a_gateway_that_cannot_be_reached_yields_an_incomplete_picker(client, stocked, live, monkeypatch):
    async def refuse(*_args, **_kwargs):
        raise RuntimeError("gateway is down")

    monkeypatch.setattr(live.gateway, "config", refuse)
    monkeypatch.setattr(live.gateway, "models", refuse)
    payload = client.get("/api/catalog").json()
    assert payload["models"] == []
    assert payload["model_discovery_complete"] is False
    assert payload["agent_sets"] == [{"name": "default", "image": "pi-agent:test", "ready": True}]


def test_empty_model_catalog_distinguishes_provider_failure(client, stocked, monkeypatch):
    async def refuse(_instance):
        raise RuntimeError("provider is down")

    monkeypatch.setattr(catalog, "discover_models", refuse)
    payload = client.get("/api/catalog").json()
    assert payload["models"] == []
    assert payload["model_discovery_complete"] is False

    stocked.gateway.resources["llm.model"].clear()
    payload = client.get("/api/catalog", params={"refresh": "true"}).json()
    assert payload["models"] == []
    assert payload["model_discovery_complete"] is True


def test_the_context_block_tells_a_client_how_to_do_the_same_arithmetic(client, stocked):
    context = client.get("/api/catalog").json()["context"]
    assert context == {
        "chars_per_token": runtime.CHARS_PER_TOKEN,
        "history_share": runtime.HISTORY_SHARE,
        "override": 0,
        "fallback": runtime.DEFAULT_HISTORY_CHARS,
    }


def test_building_the_catalog_records_each_model_window(client, backend):
    # Only a provider whose declaration says where the window lives can publish one.
    backend.model_catalog.payloads["https://openrouter.ai/api/v1/models"] = {
        "data": [{"id": "meta/llama", "name": "Llama", "context_length": 128_000}]
    }
    client.put("/api/model-integrations/openrouter", json={"api_key": "sk-or"})
    client.get("/api/catalog", params={"refresh": "true"})
    assert runtime.model_windows == {"meta/llama": 128_000}


def test_copilot_catalog_reports_selected_api_and_effective_vision(client, backend):
    backend.gateway.resources["llm.model"] = {
        "nautionette-integration-copilot": {
            "id": "nautionette-integration-copilot",
            "name": "copilot/*",
            "provider": "copilot",
        }
    }
    backend.db.set_setting("model_integration:copilot", {})
    backend.gateway.provider_payloads["copilot"] = {
        "data": [
            {
                "id": "claude",
                "supported_endpoints": ["/chat/completions"],
                "capabilities": {"supports": {"vision": True}},
            },
            {
                "id": "blocked",
                "supported_endpoints": ["/v1/messages"],
                "capabilities": {"supports": {"vision": True}},
            },
            {"id": "unknown", "capabilities": {"supports": {"vision": True}}},
        ]
    }
    for item in backend.gateway.provider_payloads["copilot"]["data"]:
        item["capabilities"]["type"] = "chat"
    models = {m["id"]: m for m in client.get("/api/catalog").json()["models"]}
    assert models["copilot/claude"]["api"] == "openai-completions"
    assert models["copilot/claude"]["api_source"] == "advertised"
    assert models["copilot/claude"]["supports_images"] is True
    assert models["copilot/blocked"]["supports_images"] is False
    assert "API route" in models["copilot/blocked"]["image_support_reason"]
    assert models["copilot/unknown"]["supports_images"] is None


def test_image_capabilities_are_from_the_winning_integration_only(client, stocked):
    stocked.gateway.provider_payloads["openai"]["data"][0]["capabilities"] = {"vision": True}
    stocked.gateway.resources["llm.model"]["override"] = {
        "id": "override",
        "name": "openai/gpt-4o",
        "provider": "other",
    }
    models = {m["id"]: m for m in client.get("/api/catalog").json()["models"]}
    assert models["openai/gpt-4o"]["gateway"] == "other"
    assert models["openai/gpt-4o"]["supports_images"] is None


async def test_cold_model_admission_never_discovers_unselected_mcp_sources(stocked, live, monkeypatch):
    calls = []
    original = live.gateway.integration_models

    async def models(instance):
        calls.append(instance)
        return await original(instance)

    async def forbidden(*_args, **_kwargs):
        pytest.fail("model capability admission must not initialize MCP sources or agent images")

    monkeypatch.setattr(live.gateway, "integration_models", models)
    monkeypatch.setattr(live.gateway, "mcp_tools", forbidden)
    monkeypatch.setattr(live.broker, "agent_sets", forbidden)
    assert (await catalog.model_info("openai/gpt-4o"))["id"] == "openai/gpt-4o"
    assert (await catalog.model_info("openai/gpt-4o-mini"))["id"] == "openai/gpt-4o-mini"
    assert calls == ["openai"]
    assert runtime.catalog_snapshot()[1] is None  # The actual tool picker still needs its own discovery.
    runtime.forget_catalog()
    await catalog.model_info("openai/gpt-4o")
    assert calls == ["openai", "openai"]


# ------------------------------------------------------------------ route choice


def _config(*patterns):
    return {"model_routes": [{"name": name, "provider": "p", "id": name} for name in patterns]}


def test_an_exact_route_beats_a_wildcard():
    winner = catalog.route_for_model("openai/gpt-4o", _config("openai/*", "openai/gpt-4o"))
    assert winner["name"] == "openai/gpt-4o"


def test_the_longest_matching_wildcard_wins():
    winner = catalog.route_for_model("openai/gpt-4o", _config("*", "openai/*"))
    assert winner["name"] == "openai/*"


def test_a_model_no_route_matches_has_none():
    assert catalog.route_for_model("anthropic/claude", _config("openai/*")) is None


def test_a_route_without_a_provider_is_not_a_route():
    config = {"model_routes": [{"name": "openai/*", "provider": ""}]}
    assert catalog.route_for_model("openai/gpt-4o", config) is None
