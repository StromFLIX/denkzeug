import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { deriveSubkey, signAgentToken } from "../dist/auth.js";
import { startGateway } from "../dist/index.js";

function withTempDir() {
  return mkdtempSync(join(tmpdir(), "denkzeug-gw-boundary-"));
}

async function startMockMcp(name, tools) {
  const calls = [];
  const server = createServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      const body = JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}");
      calls.push({ method: body.method, params: body.params });
      if (body.method === "initialize") {
        res.writeHead(200, { "content-type": "application/json", "mcp-session-id": `${name}-sess` });
        res.end(JSON.stringify({
          jsonrpc: "2.0",
          id: body.id,
          result: { protocolVersion: "2025-06-18", capabilities: { tools: {} }, serverInfo: { name, version: "1" } },
        }));
        return;
      }
      if (body.method === "notifications/initialized") {
        res.writeHead(202);
        res.end();
        return;
      }
      if (body.method === "tools/list") {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({
          jsonrpc: "2.0",
          id: body.id,
          result: { tools: tools.map((t) => ({ name: t, inputSchema: { type: "object" } })) },
        }));
        return;
      }
      if (body.method === "tools/call") {
        res.writeHead(200, { "content-type": "application/json" });
        res.end(JSON.stringify({
          jsonrpc: "2.0",
          id: body.id,
          result: { content: [{ type: "text", text: `called:${name}:${body.params.name}` }] },
        }));
        return;
      }
      res.writeHead(204);
      res.end();
    });
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return {
    url: `http://127.0.0.1:${server.address().port}/mcp`,
    calls,
    close: () => new Promise((resolve) => server.close(resolve)),
  };
}

async function mcpSession(url, headers = {}) {
  const baseHeaders = { "content-type": "application/json", accept: "application/json", ...headers };
  const initRes = await fetch(url, {
    method: "POST",
    headers: baseHeaders,
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: 1,
      method: "initialize",
      params: { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "test", version: "1" } },
    }),
  });
  if (!initRes.ok) return { status: initRes.status };
  const sessionId = initRes.headers.get("mcp-session-id");
  const sessionHeaders = { ...baseHeaders, "mcp-session-id": sessionId, "mcp-protocol-version": "2025-06-18" };
  return {
    status: initRes.status,
    sessionId,
    async rpc(method, params = {}) {
      const res = await fetch(url, {
        method: "POST",
        headers: sessionHeaders,
        body: JSON.stringify({ jsonrpc: "2.0", id: 2, method, params }),
      });
      return { status: res.status, body: await res.json() };
    },
    async close() {
      await fetch(url, { method: "DELETE", headers: sessionHeaders });
    },
  };
}

test("agent data plane blocks all admin routes and enforces signed tool, model, and revocation grants", async () => {
  const dir = withTempDir();
  const adminToken = "test-gateway-admin-secret";
  const workerToken = "test-gateway-worker-secret";
  const signingKey = deriveSubkey(adminToken, "agent-token-v1");

  const backendMcp = await startMockMcp("backend", [
    "system_status",
    "put_mcp_server",
    "prepare_chat_output",
    "list_callable_agents",
  ]);
  const workflowsMcp = await startMockMcp("workflows", ["write_workflow", "list_workflows"]);
  const githubMcp = await startMockMcp("github", ["list_issues", "delete_repo"]);

  const gw = await startGateway({
    port: 0,
    adminPort: 0,
    host: "127.0.0.1",
    healthPort: null,
    dbPath: join(dir, "gateway.db"),
    baselineTargets: [{ name: "workflows", mcp: { host: workflowsMcp.url } }],
    auth: { adminToken, workerToken },
  });

  const agentBase = `http://127.0.0.1:${gw.port}`;
  const adminBase = `http://127.0.0.1:${gw.adminPort}`;

  try {
    // 1. Admin listener requires GATEWAY_ADMIN_TOKEN.
    assert.equal((await fetch(`${adminBase}/api/runtime`)).status, 401);
    assert.equal((await fetch(`${adminBase}/api/config/resources/mcp.target`)).status, 401);
    assert.equal(
      (await fetch(`${adminBase}/api/config/resources/mcp.target`, {
        headers: { authorization: `Bearer ${workerToken}` },
      })).status,
      401,
    );

    const adminHeaders = {
      authorization: `Bearer ${adminToken}`,
      "content-type": "application/json",
    };
    const putRes = await fetch(`${adminBase}/api/config/resources/mcp.target`, {
      method: "PUT",
      headers: adminHeaders,
      body: JSON.stringify({
        resources: [
          {
            value: {
              name: "backend",
              mcp: { host: backendMcp.url },
              policies: { backendAuth: { key: { value: "secret-backend-mcp-token" } } },
            },
          },
          { value: { name: "github", mcp: { host: githubMcp.url } } },
        ],
      }),
    });
    assert.equal(putRes.status, 200);

    // Register two models to test model-level allowlist enforcement.
    const modelPut = await fetch(`${adminBase}/api/config/resources/llm.model`, {
      method: "PUT",
      headers: adminHeaders,
      body: JSON.stringify({
        resources: [
          { value: { id: "m1", name: "allowed/model", provider: "openai", params: { apiKey: "k1" } } },
          { value: { id: "m2", name: "forbidden/model", provider: "openai", params: { apiKey: "k2" } } },
        ],
      }),
    });
    assert.equal(modelPut.status, 200);

    // 2. Agent listener rejects unauthenticated requests everywhere except /healthz.
    assert.equal((await fetch(`${agentBase}/healthz`)).status, 200);
    assert.equal((await fetch(`${agentBase}/api/config/resources/mcp.target`)).status, 401);
    assert.equal((await fetch(`${agentBase}/mcp`, { method: "POST", body: "{}" })).status, 401);
    assert.equal((await fetch(`${agentBase}/v1/models`)).status, 401);

    // 3. Even with a valid agent token, admin/config/OAuth/CLI routes are 404 on the agent listener.
    const restrictedToken = signAgentToken(
      {
        v: 1,
        jti: "turn-jti-restricted",
        sub: "turn:trn_1",
        exp: Math.floor(Date.now() / 1000) + 600,
        mcp_tools: ["github_list_issues", "list_subagents"],
        mcp_targets: ["github"],
        first_party_control: true,
        models: ["allowed/model"],
      },
      signingKey,
    );
    const agentAuth = { authorization: `Bearer ${restrictedToken}` };

    for (const adminPath of [
      "/api/runtime",
      "/api/config/effective",
      "/api/config/resources/mcp.target",
      "/api/providers",
      "/internal/cli/mcp",
      "/internal/tokens/revoke",
    ]) {
      const res = await fetch(`${agentBase}${adminPath}`, { headers: agentAuth });
      assert.equal(res.status, 404, `Expected 404 on agent listener for ${adminPath}, got ${res.status}`);
    }

    // 4. Server-side MCP tool grant enforcement: omitting or spoofing x-nautionette-mcp-targets
    //    cannot expose disallowed tools or targets.
    const session = await mcpSession(`${agentBase}/mcp`, {
      ...agentAuth,
      // Attempt to spoof header to include workflows and backend.
      "x-nautionette-mcp-targets": "github,workflows,backend",
    });
    assert.equal(session.status, 200);
    const listed = await session.rpc("tools/list");
    const toolNames = new Set(listed.body.result.tools.map((t) => t.name));
    assert.deepEqual(
      toolNames,
      new Set([
        "github_list_issues",
        "backend_prepare_chat_output",
        "backend_list_callable_agents",
      ]),
    );
    assert.ok(!toolNames.has("github_delete_repo"));
    assert.ok(!toolNames.has("backend_put_mcp_server"));
    assert.ok(!toolNames.has("backend_system_status"));
    assert.ok(!toolNames.has("workflows_write_workflow"));

    // Allowed tool succeeds.
    const allowedCall = await session.rpc("tools/call", { name: "github_list_issues", arguments: {} });
    assert.equal(allowedCall.body.result.content[0].text, "called:github:list_issues");

    // Disallowed tool on an allowed target is blocked by the gateway.
    const deniedSameTarget = await session.rpc("tools/call", { name: "github_delete_repo", arguments: {} });
    assert.equal(deniedSameTarget.body.error.code, -32602);

    // Disallowed tool on backend or workflows is blocked by the gateway.
    const deniedBackend = await session.rpc("tools/call", { name: "backend_put_mcp_server", arguments: {} });
    assert.equal(deniedBackend.body.error.code, -32602);
    const deniedWorkflow = await session.rpc("tools/call", { name: "workflows_write_workflow", arguments: {} });
    assert.equal(deniedWorkflow.body.error.code, -32602);
    await session.close();

    // 5. Agent model allowlist enforcement.
    const modelsRes = await fetch(`${agentBase}/v1/models`, { headers: agentAuth });
    assert.equal(modelsRes.status, 200);
    const modelsPayload = await modelsRes.json();
    assert.deepEqual(modelsPayload.data.map((m) => m.id), ["allowed/model"]);

    const deniedModelRes = await fetch(`${agentBase}/v1/chat/completions`, {
      method: "POST",
      headers: { ...agentAuth, "content-type": "application/json" },
      body: JSON.stringify({ model: "forbidden/model", messages: [{ role: "user", content: "hi" }] }),
    });
    assert.equal(deniedModelRes.status, 403);

    // 6. Worker token can access /mcp on the data plane, never admin routes.
    const workerSession = await mcpSession(`${agentBase}/mcp`, {
      authorization: `Bearer ${workerToken}`,
    });
    assert.equal(workerSession.status, 200);
    const workerList = await workerSession.rpc("tools/list");
    assert.ok(workerList.body.result.tools.some((t) => t.name === "workflows_write_workflow"));
    await workerSession.close();

    // 7. Immediate token revocation invalidates an active agent token before exp.
    const revokeRes = await fetch(`${adminBase}/internal/tokens/revoke`, {
      method: "POST",
      headers: adminHeaders,
      body: JSON.stringify({ jti: "turn-jti-restricted", exp: Math.floor(Date.now() / 1000) + 600 }),
    });
    assert.equal(revokeRes.status, 200);
    assert.equal((await fetch(`${agentBase}/v1/models`, { headers: agentAuth })).status, 401);
  } finally {
    await gw.close();
    await Promise.all([backendMcp.close(), workflowsMcp.close(), githubMcp.close()]);
    rmSync(dir, { recursive: true, force: true });
  }
});
