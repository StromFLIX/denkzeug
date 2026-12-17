"""MCP servers: the targets agentgateway federates onto one endpoint."""

from __future__ import annotations

import pytest
from nautionette_backend import mcp_servers
from nautionette_backend.config import settings

from .fakes import http_error

LINEAR = "https://mcp.linear.test/mcp"


@pytest.fixture
def reachable(backend):
    backend.gateway.tools = {"": [], LINEAR: [{"name": "search", "description": "Find an issue"}]}
    return backend


def test_a_server_from_the_gateway_config_file_cannot_be_edited(client, backend):
    backend.gateway.file_targets = [{"name": "workflows", "host": "http://workflow-mcp:8000/mcp"}]
    payload = client.get("/api/mcp-servers").json()
    assert payload["servers"] == [
        {
            "name": "workflows",
            "url": "http://workflow-mcp:8000/mcp",
            "transport": "http",
            "managed": False,
            "credential": {"mode": "none", "variable": ""},
            "tool_count": 0,
        }
    ]
    assert payload["writable"] is True


def test_adding_a_server_probes_it_before_writing_it(client, reachable):
    response = client.put("/api/mcp-servers/linear", json={"url": LINEAR})
    assert response.status_code == 200
    assert reachable.gateway.resources["mcp.target"]["linear"] == {
        "name": "linear",
        "mcp": {"host": LINEAR},
    }
    server = response.json()["servers"][0]
    assert server["managed"] is True
    assert server["tool_count"] == 0  # the federated endpoint has not picked it up yet


def test_a_token_is_stored_with_the_target(client, reachable):
    client.put("/api/mcp-servers/linear", json={"url": LINEAR, "token": "lin_api_1"})
    target = reachable.gateway.resources["mcp.target"]["linear"]
    assert target["policies"] == {
        "backendAuth": {"key": {"value": "lin_api_1"}},
    }
    server = client.get("/api/mcp-servers").json()["servers"][0]
    assert server["credential"] == {"mode": "stored", "variable": ""}


def test_a_named_variable_is_reported_as_belonging_to_the_gateway(client, reachable):
    client.put("/api/mcp-servers/linear", json={"url": LINEAR, "token": "$LINEAR_TOKEN"})
    server = client.get("/api/mcp-servers").json()["servers"][0]
    assert server["credential"] == {"mode": "environment", "variable": "LINEAR_TOKEN"}


def test_changing_the_url_does_not_need_the_token_retyped(client, reachable):
    client.put("/api/mcp-servers/linear", json={"url": LINEAR, "token": "lin_api_1"})
    reachable.gateway.tools["https://mcp.linear.test/v2/mcp"] = []
    client.put("/api/mcp-servers/linear", json={"url": "https://mcp.linear.test/v2/mcp"})
    target = reachable.gateway.resources["mcp.target"]["linear"]
    assert target["mcp"]["host"] == "https://mcp.linear.test/v2/mcp"
    assert target["policies"]["backendAuth"]["key"]["value"] == "lin_api_1"


def test_http_headers_are_probed_preserved_redacted_and_removed(client, reachable, live, monkeypatch):
    probed = []

    async def probe(target):
        probed.append(target)
        return {"ok": True, "status": None, "message": "Connected"}

    monkeypatch.setattr(mcp_servers, "probe_target", probe)
    original_tools = live.gateway.mcp_tools
    discoveries = []

    async def tools(url=None, extra=None, **kwargs):
        if url == LINEAR:
            discoveries.append(extra)
        return await original_tools(url, extra, **kwargs)

    monkeypatch.setattr(live.gateway, "mcp_tools", tools)
    connect = client.post(
        "/api/mcp-oauth/connect/linear", json={"url": LINEAR, "headers": {"X-API-Key": "custom-secret"}}
    )
    assert connect.json() == {"status": "complete"}
    assert discoveries == [{"x-api-key": "custom-secret"}]

    endpoint = "/api/mcp-servers/linear"
    resource = reachable.gateway.resources["mcp.target"]
    assert client.put(endpoint, json={"url": LINEAR, "token": "token"}).status_code == 200
    assert resource["linear"]["policies"] == {
        "backendAuth": {"key": {"value": "token"}},
        "requestHeaderModifier": {"set": {"x-api-key": "custom-secret"}},
    }
    response = client.put(endpoint, json={"url": LINEAR, "headers": {"X-Api-Key": None}})
    assert response.json()["servers"][0]["headers"] == {"x-api-key": None}
    assert "custom-secret" not in response.text
    assert client.post(endpoint + "/test").json()["ok"]
    assert probed[-1] == resource["linear"]

    changed = client.put(endpoint, json={"url": "https://other.example/mcp", "headers": {"X-Api-Key": None}})
    assert changed.status_code == 400
    assert len(probed) == 4  # Never sends the stored header to the changed origin.
    assert client.put(endpoint, json={"url": LINEAR, "headers": {}}).status_code == 200
    assert "requestHeaderModifier" not in resource["linear"]["policies"]


@pytest.mark.parametrize(
    "headers",
    [
        {"x-foo": "one", "X-FOO": "two"},
        {"Host": "elsewhere.example"},
        {"Authorization": "Bearer token"},
        {"MCP-Session-Id": "id"},
        {"X-Nautionette-Mcp-Targets": "backend"},
        {"x-foo": "bad\r\nX-injected: value"},
        {"x-foo": " invalid spacing"},
        {"x-foo": "täst"},
        {"not a header": "value"},
        {"x-foo": None},
        {f"x-test-{i}": "value" for i in range(33)},
    ],
)
def test_invalid_or_unknown_headers_are_rejected(client, reachable, headers):
    response = client.put("/api/mcp-servers/linear", json={"url": LINEAR, "headers": headers})
    assert response.status_code == 400
    assert not reachable.gateway.resources.get("mcp.target")


def test_a_server_that_cannot_answer_is_never_written(client, backend):
    response = client.put("/api/mcp-servers/linear", json={"url": LINEAR})
    assert response.status_code == 400
    assert response.json()["detail"] == "The server answered HTTP 404."
    assert backend.gateway.resources.get("mcp.target", {}) == {}


def test_a_server_asking_for_a_key_the_gateway_holds_is_not_a_verdict(client, backend, live, monkeypatch):
    async def refuse(url=None, extra=None):
        raise http_error(401, "unauthorized")

    monkeypatch.setattr(live.gateway, "mcp_tools", refuse)
    response = client.put("/api/mcp-servers/linear", json={"url": LINEAR, "token": "$LINEAR_TOKEN"})
    assert response.status_code == 200


def test_an_endpoint_that_does_not_speak_mcp_is_refused(client, backend, live, monkeypatch):
    async def not_mcp(url=None, extra=None):
        raise ValueError("the endpoint did not answer as an MCP server")

    monkeypatch.setattr(live.gateway, "mcp_tools", not_mcp)
    response = client.put("/api/mcp-servers/linear", json={"url": LINEAR})
    assert response.json()["detail"] == "That endpoint does not speak MCP."


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:9000/mcp",
        "http://localhost:9000/mcp",
        "http://agentgateway.test:4000/mcp",
        "http://[::]:9000/mcp",
    ],
)
def test_a_target_may_not_point_back_inside_the_stack(client, backend, url):
    response = client.put("/api/mcp-servers/linear", json={"url": url})
    assert response.status_code == 400
    assert backend.gateway.resources.get("mcp.target", {}) == {}


def test_a_name_the_config_file_already_uses_is_a_conflict(client, reachable):
    reachable.gateway.file_targets = [{"name": "linear", "host": "http://baseline/mcp"}]
    response = client.put("/api/mcp-servers/linear", json={"url": LINEAR})
    assert response.status_code == 409
    assert response.json()["detail"] == "linear is defined in the gateway config"


def test_a_malformed_name_or_url_is_refused(client, reachable):
    assert client.put("/api/mcp-servers/Not Valid", json={"url": LINEAR}).status_code == 400
    assert client.put("/api/mcp-servers/linear", json={"url": "ftp://x"}).status_code == 400


def test_removing_a_server_takes_its_target(client, reachable):
    client.put("/api/mcp-servers/linear", json={"url": LINEAR})
    assert client.delete("/api/mcp-servers/linear").json()["servers"] == []
    assert reachable.gateway.resources["mcp.target"] == {}


def test_removing_a_server_the_app_does_not_own_is_a_404(client, backend):
    backend.gateway.file_targets = [{"name": "workflows", "host": "http://workflow-mcp:8000/mcp"}]
    assert client.delete("/api/mcp-servers/workflows").status_code == 404
    assert client.delete("/api/mcp-servers/nothing").status_code == 404


def test_testing_a_server_reports_what_it_answered(client, reachable):
    client.put("/api/mcp-servers/linear", json={"url": LINEAR})
    assert client.post("/api/mcp-servers/linear/test").json() == {
        "ok": True,
        "status": 200,
        "message": "Answered with 1 tools.",
    }


def test_testing_an_unknown_server_is_a_404(client, backend):
    assert client.post("/api/mcp-servers/nothing/test").status_code == 404


def test_a_read_only_gateway_refuses_both_writes(client, reachable):
    reachable.gateway.storage_mode = "static"
    assert client.put("/api/mcp-servers/linear", json={"url": LINEAR}).status_code == 409
    assert client.delete("/api/mcp-servers/linear").status_code == 409


def test_tool_counts_follow_the_federated_endpoint(client, reachable):
    client.put("/api/mcp-servers/linear", json={"url": LINEAR})
    reachable.gateway.tools[""] = [{"name": "linear_search", "description": ""}]
    assert client.get("/api/mcp-servers").json()["servers"][0]["tool_count"] == 1


async def test_backend_bootstrap_probes_with_service_auth_before_registering(backend, monkeypatch):
    from nautionette_backend import gateway_auth

    probed = []
    expected = gateway_auth.backend_mcp_token()
    assert expected and expected != settings.internal_token

    async def probe(url, credential):
        assert "backend" not in backend.gateway.resources.get("mcp.target", {})
        probed.append((url, credential))
        return {"ok": True}

    monkeypatch.setattr(mcp_servers, "probe", probe)
    await mcp_servers.bootstrap_backend()
    assert probed == [(settings.backend_mcp_url, expected)]
    target = backend.gateway.resources["mcp.target"]["backend"]
    assert target["mcp"]["host"] == settings.backend_mcp_url
    assert target["policies"]["backendAuth"]["key"]["value"] == expected


@pytest.mark.parametrize("rotate_credential", [False, True])
async def test_backend_bootstrap_preserves_explicit_admin_timeout(backend, monkeypatch, rotate_credential):
    from nautionette_backend import gateway_auth

    expected = gateway_auth.backend_mcp_token()
    backend.gateway.resources["mcp.target"] = {
        "backend": {
            "name": "backend",
            "mcp": {"host": settings.backend_mcp_url},
            "condition": "true",
            "policies": {
                "http": {"requestTimeout": "45s", "version": "HTTP/1.1"},
                "backendAuth": {"key": {"value": "previous-service-key" if rotate_credential else expected}},
            },
        }
    }

    async def probe(url, credential):
        assert url == settings.backend_mcp_url
        assert credential == expected
        return {"ok": True}

    monkeypatch.setattr(mcp_servers, "probe", probe)
    await mcp_servers.bootstrap_backend()
    saved = backend.gateway.resources["mcp.target"]["backend"]
    assert saved["policies"]["http"] == {"requestTimeout": "45s", "version": "HTTP/1.1"}
    assert saved["policies"]["backendAuth"]["key"]["value"] == expected
    assert saved["condition"] == "true"


async def test_unreachable_backend_is_never_registered(backend, monkeypatch):
    async def probe(url, credential):
        return {"ok": False}

    async def no_delay(seconds):
        pass

    monkeypatch.setattr(mcp_servers, "probe", probe)
    monkeypatch.setattr(mcp_servers.asyncio, "sleep", no_delay)
    await mcp_servers.bootstrap_backend()
    assert "backend" not in backend.gateway.resources.get("mcp.target", {})
