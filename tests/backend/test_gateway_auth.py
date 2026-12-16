"""Gateway authentication boundary: separate admin plane, signed turn tokens, and token isolation."""

from __future__ import annotations

import base64
import json

import yaml
from nautionette_backend import gateway_auth
from nautionette_backend.agent import runner
from nautionette_backend.config import settings


def test_derived_gateway_secrets_are_distinct_from_internal_token_and_each_other(monkeypatch):
    monkeypatch.setattr(settings, "internal_token", "root-internal-secret")
    monkeypatch.setattr(settings, "gateway_admin_token", "")
    monkeypatch.setattr(settings, "gateway_worker_token", "")
    monkeypatch.setattr(settings, "backend_mcp_token", "")
    monkeypatch.setattr(settings, "gateway_token_signing_key", "")

    admin = gateway_auth.admin_token()
    worker = gateway_auth.worker_token()
    backend_mcp = gateway_auth.backend_mcp_token()
    signing = gateway_auth.signing_key().hex()

    secrets_set = {settings.internal_token, admin, worker, backend_mcp, signing}
    assert len(secrets_set) == 5
    assert all(secrets_set)


def test_explicit_gateway_secrets_override_derived_values(monkeypatch):
    monkeypatch.setattr(settings, "internal_token", "root-internal-secret")
    monkeypatch.setattr(settings, "gateway_admin_token", "explicit-admin")
    monkeypatch.setattr(settings, "gateway_worker_token", "explicit-worker")
    monkeypatch.setattr(settings, "backend_mcp_token", "explicit-backend-mcp")
    monkeypatch.setattr(settings, "gateway_token_signing_key", "explicit-signing-key")

    assert gateway_auth.admin_token() == "explicit-admin"
    assert gateway_auth.worker_token() == "explicit-worker"
    assert gateway_auth.backend_mcp_token() == "explicit-backend-mcp"
    assert gateway_auth.signing_key() == b"explicit-signing-key"


def test_minted_agent_token_encodes_exact_tool_target_and_model_claims():
    minted = gateway_auth.mint_agent_token(
        subject="turn:trn_demo",
        mcp_tools=["github_list_issues"],
        mcp_targets=["github"],
        models=["openrouter/gpt-4o-mini", "copilot/gpt-4.1"],
        ttl_seconds=600,
    )
    assert minted is not None
    token, jti, exp = minted
    assert token.startswith("dzgw1.")
    payload_b64, sig_b64 = token.removeprefix("dzgw1.").split(".")
    assert sig_b64
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    claims = json.loads(base64.urlsafe_b64decode(padded))
    assert claims == {
        "v": 1,
        "jti": jti,
        "sub": "turn:trn_demo",
        "exp": exp,
        "mcp_tools": ["github_list_issues"],
        "mcp_targets": ["github"],
        "first_party_control": True,
        "models": ["openrouter/gpt-4o-mini", "copilot/gpt-4.1"],
    }


async def test_stream_agent_mints_and_revokes_scoped_gateway_token(backend, monkeypatch):
    seen_outgoing: list[dict] = []
    revoked: list[tuple[str, int]] = []

    async def fake_run_agent(outgoing, timeout=None):
        seen_outgoing.append(dict(outgoing))
        yield {"type": "result", "ok": True, "text": "done"}

    async def fake_revoke(jti: str, exp: int):
        revoked.append((jti, exp))

    monkeypatch.setattr(runner.broker, "run_agent", fake_run_agent)
    monkeypatch.setattr(runner.gateway, "revoke_agent_token", fake_revoke)

    job = {
        "prompt": "hi",
        "model": "openrouter/gpt-4o-mini",
        "model_fallbacks": [{"id": "copilot/gpt-4.1"}],
        "tools": ["github_list_issues"],
        "run_id": "run_test_1",
        "timeout_seconds": 300,
    }
    events = [event async for event in runner.stream_agent(job)]
    assert events[-1]["ok"] is True
    assert len(seen_outgoing) == 1
    token = seen_outgoing[0]["gateway_token"]
    assert token.startswith("dzgw1.")
    payload_b64 = token.removeprefix("dzgw1.").split(".")[0]
    padded = payload_b64 + "=" * (-len(payload_b64) % 4)
    claims = json.loads(base64.urlsafe_b64decode(padded))
    assert claims["mcp_tools"] == ["github_list_issues"]
    assert claims["models"] == ["openrouter/gpt-4o-mini", "copilot/gpt-4.1"]
    assert revoked == [(claims["jti"], claims["exp"])]


def test_compose_splits_gateway_admin_port_from_agent_data_plane(repo_root):
    compose = yaml.safe_load((repo_root / "docker-compose.yaml").read_text())
    services = compose["services"]
    gw_env = services["agentgateway"]["environment"]
    backend_env = services["backend"]["environment"]
    broker_env = services["docker-broker"]["environment"]
    worker_env = services["worker"]["environment"]

    assert str(gw_env["GATEWAY_ADMIN_PORT"]) == "4002"
    assert backend_env["AGENTGATEWAY_ADMIN_URL"] == "http://agentgateway:4002"
    assert backend_env["LLM_BASE_URL"] == "http://agentgateway:4002/v1"
    assert backend_env["MCP_URL"] == "http://agentgateway:4002/mcp"
    # Agents stay on the data plane (:4000) and never receive admin URLs or secrets.
    assert broker_env["AGENT_AGENTGATEWAY_URL"] == "http://agentgateway:4000"
    assert "GATEWAY_ADMIN_TOKEN" not in broker_env
    assert "GATEWAY_ADMIN_TOKEN" not in worker_env
    assert worker_env["MCP_URL"] == "http://agentgateway:4000/mcp"
