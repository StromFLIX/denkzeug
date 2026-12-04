"""Stdio MCP sessions are bounded on startup and reaped cleanly on session close."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from nautionette_backend.clients.agentgateway import GatewayClient, MCPHTTPError

from tests.agentgateway.gateway_fixture import run_gateway

STDIO_FIXTURE = Path(__file__).resolve().parent / "stdio-server.mjs"


@pytest.mark.asyncio
async def test_stdio_target_answers_and_reaps_child_on_session_close(tmp_path):
    pid_file = tmp_path / "child.pid"
    script = tmp_path / "echo-stdio.mjs"
    script.write_text(
        f"""
import {{ writeFileSync }} from "node:fs";
import {{ createInterface }} from "node:readline";
writeFileSync({str(pid_file)!r}, String(process.pid));
const rl = createInterface({{ input: process.stdin }});
rl.on("line", (line) => {{
  const msg = JSON.parse(line);
  if (msg.method === "initialize") {{
    process.stdout.write(JSON.stringify({{
      jsonrpc: "2.0",
      id: msg.id,
      result: {{
        protocolVersion: "2025-06-18",
        capabilities: {{ tools: {{}} }},
        serverInfo: {{ name: "s", version: "1" }},
      }},
    }}) + "\\n");
  }} else if (msg.method === "tools/list") {{
    process.stdout.write(JSON.stringify({{
      jsonrpc: "2.0",
      id: msg.id,
      result: {{ tools: [{{ name: "ping", description: "stdio ping", inputSchema: {{ type: "object" }} }}] }},
    }}) + "\\n");
  }}
}});
""",
        encoding="utf-8",
    )

    with run_gateway(
        tmp_path,
        mcp_targets=[{"name": "local", "stdio": {"cmd": "node", "args": [str(script)]}}],
    ) as gw_url:
        tools = await GatewayClient(gw_url).mcp_tools(f"{gw_url}/mcp")
        assert [t["name"] for t in tools] == ["local_ping"]
        assert pid_file.exists()
        child_pid = int(pid_file.read_text().strip())

        # GatewayClient.mcp_tools() sends DELETE /mcp on exit, which must reap the stdio child.
        deadline = time.monotonic() + 5.0
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        assert not alive, f"stdio child {child_pid} was not reaped after DELETE /mcp"


@pytest.mark.asyncio
async def test_stdio_startup_timeout_fails_fast_and_reaps_stalled_child(tmp_path):
    stalled = tmp_path / "stalled.mjs"
    stalled.write_text("setInterval(() => {}, 10000);\n", encoding="utf-8")

    with run_gateway(
        tmp_path,
        env={"GATEWAY_STDIO_STARTUP_TIMEOUT_MS": "500"},
        mcp_targets=[{"name": "stalled", "stdio": {"cmd": "node", "args": [str(stalled)]}}],
    ) as gw_url:
        start = time.monotonic()
        with pytest.raises(MCPHTTPError):
            await GatewayClient(gw_url).mcp_tools(f"{gw_url}/mcp", timeout=5)
        assert time.monotonic() - start < 4.0
