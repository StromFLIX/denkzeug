"""Gateway defaults HTTP MCP request timeout to 615s and respects explicit overrides."""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from nautionette_backend.clients.agentgateway import _rpc_result

from tests.agentgateway.gateway_fixture import run_gateway


def make_slow_upstream(delay_seconds: float):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = body["method"]
            if method == "initialize":
                payload = {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "slow", "version": "1"},
                    },
                }
            elif method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            elif method == "tools/call":
                time.sleep(delay_seconds)
                payload = {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"content": [{"type": "text", "text": "completed"}]},
                }
            else:
                payload = {"jsonrpc": "2.0", "id": body["id"], "result": {"tools": []}}
            raw = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/mcp"


@pytest.mark.asyncio
async def test_gateway_allows_slow_tool_calls_and_enforces_explicit_short_timeout(tmp_path):
    slow, slow_url = make_slow_upstream(1.2)
    try:
        with run_gateway(
            tmp_path,
            mcp_targets=[
                {"name": "default_long", "mcp": {"host": slow_url}},
                {
                    "name": "short_cap",
                    "mcp": {"host": slow_url},
                    "policies": {"http": {"requestTimeout": "300ms"}},
                },
            ],
        ) as gw_url:
            async with httpx.AsyncClient(timeout=15) as client:
                headers = {
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                }
                init = await client.post(
                    f"{gw_url}/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"},
                        },
                    },
                )
                headers["Mcp-Session-Id"] = init.headers["mcp-session-id"]
                await client.post(
                    f"{gw_url}/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                )

                # Default 615s timeout easily allows 1.2s call.
                ok_call = await client.post(
                    f"{gw_url}/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "default_long_work", "arguments": {}},
                    },
                )
                assert ok_call.status_code == 200
                assert _rpc_result(ok_call)["content"][0]["text"] == "completed"

                # Explicit 300ms timeout aborts the 1.2s call cleanly.
                short_call = await client.post(
                    f"{gw_url}/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "short_cap_work", "arguments": {}},
                    },
                )
                assert short_call.status_code == 502
    finally:
        slow.shutdown()
        slow.server_close()
