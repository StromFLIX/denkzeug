"""Gateway service secrets and per-turn signed capability tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

from .config import settings

AGENT_TOKEN_PREFIX = "dzgw1."  # noqa: S105 - wire format version tag, not a secret


def derive_subkey(secret: str, purpose: str) -> bytes:
    """Derive a domain-separated key using HMAC-SHA256 (mirrors gateway auth.ts)."""
    return hmac.new(
        secret.encode("utf-8"),
        f"denkzeug-gateway:{purpose}".encode(),
        hashlib.sha256,
    ).digest()


def admin_token() -> str:
    """Dedicated gateway control-plane token, with deterministic derivation fallback."""
    if settings.gateway_admin_token:
        return settings.gateway_admin_token
    if settings.internal_token:
        return derive_subkey(settings.internal_token, "admin-token-v1").hex()
    return ""


def worker_token() -> str:
    """Data-plane-only worker token for Temporal activities calling /mcp."""
    if settings.gateway_worker_token:
        return settings.gateway_worker_token
    if settings.internal_token:
        return derive_subkey(settings.internal_token, "worker-token-v1").hex()
    return ""


def backend_mcp_token() -> str:
    """Dedicated bearer token used by agentgateway to call backend /mcp/."""
    if settings.backend_mcp_token:
        return settings.backend_mcp_token
    if settings.internal_token:
        return derive_subkey(settings.internal_token, "backend-mcp-v1").hex()
    return ""


def cli_oauth_token() -> str:
    """Bearer token for agentgateway's private CLI OAuth supervisor."""
    if settings.gateway_cli_oauth_token:
        return settings.gateway_cli_oauth_token
    return admin_token()


def signing_key() -> bytes:
    """HMAC-SHA256 key used to sign per-turn agent gateway tokens."""
    if settings.gateway_token_signing_key:
        return settings.gateway_token_signing_key.encode("utf-8")
    admin = admin_token()
    if admin:
        return derive_subkey(admin, "agent-token-v1")
    return b""


def admin_headers() -> dict[str, str]:
    token = admin_token()
    return {"Authorization": f"Bearer {token}"} if token else {}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def mint_agent_token(
    *,
    subject: str,
    mcp_tools: list[str] | None,
    mcp_targets: list[str] | None,
    models: list[str] | None,
    ttl_seconds: int,
    first_party_control: bool = True,
) -> tuple[str, str, int] | None:
    """Sign a short-lived capability token for one agent turn.

    Returns ``(token, jti, exp)`` or ``None`` if no signing key is configured.
    """
    key = signing_key()
    if not key:
        return None
    jti = secrets.token_urlsafe(18)
    exp = int(time.time()) + max(60, min(int(ttl_seconds), 86400))
    claims: dict[str, Any] = {
        "v": 1,
        "jti": jti,
        "sub": subject[:256] or "agent",
        "exp": exp,
        "mcp_tools": list(mcp_tools) if mcp_tools is not None else None,
        "mcp_targets": list(mcp_targets) if mcp_targets is not None else None,
        "first_party_control": first_party_control,
        "models": list(models) if models is not None else None,
    }
    payload = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    sig = _b64url(hmac.new(key, f"{AGENT_TOKEN_PREFIX}{payload}".encode("ascii"), hashlib.sha256).digest())
    return f"{AGENT_TOKEN_PREFIX}{payload}.{sig}", jti, exp
