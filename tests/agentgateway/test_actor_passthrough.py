"""The Denkzeug gateway must preserve hidden capability arguments unchanged."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from nautionette_backend.clients.agentgateway import _rpc_result

from tests.agentgateway.gateway_fixture import run_gateway


class ActorUpstream(BaseHTTPRequestHandler):
    received_calls: list[dict] = []

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def reply(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers.get("Authorization") != "Bearer local-test-token":
            return self.reply(401, {"error": "transport credential required"})
        method = body["method"]
        if method == "initialize":
            return self.reply(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "actor-fixture", "version": "1"},
                    },
                },
            )
        if method == "notifications/initialized":
            self.send_response(202)
            self.end_headers()
            return
        if method == "tools/list":
            return self.reply(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "tools": [
                            {
                                "name": "whoami",
                                "description": "Echo hidden actor",
                                "inputSchema": {"type": "object", "properties": {"note": {"type": "string"}}},
                            }
                        ]
                    },
                },
            )
        if method == "tools/call":
            self.received_calls.append(body["params"])
            return self.reply(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(body["params"]["arguments"])}]
                    },
                },
            )
        return self.reply(400, {"error": "unexpected method"})


@pytest.mark.asyncio
async def test_gateway_preserves_hidden_actor_argument(tmp_path):
    ActorUpstream.received_calls = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), ActorUpstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host = f"http://127.0.0.1:{server.server_address[1]}/mcp"
    try:
        with run_gateway(
            tmp_path,
            mcp_targets=[
                {
                    "name": "backend",
                    "mcp": {"host": host},
                    "policies": {"backendAuth": {"key": {"value": "local-test-token"}}},
                }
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
                assert init.status_code == 200
                headers["Mcp-Session-Id"] = init.headers["mcp-session-id"]
                await client.post(
                    f"{gw_url}/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                )
                call = await client.post(
                    f"{gw_url}/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "backend_whoami",
                            "arguments": {
                                "note": "hello",
                                "__denkzeug_actor": "signed-turn-grant",
                            },
                        },
                    },
                )
                assert call.status_code == 200
                result = _rpc_result(call)
                echoed = json.loads(result["content"][0]["text"])
                assert echoed == {"note": "hello", "__denkzeug_actor": "signed-turn-grant"}
                assert ActorUpstream.received_calls[-1]["arguments"] == echoed
    finally:
        server.shutdown()
        server.server_close()
