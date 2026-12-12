import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { CLI_BRAVE_TOOLS, cliMcpTarget } from "../dist/cli-mcp.js";
import { startGateway } from "../dist/index.js";

const brave = {
  name: "brave-search",
  stdio: {
    cmd: "npx",
    args: ["-y", "@brave/brave-search-mcp-server", "--transport", "stdio"],
    env: { BRAVE_API_KEY: "test-key", PATH: "/never-used", NODE_OPTIONS: "--invalid-option" },
  },
};

test("CLI accepts only the stock Brave configuration and supplies its own executable and environment", () => {
  const target = cliMcpTarget(brave);
  assert.equal(target.stdio.cmd, process.execPath);
  assert.match(target.stdio.args[0], /brave-search-mcp-server[/\\]dist[/\\]index\.js$/);
  assert.equal(target.stdio.env.BRAVE_API_KEY, "test-key");
  assert.ok(!("PATH" in target.stdio.env) && !("NODE_OPTIONS" in target.stdio.env));
  for (const patch of [
    { cmd: "bash" },
    { args: [...brave.stdio.args, "--brave-api-key-file", "/secret"] },
    { args: ["-y", "@example/brave-search-mcp-server", "--transport", "stdio"] },
    { args: ["-y", "@brave/brave-search-mcp-server@latest", "--transport", "stdio"] },
    { env: {} },
  ]) assert.equal(cliMcpTarget({ ...brave, stdio: { ...brave.stdio, ...patch } }), undefined);
  for (const version of ["2.1.3", "2.2.0"]) {
    const args = ["-y", `@brave/brave-search-mcp-server@${version}`, "--transport", "stdio"];
    assert.deepEqual(cliMcpTarget({ ...brave, stdio: { ...brave.stdio, args } }), target);
  }
});

test("private CLI gateway authenticates, lists real Brave tools, and denies arbitrary stdio or other tools", async () => {
  const dir = mkdtempSync(join(tmpdir(), "denkzeug-cli-gw-"));
  const token = "fixture-bridge-secret";
  const previous = process.env.CLI_OAUTH_TOKEN;
  process.env.CLI_OAUTH_TOKEN = token;
  let gateway;
  try {
    gateway = await startGateway({ port: 0, host: "127.0.0.1", healthPort: null, dbPath: join(dir, "gateway.db"), baselineTargets: [
      brave, { name: "other", stdio: { cmd: "/no-such-command" } },
    ] });
    const base = `http://127.0.0.1:${gateway.port}`;
    const effective = await (await fetch(base + "/api/config/effective")).json();
    assert.deepEqual(effective.mcp.targets[0].cliStdioTools, [...CLI_BRAVE_TOOLS]);
    assert.ok(!JSON.stringify(effective).includes("test-key"));
    assert.equal(effective.mcp.targets[1].cliStdioTools, undefined);
    const endpoint = base + "/internal/cli/mcp";
    const headers = { "content-type": "application/json", "x-denkzeug-cli-target": "brave-search" };
    const rpc = (method, params = {}) => fetch(endpoint, { method: "POST", headers, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }) });
    const initialize = () => rpc("initialize", { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "test", version: "1" } });
    assert.equal((await rpc("initialize")).status, 401);
    headers.authorization = `Bearer ${token}`;
    headers["mcp-session-id"] = (await initialize()).headers.get("mcp-session-id");
    const listed = await (await rpc("tools/list")).json();
    assert.ok(listed.result, JSON.stringify(listed));
    assert.deepEqual(new Set(listed.result.tools.map(tool => tool.name)), new Set([...CLI_BRAVE_TOOLS].map(name => `brave-search_${name}`)));
    // A real stdio dispatch with invalid arguments yields Brave's validation
    // error without using a paid upstream API or relying on the network.
    const invalid = await (await rpc("tools/call", { name: "brave-search_brave_web_search", arguments: {} })).json();
    assert.equal(invalid.result?.isError, true, JSON.stringify(invalid));
    assert.match(invalid.result.content[0].text, /query/);
    const unknown = await (await rpc("tools/call", { name: "brave-search_brave_answers", arguments: {} })).json();
    assert.equal(unknown.error.code, -32602);
    await fetch(endpoint, { method: "DELETE", headers });
    headers["x-denkzeug-cli-target"] = "other";
    headers["mcp-session-id"] = (await initialize()).headers.get("mcp-session-id");
    assert.deepEqual((await (await rpc("tools/list")).json()).result.tools, []);
  } finally {
    if (previous === undefined) delete process.env.CLI_OAUTH_TOKEN;
    else process.env.CLI_OAUTH_TOKEN = previous;
    await gateway?.close();
    rmSync(dir, { recursive: true, force: true });
  }
});
