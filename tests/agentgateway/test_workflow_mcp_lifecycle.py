"""DELETE /mcp tears down upstream MCP sessions cleanly."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from nautionette_backend.clients.agentgateway import GatewayClient

from tests.agentgateway.gateway_fixture import run_gateway


@pytest.mark.asyncio
async def test_delete_mcp_session_propagates_to_upstream_workflows_target(tmp_path):
    deleted_sessions: list[str] = []

    class WorkflowUpstream(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_DELETE(self) -> None:
            deleted_sessions.append(self.headers.get("Mcp-Session-Id", ""))
            self.send_response(204)
            self.end_headers()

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
                        "serverInfo": {"name": "workflows", "version": "1"},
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
                        "tools": [
                            {
                                "name": "list_workflows",
                                "description": "list",
                                "inputSchema": {"type": "object"},
                            }
                        ]
                    },
                }
            else:
                payload = {"jsonrpc": "2.0", "id": body["id"], "result": {}}
            raw = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", "upstream-wf-sess-1")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), WorkflowUpstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    wf_url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
    try:
        with run_gateway(tmp_path, workflow_mcp_url=wf_url) as gw_url:
            tools = await GatewayClient(gw_url).mcp_tools(f"{gw_url}/mcp")
            assert [t["name"] for t in tools] == ["workflows_list_workflows"]
            assert deleted_sessions == ["upstream-wf-sess-1"]
            # Empty target scope (used by GatewayClient.health) must still include baseline workflows.
            scoped = await GatewayClient(gw_url).mcp_tools(
                f"{gw_url}/mcp", extra={"x-nautionette-mcp-targets": ""}
            )
            assert [t["name"] for t in scoped] == ["workflows_list_workflows"]
    finally:
        server.shutdown()
        server.server_close()
