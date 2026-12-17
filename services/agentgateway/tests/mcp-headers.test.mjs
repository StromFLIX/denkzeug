import assert from "node:assert/strict";
import { once } from "node:events";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { startGateway } from "../dist/index.js";

async function serve(handler) {
  const server = createServer(handler);
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  return { server, url: `http://127.0.0.1:${server.address().port}` };
}

test("per-target HTTP headers reach the full MCP lifecycle without crossing a redirect", async (t) => {
  const seen = [];
  let redirected = 0;
  let redirect = false;
  const destination = await serve((_req, res) => {
    redirected++;
    res.writeHead(500).end();
  });
  const upstream = await serve(async (req, res) => {
    if (redirect) {
      res.writeHead(307, { location: destination.url + "/mcp" }).end();
      return;
    }
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const message = chunks.length ? JSON.parse(Buffer.concat(chunks).toString()) : {};
    seen.push({ method: message.method ?? req.method, headers: req.headers });
    const results = {
      initialize: { protocolVersion: "2025-06-18", capabilities: { tools: {} } },
      "tools/list": {
        tools: req.headers["x-mcp-toolsets"] === "actions"
          ? [{ name: "list_runs", inputSchema: { type: "object" } }]
          : [],
      },
      "tools/call": { content: [{ type: "text", text: "ok" }] },
    };
    if (!("id" in message)) {
      res.writeHead(204).end();
    } else {
      res.writeHead(200, {
        "content-type": "application/json",
        "mcp-session-id": "upstream-session",
      }).end(JSON.stringify({ jsonrpc: "2.0", id: message.id, result: results[message.method] }));
    }
  });
  const dir = mkdtempSync(join(tmpdir(), "denkzeug-mcp-headers-"));
  t.after(() => {
    upstream.server.close();
    destination.server.close();
    rmSync(dir, { recursive: true, force: true });
  });
  const gw = await startGateway({
    port: 0, host: "127.0.0.1", healthPort: null, baselineTargets: [],
    dbPath: join(dir, "gateway.db"),
  });
  try {
    const base = `http://127.0.0.1:${gw.port}`;
    const target = {
      name: "github",
      mcp: { host: upstream.url + "/mcp" },
      policies: {
        backendAuth: { key: { value: "upstream-token" } },
        requestHeaderModifier: { set: { "X-MCP-Toolsets": "actions", "X-API-Key": "custom-key" } },
      },
    };
    const put = async (kind, value) => {
      const result = await fetch(`${base}/api/config/resources/${kind}`, {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ resources: [{ value }] }),
      });
      assert.equal(result.status, 200);
    };
    await put("mcp.target", target);
    let session;
    const rpc = (path, method, params = {}) => fetch(base + path, {
      method: "POST",
      headers: {
        "content-type": "application/json",
        "x-api-key": "client-header-must-not-be-forwarded",
        ...(session ? { "mcp-session-id": session } : {}),
      },
      body: JSON.stringify({ jsonrpc: "2.0", id: 1, method, params }),
    });
    const params = { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "test", version: "1" } };
    const init = await rpc("/mcp", "initialize", params);
    assert.equal(init.status, 200);
    session = init.headers.get("mcp-session-id");
    const listing = await (await rpc("/mcp", "tools/list")).json();
    assert.deepEqual(listing.result.tools.map(tool => tool.name), ["github_list_runs"]);
    const call = await (await rpc("/mcp", "tools/call", { name: "github_list_runs" })).json();
    assert.equal(call.result.content[0].text, "ok");
    await fetch(base + "/mcp", { method: "DELETE", headers: { "mcp-session-id": session } });
    assert.deepEqual(seen.map(request => request.method), [
      "initialize", "notifications/initialized", "tools/list", "tools/call", "DELETE",
    ]);
    for (const { headers } of seen) {
      assert.equal(headers.authorization, "Bearer upstream-token");
      assert.equal(headers["x-mcp-toolsets"], "actions");
      assert.equal(headers["x-api-key"], "custom-key");
    }
    assert.equal(seen.at(-1).headers["mcp-session-id"], "upstream-session");

    redirect = true;
    session = null;
    await put("traffic.route", {
      name: "mcp-test-probe",
      matches: [{ path: { exact: "/probe" } }],
      backends: [{ mcp: { targets: [target] } }],
    });
    const failed = await rpc("/probe", "initialize", params);
    assert.equal(failed.status, 502);
    assert.equal(redirected, 0);
    assert.doesNotMatch(await failed.text(), /custom-key/);
  } finally {
    await gw.close();
  }
});
