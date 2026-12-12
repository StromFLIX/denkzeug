"""One expired/unavailable MCP upstream must not take down unrelated tools."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from nautionette_backend.clients.agentgateway import GatewayClient, MCPHTTPError
from nautionette_backend.mcp_selection import HEADER

from tests.agentgateway.gateway_fixture import run_gateway


def make_upstream(tool_name: str, *, fail_status: int | None = None):
    class Handler(BaseHTTPRequestHandler):
        hits = 0

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            Handler.hits += 1
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if fail_status is not None:
                raw = json.dumps({"error": "upstream failure"}).encode()
                self.send_response(fail_status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            method = body["method"]
            if method == "initialize":
                payload = {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": tool_name, "version": "1"},
                    },
                }
            elif method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            elif method == "tools/list":
                payload = {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "tools": [{"name": tool_name, "description": "ok", "inputSchema": {"type": "object"}}]
                    },
                }
            else:
                payload = {"jsonrpc": "2.0", "id": body["id"], "result": {}}
            raw = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, Handler, f"http://127.0.0.1:{server.server_address[1]}/mcp"


@pytest.mark.asyncio
async def test_fail_open_isolates_failed_upstream_and_scoping_skips_unselected_targets(tmp_path):
    healthy, healthy_handler, healthy_url = make_upstream("ping")
    broken, broken_handler, broken_url = make_upstream("dead", fail_status=401)
    backend_srv, _, backend_url = make_upstream("status")
    try:
        with run_gateway(
            tmp_path,
            mcp_targets=[
                {"name": "backend", "mcp": {"host": backend_url}},
                {"name": "alpha", "mcp": {"host": healthy_url}},
                {"name": "broken", "mcp": {"host": broken_url}},
                {"name": "disabled", "mcp": {"host": healthy_url}, "condition": "false"},
            ],
        ) as gw_url:
            client = GatewayClient(gw_url)
            # Full discovery: broken target is isolated, healthy + backend succeed, disabled is skipped.
            tools = await client.mcp_tools(f"{gw_url}/mcp")
            assert {t["name"]: t["server"] for t in tools} == {
                "backend_status": "backend",
                "alpha_ping": "alpha",
            }

            # Scoped discovery: header selects only alpha (plus backend); broken is never even touched.
            broken_before = broken_handler.hits
            scoped_tools = await client.mcp_tools(f"{gw_url}/mcp", extra={HEADER: "alpha"})
            assert {t["name"] for t in scoped_tools} == {"backend_status", "alpha_ping"}
            assert broken_handler.hits == broken_before

            # Empty scope: only backend is included; alpha is not touched.
            healthy_before = healthy_handler.hits
            empty_tools = await client.mcp_tools(f"{gw_url}/mcp", extra={HEADER: ""})
            assert {t["name"] for t in empty_tools} == {"backend_status"}
            assert healthy_handler.hits == healthy_before
    finally:
        for srv in (healthy, broken, backend_srv):
            srv.shutdown()
            srv.server_close()


@pytest.mark.asyncio
async def test_all_targets_failing_still_returns_error(tmp_path):
    broken, _, broken_url = make_upstream("dead", fail_status=503)
    try:
        with run_gateway(
            tmp_path,
            mcp_targets=[{"name": "broken", "mcp": {"host": broken_url}}],
        ) as gw_url:
            client = GatewayClient(gw_url)
            with pytest.raises(MCPHTTPError):
                await client.mcp_tools(f"{gw_url}/mcp")
    finally:
        broken.shutdown()
        broken.server_close()
