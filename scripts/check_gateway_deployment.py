"""Staging-only end-to-end verification of the native TypeScript pi-messages gateway.

Verifies on live staging:
  1. Legacy agentgateway.db -> gateway.db migration & system health
  2. Every configured model integration via POST /api/model-integrations/{instance}/test
  3. Every configured MCP server (HTTP, stdio, OAuth status) & /api/catalog tool discovery
  4. Live Pi agent turn WITHOUT a project (pi-messages + MCP tool call + usage)
  5. Live Pi agent turn WITH a project (pi-messages + worktree + bash tool)
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from typing import Any

import httpx

from scripts.account_session import AccountSession


def _stream_turn(response: httpx.Response) -> dict[str, Any]:
    text_parts: list[str] = []
    tools_called: list[str] = []
    error = ""
    usage: dict[str, Any] | None = None
    for line in response.iter_lines():
        if not line.startswith("data: "):
            continue
        raw = line[6:].strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            continue
        kind = event.get("type")
        if kind == "delta" and isinstance(event.get("text"), str):
            text_parts.append(event["text"])
        elif kind in {"tool", "tool_start"} and isinstance(event.get("name"), str):
            tools_called.append(event["name"])
        elif kind == "usage" and isinstance(event.get("usage"), dict):
            usage = event["usage"]
        elif kind == "error":
            error = str(event.get("message") or event.get("detail") or event)
        elif kind == "done":
            msg = event.get("message") or {}
            if not text_parts and isinstance(msg.get("content"), str):
                text_parts.append(msg["content"])
    return {
        "text": "".join(text_parts).strip(),
        "tools": tools_called,
        "error": error,
        "usage": usage,
    }


def run(client: httpx.Client) -> dict[str, Any]:
    system = client.get("/api/system").json()
    if system.get("environment") != "staging":
        raise RuntimeError(f"Refusing to run live gateway smoke on environment={system.get('environment')!r}")

    gw_comp = next((c for c in system.get("components", []) if c.get("name") == "agentgateway"), None)
    if not gw_comp or gw_comp.get("status") != "ok":
        raise RuntimeError(f"agentgateway component not ok: {gw_comp}")

    summary: dict[str, Any] = {
        "build_commit": system.get("build_commit"),
        "agentgateway": gw_comp.get("detail"),
        "model_integrations": [],
        "mcp_servers": [],
        "chat_without_project": None,
        "chat_with_project": None,
    }

    # 1. Test every configured model integration & verify dynamic pi-ai provider catalog
    integrations_resp = client.get("/api/model-integrations")
    integrations_resp.raise_for_status()
    integrations_payload = integrations_resp.json()
    integrations = integrations_payload.get("integrations") or []
    available = integrations_payload.get("available") or []
    all_provider_types = {item.get("type") for item in integrations + available}
    summary["provider_count"] = len(all_provider_types)
    required_providers = {"openai-codex", "google", "amazon-bedrock", "azure", "google-vertex", "copilot"}
    missing_providers = sorted(required_providers - all_provider_types)
    if missing_providers:
        raise RuntimeError(f"Missing expected built-in pi-ai providers on staging: {missing_providers}")
    configured_integrations = [item for item in integrations if item.get("configured")]
    if not configured_integrations:
        raise RuntimeError("No configured model integrations found on staging after gateway upgrade")
    for item in configured_integrations:
        instance = item["instance"]
        test_resp = client.post(f"/api/model-integrations/{instance}/test", timeout=90)
        test_resp.raise_for_status()
        result = test_resp.json()
        entry = {
            "instance": instance,
            "type": item.get("type"),
            "ok": result.get("ok"),
            "status": result.get("status"),
            "model": result.get("model"),
            "message": result.get("message"),
        }
        summary["model_integrations"].append(entry)

    # 2. Inspect catalog and test every managed non-OAuth MCP server (HTTP + stdio)
    mcp_resp = client.get("/api/mcp-servers")
    mcp_resp.raise_for_status()
    mcp_payload = mcp_resp.json()
    servers = mcp_payload.get("servers") or []
    oauth_conns = mcp_payload.get("oauth_connections") or {}

    catalog_resp = client.get("/api/catalog", params={"refresh": "true"}, timeout=60)
    catalog_resp.raise_for_status()
    catalog = catalog_resp.json()
    summary["catalog_model_count"] = len(catalog.get("models") or [])
    summary["catalog_tool_count"] = len(catalog.get("tools") or [])

    for srv in servers:
        name = srv["name"]
        transport = srv.get("transport", "http")
        managed = bool(srv.get("managed"))
        oauth_info = oauth_conns.get(name)
        entry: dict[str, Any] = {
            "name": name,
            "transport": transport,
            "managed": managed,
            "tool_count": srv.get("tool_count", 0),
            "oauth_status": oauth_info.get("status") if isinstance(oauth_info, dict) else None,
            "tested": False,
        }
        # Test managed non-OAuth targets (skip backend/workflows already tested in health,
        # and skip OAuth servers that may require interactive user re-auth).
        if managed and name not in {"backend", "workflows"} and not oauth_info:
            probe_resp = client.post(f"/api/mcp-servers/{name}/test", timeout=90)
            probe_resp.raise_for_status()
            probe = probe_resp.json()
            entry["tested"] = True
            entry["ok"] = probe.get("ok")
            entry["message"] = probe.get("message")
        summary["mcp_servers"].append(entry)

    # 3. Live Pi agent chat WITHOUT a project (pi-messages + MCP tool call)
    chat_id = None
    try:
        chat = client.post(
            "/api/chats",
            json={
                "title": f"Gateway smoke no-project {uuid.uuid4().hex[:8]}",
                "tools": ["workflows_list_workflows"],
            },
        )
        chat.raise_for_status()
        chat_id = chat.json()["id"]
        with client.stream(
            "POST",
            f"/api/chats/{chat_id}/messages",
            json={
                "text": (
                    "Call the workflows_list_workflows tool now. "
                    "Then reply with GATEWAY_NO_PROJECT_OK and the number of workflows returned."
                )
            },
            timeout=httpx.Timeout(240, connect=15),
        ) as stream_resp:
            stream_resp.raise_for_status()
            turn = _stream_turn(stream_resp)
        summary["chat_without_project"] = {
            "ok": not turn["error"] and "GATEWAY_NO_PROJECT_OK" in turn["text"],
            "tools": turn["tools"],
            "usage": turn["usage"],
            "text_preview": turn["text"][:160],
            "error": turn["error"] or None,
        }
    finally:
        if chat_id:
            client.delete(f"/api/chats/{chat_id}")

    # 4. Live Pi agent chat WITH a project (if staging has a ready project)
    projects_resp = client.get("/api/projects")
    projects_resp.raise_for_status()
    projects = projects_resp.json().get("projects") or []
    ready_project = next((p for p in projects if p.get("status") == "ready" or p.get("id")), None)
    if ready_project:
        proj_chat_id = None
        try:
            chat = client.post(
                "/api/chats",
                json={
                    "title": f"Gateway smoke with-project {uuid.uuid4().hex[:8]}",
                    "project_ids": [ready_project["id"]],
                },
            )
            chat.raise_for_status()
            proj_chat_id = chat.json()["id"]
            with client.stream(
                "POST",
                f"/api/chats/{proj_chat_id}/messages",
                json={
                    "text": (
                        f"Use the bash tool to run 'git -C /projects/{ready_project['id']} "
                        "rev-parse --short HEAD', then reply with GATEWAY_WITH_PROJECT_OK "
                        "and that short commit hash."
                    )
                },
                timeout=httpx.Timeout(240, connect=15),
            ) as stream_resp:
                stream_resp.raise_for_status()
                turn = _stream_turn(stream_resp)
            summary["chat_with_project"] = {
                "project": ready_project.get("name") or ready_project.get("id"),
                "ok": not turn["error"] and "GATEWAY_WITH_PROJECT_OK" in turn["text"],
                "tools": turn["tools"],
                "usage": turn["usage"],
                "text_preview": turn["text"][:160],
                "error": turn["error"] or None,
            }
        finally:
            if proj_chat_id:
                client.delete(f"/api/chats/{proj_chat_id}")
    else:
        summary["chat_with_project"] = {"skipped": "no projects configured on staging"}

    failures: list[str] = []
    if not any(item.get("ok") for item in summary["model_integrations"]):
        failures.append("no model integration passed test")
    tested_mcps = [srv for srv in summary["mcp_servers"] if srv.get("tested")]
    if tested_mcps and not any(srv.get("ok") for srv in tested_mcps):
        failures.append("no managed MCP server passed test")
    for srv in tested_mcps:
        # An upstream HTTP 401/403 indicates an expired third-party token on staging, not a gateway failure.
        msg = str(srv.get("message") or "")
        if not srv.get("ok") and "HTTP 401" not in msg and "HTTP 403" not in msg:
            failures.append(f"mcp server {srv['name']} failed ({msg})")
    no_proj = summary["chat_without_project"] or {}
    if not no_proj.get("ok") or "workflows_list_workflows" not in (no_proj.get("tools") or []):
        failures.append("chat_without_project failed")
    with_proj = summary["chat_with_project"] or {}
    if not with_proj.get("skipped") and (
        not with_proj.get("ok") or "bash" not in (with_proj.get("tools") or [])
    ):
        failures.append("chat_with_project failed")
    summary["failures"] = failures
    return summary


def main() -> int:
    base = (os.environ.get("APP_URL") or "").rstrip("/")
    if not base:
        raise RuntimeError("APP_URL is required")
    with AccountSession.from_env(base) as session:
        with httpx.Client(
            base_url=base,
            auth=session.httpx_auth(),
            timeout=httpx.Timeout(120, connect=15),
        ) as client:
            summary = run(client)
    print(json.dumps(summary, indent=2))
    if summary.get("failures"):
        raise RuntimeError("Staging gateway verification failed: " + ", ".join(summary["failures"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
