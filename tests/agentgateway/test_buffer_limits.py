"""The Denkzeug gateway enforces a 256 MiB body ceiling (not a 2 MiB default)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from tests.agentgateway.gateway_fixture import run_gateway

INDEX_TS = Path(__file__).resolve().parents[2] / "services/agentgateway/src/index.ts"


def test_gateway_source_sets_256mib_body_limit():
    assert "256 * 1024 * 1024" in INDEX_TS.read_text()


@pytest.mark.asyncio
async def test_gateway_accepts_payloads_larger_than_2mib(tmp_path):
    received_len = 0

    class BigUpstream(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            nonlocal received_len
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            received_len = len(raw)
            body = json.loads(raw)
            method = body["method"]
            if method == "initialize":
                payload = {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "big", "version": "1"},
                    },
                }
            elif method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            else:
                payload = {
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {"content": [{"type": "text", "text": str(received_len)}]},
                }
            out = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

    server = ThreadingHTTPServer(("127.0.0.1", 0), BigUpstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}/mcp"
    try:
        with run_gateway(tmp_path, mcp_targets=[{"name": "big", "mcp": {"host": url}}]) as gw_url:
            async with httpx.AsyncClient(timeout=30) as client:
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
                big_blob = "x" * (3 * 1024 * 1024)  # 3 MiB > old 2 MiB cap
                res = await client.post(
                    f"{gw_url}/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "big_upload", "arguments": {"blob": big_blob}},
                    },
                )
                assert res.status_code == 200
                assert received_len > 3 * 1024 * 1024
    finally:
        server.shutdown()
        server.server_close()
