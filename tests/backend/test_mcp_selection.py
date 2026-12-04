"""Selection scopes startup only; credentials, authorization and ownership are unchanged."""

import httpx
import pytest
from nautionette_backend import mcp_selection as scope
from nautionette_backend.clients.agentgateway import GatewayClient


def test_headers_keep_empty_distinct_from_unrestricted_and_reject_injection():
    assert scope.target_headers(None) == {}
    assert scope.target_headers([]) == {scope.HEADER: ""}
    assert scope.target_headers(["github", "backend", "github"]) == {scope.HEADER: "backend,github"}
    for value in [
        False,
        {},
        "github",
        ["github,backend"],
        ["bad\r\nheader"],
        [None],
        [""],
        ["x" * 129],
        [str(i) * 100 for i in range(100)],
    ]:
        with pytest.raises(ValueError):
            scope.target_headers(value)


def test_only_known_owners_are_scoped_unknown_and_singleton_names_fall_back():
    targets = [{"name": "backend"}, {"name": "github"}, {"name": "brave-search"}]
    local, offline = {"call_subagent"}, {"workiq_ask": "workiq"}
    assert scope.targets_for_tools(
        ["github_read", "call_subagent", "workiq_ask"], targets, local, offline
    ) == ["github", "workiq"]
    assert scope.targets_for_tools([], targets, local, offline) == []
    assert scope.targets_for_tools(["unknown_read"], targets, local, offline) is None
    assert scope.targets_for_tools(["raw_read"], [{"name": "single"}], local, offline) is None


async def test_job_scope_is_execution_time_and_config_outage_keeps_exact_selection(
    backend, live, monkeypatch
):
    backend.gateway.resources["mcp.target"] = {
        name: {"name": name, "mcp": {"host": f"https://{name}.test/mcp"}} for name in ["backend", "github"]
    }
    assert await scope.for_run(None) is None
    assert await scope.for_run([]) == []
    assert await scope.for_run(["github_read", "list_subagents"]) == ["github"]

    async def unavailable():
        raise httpx.ConnectError("private error omitted")

    monkeypatch.setattr(live.gateway, "config", unavailable)
    assert await scope.for_run(["github_read"]) is None
    assert await scope.for_run([]) == []


async def test_known_offline_owner_stays_in_scope_for_fresh_dispatch_after_login(backend):
    backend.gateway.file_targets = [{"name": "workflows", "host": "http://workflows.test/mcp"}]
    backend.gateway.resources["mcp.target"] = {
        "backend": {"name": "backend", "mcp": {"host": "http://backend.test/mcp"}}
    }
    backend.db.execute(
        "INSERT INTO mcp_http_oauth VALUES (?,?,?,?,?,?,?)",
        ("workiq", "{}", "", "reauth_required", 0, 0, "offline"),
    )
    backend.db.execute(
        "INSERT INTO mcp_oauth_tools VALUES (?,?,?)", ("workiq_ask", "workiq", '{"name":"workiq_ask"}')
    )
    assert await scope.for_run(["workiq_ask"]) == ["workiq"]


async def test_config_resources_filters_file_owned_entries(http):
    base = "http://gateway.test"
    http[base + "/api/config/resources/mcp.target"] = lambda _: httpx.Response(
        200,
        json={
            "resources": [
                {"id": "workflows", "source": "file", "value": {"name": "workflows"}},
                {"id": "github", "source": "db", "value": {"name": "github"}},
            ]
        },
    )
    items = await GatewayClient(base).config_resources("mcp.target")
    assert [item["id"] for item in items] == ["github"]
