import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { streamSimple } from "@earendil-works/pi-ai/api/pi-messages";
import { startGateway } from "../dist/index.js";
import { normalizeGeminiToolSchema } from "../dist/llm.js";

function withTempDir() {
  return mkdtempSync(join(tmpdir(), "denkzeug-gw-test-"));
}

test("pi-messages end-to-end streaming through gateway using real pi-ai client", async () => {
  const dir = withTempDir();
  // Mock OpenAI-compatible upstream server
  let receivedAuth = "";
  let receivedBody = null;
  const upstream = createServer((req, res) => {
    receivedAuth = String(req.headers.authorization || "");
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      receivedBody = JSON.parse(Buffer.concat(chunks).toString("utf8"));
      res.writeHead(200, { "content-type": "text/event-stream" });
      res.write(
        `data: ${JSON.stringify({
          id: "chatcmpl-test-1",
          object: "chat.completion.chunk",
          created: 1700000000,
          model: receivedBody.model,
          choices: [{ index: 0, delta: { role: "assistant", content: "Hello " }, finish_reason: null }],
        })}\n\n`,
      );
      res.write(
        `data: ${JSON.stringify({
          id: "chatcmpl-test-1",
          object: "chat.completion.chunk",
          created: 1700000000,
          model: receivedBody.model,
          choices: [{ index: 0, delta: { content: "pi-messages!" }, finish_reason: "stop" }],
          usage: { prompt_tokens: 12, completion_tokens: 4, total_tokens: 16 },
        })}\n\n`,
      );
      res.write("data: [DONE]\n\n");
      res.end();
    });
  });
  await new Promise((resolve) => upstream.listen(0, "127.0.0.1", resolve));
  const upstreamPort = upstream.address().port;

  const gw = await startGateway({
    port: 0,
    host: "127.0.0.1",
    healthPort: null,
    dbPath: join(dir, "gateway.db"),
    baselineTargets: [],
  });

  try {
    // Register a custom provider route pointing at our mock upstream
    const putRes = await fetch(`http://127.0.0.1:${gw.port}/api/config/resources/llm.model`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        resources: [
          {
            value: {
              id: "nautionette-custom",
              name: "custom/*",
              provider: { custom: { formats: [{ type: "completions" }] } },
              params: {
                apiKey: "sk-secret-upstream-key",
                host: `http://127.0.0.1:${upstreamPort}/v1`,
              },
              transformation: { model: 'llmRequest.model.stripPrefix("custom/")' },
            },
          },
        ],
      }),
    });
    assert.equal(putRes.status, 200);

    // Call gateway with pi-ai's real pi-messages client!
    const model = {
      id: "custom/my-model",
      name: "custom/my-model",
      api: "pi-messages",
      provider: "nautionette",
      baseUrl: `http://127.0.0.1:${gw.port}/v1`,
      reasoning: false,
      input: ["text"],
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      contextWindow: 128000,
      maxTokens: 4096,
    };
    const stream = streamSimple(
      model,
      {
        systemPrompt: "Be concise.",
        messages: [{ role: "user", content: "Say hi", timestamp: Date.now() }],
      },
      { apiKey: "gateway" },
    );

    const deltas = [];
    for await (const ev of stream) {
      if (ev.type === "text_delta") deltas.push(ev.delta);
    }
    const final = await stream.result();

    assert.equal(receivedAuth, "Bearer sk-secret-upstream-key");
    assert.equal(receivedBody.model, "my-model");
    assert.equal(deltas.join(""), "Hello pi-messages!");
    assert.equal(final.stopReason, "stop");
    assert.equal(final.responseModel, "my-model");
    assert.equal(final.usage.input, 12);
    assert.equal(final.usage.output, 4);

    // Also verify /v1/chat/completions compatibility endpoint
    const chatRes = await fetch(`http://127.0.0.1:${gw.port}/v1/chat/completions`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({
        model: "custom/my-model",
        stream: false,
        messages: [{ role: "user", content: "Ping" }],
      }),
    });
    assert.equal(chatRes.status, 200);
    const chatJson = await chatRes.json();
    assert.equal(chatJson.choices[0].message.content, "Hello pi-messages!");
    assert.equal(chatJson.model, "my-model");
  } finally {
    await gw.close();
    await new Promise((resolve) => upstream.close(resolve));
    rmSync(dir, { recursive: true, force: true });
  }
});

test("pi-messages passes extended effort to newly discovered OpenRouter and Copilot models", async () => {
  const dir = withTempDir();
  const requests = [];
  const upstream = createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
    requests.push(body);
    res.writeHead(200, { "content-type": "text/event-stream" });
    res.end(`data: ${JSON.stringify({
      id: "chatcmpl-effort", object: "chat.completion.chunk", created: 1700000000, model: body.model,
      choices: [{ index: 0, delta: { role: "assistant", content: "Hi" }, finish_reason: "stop" }],
    })}\n\ndata: [DONE]\n\n`);
  });
  await new Promise(resolve => upstream.listen(0, "127.0.0.1", resolve));
  const gw = await startGateway({ port: 0, host: "127.0.0.1", healthPort: null, dbPath: join(dir, "gateway.db"), baselineTargets: [] });
  try {
    const base = `http://127.0.0.1:${gw.port}`;
    const config = await fetch(`${base}/api/config/resources/llm.model`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ resources: ["openrouter", "copilot"].map(provider => ({ value: {
        id: `test-${provider}`, name: `${provider}/*`, provider,
        params: { apiKey: "test", host: `http://127.0.0.1:${upstream.address().port}/v1` },
      } })) }),
    });
    assert.equal(config.status, 200);
    for (const [provider, effort] of [["openrouter", "xhigh"], ["copilot", "max"]]) {
      for (const reasoning of [effort, undefined]) {
        const response = await fetch(`${base}/v1/messages`, {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ model: `${provider}/unlisted-test-model`,
            context: { messages: [{ role: "user", content: "Hi", timestamp: 0 }] }, options: { reasoning } }),
        });
        assert.match(await response.text(), /"type":"done"/);
      }
    }
    assert.equal(requests.length, 4);
    assert.deepEqual(requests[0].reasoning, { effort: "xhigh" });
    assert.deepEqual(requests[1].reasoning, { effort: "none" }); // Existing OpenRouter adapter default.
    assert.equal(requests[2].reasoning_effort, "max");
    assert.equal(requests[3].reasoning_effort, undefined);
    const off = await fetch(`${base}/v1/messages`, {
      method: "POST",
      headers: { "content-type": "application/json", "x-denkzeug-explicit-off": "1" },
      body: JSON.stringify({ model: "copilot/unlisted-test-model",
        context: { messages: [{ role: "user", content: "Hi", timestamp: 0 }] } }),
    });
    assert.match(await off.text(), /"type":"done"/);
    assert.equal(requests[4].reasoning_effort, "none");
    const title = await fetch(`${base}/v1/chat/completions`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ model: "copilot/unlisted-test-model", reasoning_effort: "high",
        messages: [{ role: "user", content: "Write a title" }] }),
    });
    assert.equal(title.status, 200);
    assert.equal(requests[5].reasoning_effort, "high");
  } finally {
    await gw.close();
    await new Promise(resolve => upstream.close(resolve));
    rmSync(dir, { recursive: true, force: true });
  }
});

test("legacy agentgateway.db migration imports resources and strips old glue wrappers", async () => {
  const dir = withTempDir();
  const legacyPath = join(dir, "agentgateway.db");
  const legacyDb = new DatabaseSync(legacyPath);
  legacyDb.exec(`
    CREATE TABLE agw_config_resources (
      kind TEXT NOT NULL,
      id TEXT NOT NULL,
      value TEXT NOT NULL
    );
  `);
  legacyDb
    .prepare("INSERT INTO agw_config_resources (kind, id, value) VALUES (?, ?, ?)")
    .run(
      "mcp.target",
      "brave",
      JSON.stringify({
        name: "brave",
        stdio: {
          cmd: "/app/stdio_supervisor.py",
          args: ["brave", "--", "npx", "-y", "@brave/brave-search-mcp-server@2.2.0", "--transport", "stdio"],
          env: { BRAVE_API_KEY: "test-key" },
        },
        condition:
          'mcp.target.name == "backend" || !("x-nautionette-mcp-targets" in request.headers) || mcp.target.name in request.headers["x-nautionette-mcp-targets"].split(",")',
      }),
    );
  legacyDb
    .prepare("INSERT INTO agw_config_resources (kind, id, value) VALUES (?, ?, ?)")
    .run(
      "llm.model",
      "nautionette-openrouter",
      JSON.stringify({
        id: "nautionette-openrouter",
        name: "*",
        provider: "openrouter",
        params: { apiKey: "sk-or-migrated" },
      }),
    );
  legacyDb.close();

  const gw = await startGateway({
    port: 0,
    host: "127.0.0.1",
    healthPort: null,
    dbPath: join(dir, "gateway.db"),
    legacyDbPath: legacyPath,
    baselineTargets: [],
  });

  try {
    const mcpTargets = gw.store.list("mcp.target");
    assert.equal(mcpTargets.length, 1);
    assert.equal(mcpTargets[0].value.stdio.cmd, "npx");
    assert.deepEqual(mcpTargets[0].value.stdio.args, [
      "-y",
      "@brave/brave-search-mcp-server@2.2.0",
      "--transport",
      "stdio",
    ]);
    assert.equal(mcpTargets[0].value.condition, undefined);

    const llmModels = gw.store.list("llm.model");
    assert.equal(llmModels.length, 1);
    assert.equal(llmModels[0].value.params.apiKey, "sk-or-migrated");
  } finally {
    await gw.close();
    rmSync(dir, { recursive: true, force: true });
  }
});

test("normalizeGeminiToolSchema rewrites array+string unions with sibling items", () => {
  const input = {
    type: "object",
    properties: {
      tags: { type: ["array", "string"], items: { type: "string" } },
      nullable: { type: ["array", "null"], items: { type: "number" } },
    },
  };
  const out = normalizeGeminiToolSchema(input);
  assert.deepEqual(out.properties.tags, {
    anyOf: [{ type: "array", items: { type: "string" } }, { type: "string" }],
  });
  assert.deepEqual(out.properties.nullable, {
    type: ["array", "null"],
    items: { type: "number" },
  });
});

test("GET /api/providers exposes all 43 built-in pi-ai providers including Codex OAuth and cloud providers", async () => {
  const dir = withTempDir();
  const gw = await startGateway({
    port: 0,
    host: "127.0.0.1",
    healthPort: null,
    dbPath: join(dir, "gateway.db"),
    baselineTargets: [],
  });
  try {
    const res = await fetch(`http://127.0.0.1:${gw.port}/api/providers`);
    assert.equal(res.status, 200);
    const { providers } = await res.json();
    assert.ok(providers.length >= 40, `expected >= 40 built-in providers, got ${providers.length}`);
    const byId = Object.fromEntries(providers.map((p) => [p.id, p]));

    assert.equal(byId["openai-codex"].supports_oauth, true);
    assert.equal(byId["openai-codex"].supports_api_key, false);
    assert.equal(byId["github-copilot"].supports_oauth, true);
    assert.equal(byId["anthropic"].supports_oauth, true);
    assert.equal(byId["google"].supports_api_key, true);
    assert.ok(byId["amazon-bedrock"].extra_fields.some((f) => f.env === "AWS_REGION"));
    assert.ok(byId["azure"].extra_fields.some((f) => f.env === "AZURE_OPENAI_BASE_URL"));
    assert.ok(byId["google-vertex"].extra_fields.some((f) => f.env === "GOOGLE_CLOUD_PROJECT"));
    assert.ok(byId["cloudflare-ai-gateway"].extra_fields.some((f) => f.env === "CLOUDFLARE_GATEWAY_ID"));
    assert.ok(byId["cloudflare-workers-ai"].extra_fields.some((f) => f.env === "CLOUDFLARE_ACCOUNT_ID"));

    const codexModelsRes = await fetch(`http://127.0.0.1:${gw.port}/api/providers/openai-codex/models`);
    assert.equal(codexModelsRes.status, 200);
    const codexModels = await codexModelsRes.json();
    assert.ok(Array.isArray(codexModels.data) && codexModels.data.length > 0);
  } finally {
    await gw.close();
    rmSync(dir, { recursive: true, force: true });
  }
});
