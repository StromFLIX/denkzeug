import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { streamSimple } from "@earendil-works/pi-ai/api/pi-messages";
import { startGateway } from "../dist/index.js";
import { createUpstreamTelemetry, providerErrorFields } from "../dist/upstream-telemetry.js";

const traceId = "a".repeat(32);
const parentSpanId = "b".repeat(16);
const traceparent = `00-${traceId}-${parentSpanId}-01`;

async function listen(handler) {
  const server = createServer(handler);
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  return {
    url: `http://127.0.0.1:${server.address().port}`,
    close: () => new Promise(resolve => server.close(resolve)),
  };
}

for (const [api, upstreamModel] of [
  ["openai-responses", "gpt-6.1-sol"],
  ["openai-completions", "gemini-4-hydrogen"],
  ["anthropic-messages", "claude-haiku-5.5"],
]) {
  test(`gateway captures bytes and response status for ${api} without exporting content`, async () => {
    const dir = mkdtempSync(join(tmpdir(), "denkzeug-gw-telemetry-"));
    const exports = [];
    const upstreamBodies = [];
    const prompt = "DISTINCT_PROMPT é🔧";
    const image = Buffer.from("DISTINCT_IMAGE").toString("base64");
    const imageUrl = `data:image/png;base64,${image}`;
    const upstream = await listen(async (req, res) => {
      const parts = [];
      for await (const part of req) parts.push(part);
      upstreamBodies.push(Buffer.concat(parts));
      res.writeHead(408, { "content-type": "application/json" });
      res.end(JSON.stringify({ error: { code: "user_request_timeout", param: "reasoning_effort", message: "DISTINCT_ERROR_BODY" } }));
    });
    const collector = await listen(async (req, res) => {
      assert.equal(req.url, "/v1/traces");
      const parts = [];
      for await (const part of req) parts.push(part);
      exports.push(Buffer.concat(parts).toString());
      res.end("{}");
    });
    const env = { OTEL_SDK_DISABLED: "false", OTEL_EXPORTER_OTLP_ENDPOINT: collector.url };
    const saved = Object.fromEntries(Object.keys(env).map(key => [key, process.env[key]]));
    Object.assign(process.env, env);
    let gateway;
    try {
      gateway = await startGateway({ port: 0, host: "127.0.0.1", dbPath: join(dir, "db"), baselineTargets: [] });
      const baseUrl = `http://127.0.0.1:${gateway.port}/v1`;
      const config = await fetch(new URL("/api/config/resources/llm.model", baseUrl), {
        method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ resources: [{ value: {
          id: "fixture", name: "copilot/*", provider: "copilot",
          params: { apiKey: "DISTINCT_CREDENTIAL", host: upstream.url },
          transformation: { model: 'llmRequest.model.stripPrefix("copilot/")' },
        } }] }),
      });
      assert.equal(config.status, 200);
      const model = {
        id: `copilot/${upstreamModel}`, name: "fixture", api: "pi-messages", provider: "nautionette", baseUrl,
        reasoning: false, input: ["text", "image"], cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
        contextWindow: 128000, maxTokens: 4096,
      };
      const message = await streamSimple(model, { messages: [{ role: "user", timestamp: Date.now(), content: [
        { type: "text", text: prompt }, { type: "image", mimeType: "image/png", data: image },
      ] }] }, { apiKey: "gateway", headers: { traceparent } }).result();
      assert.equal(message.stopReason, "error");
      assert.match(message.errorMessage, /DISTINCT_ERROR_BODY/);
      // The diagnostic must also travel when the turn isn't sampled. Only the
      // first request should produce a trace, so leave traceparent off here.
      const unsampled = await fetch(`${baseUrl}/messages`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ model: model.id, context: { messages: [{ role: "user", timestamp: Date.now(), content: "Check" }] } }),
      });
      const lines = (await unsampled.text()).split("\n").filter(line => line.startsWith("data: "));
      const event = JSON.parse(lines.at(-1).slice(6));
      assert.deepEqual(event.modelDiagnostic, {
        provider: "copilot", api, upstream_status: 408, code: "user_request_timeout", field: "reasoning_effort",
        ...(api === "anthropic-messages" ? { effective_thinking: "disabled" } : {}),
      });
    } finally {
      for (const [key, value] of Object.entries(saved)) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
      await gateway?.close();
      await Promise.all([upstream.close(), collector.close()]);
      rmSync(dir, { recursive: true, force: true });
    }
    assert.equal(upstreamBodies.length, 2);
    assert.match(upstreamBodies[0].toString(), /DISTINCT_PROMPT/);
    assert.equal(exports.length, 1);
    for (const privateValue of ["DISTINCT_PROMPT", image, "DISTINCT_ERROR_BODY", "DISTINCT_CREDENTIAL"]) {
      assert.equal(exports[0].includes(privateValue), false);
    }
    const [span] = JSON.parse(exports[0]).resourceSpans[0].scopeSpans[0].spans;
    const attrs = Object.fromEntries(span.attributes.map(({ key, value }) => [key, Object.values(value)[0]]));
    assert.equal(span.name, "gateway.llm.upstream");
    assert.equal(span.traceId, traceId);
    assert.equal(span.parentSpanId, parentSpanId);
    assert.equal(span.status.code, 2);
    assert.equal(attrs["http.request.body.size"], String(upstreamBodies[0].length));
    assert.equal(attrs["http.response.status_code"], "408");
    assert.match(attrs["denkzeug.upstream.response_headers_ms"], /^\d+$/);
    assert.equal(attrs["denkzeug.upstream.error_code"], "user_request_timeout");
    assert.equal(attrs["denkzeug.upstream.error_field"], "reasoning_effort");
    assert.equal(attrs["denkzeug.upstream.provider"], "copilot");
    assert.equal(attrs["gen_ai.request.model"], upstreamModel);
    assert.equal(attrs["denkzeug.upstream.api"], api);
    assert.equal(attrs["denkzeug.upstream.request.image_count"], "1");
    assert.equal(attrs["denkzeug.upstream.request.image_bytes"], String(api === "anthropic-messages" ? image.length : imageUrl.length));
  });
}

test("provider diagnostic extracts only bounded code and protocol field names", () => {
  assert.deepEqual(providerErrorFields('400 {"error":{"code":"invalid_request_body","param":"tools[0].function.parameters","message":"private"}}'), {
    code: "invalid_request_body", field: "tools[0].function.parameters",
  });
  assert.deepEqual(providerErrorFields('400 {"error":{"code":"Bearer secret","param":"tools[0].function.parameters.properties.private_name"}}'), {});
  assert.deepEqual(providerErrorFields('400 malformed'), {});
});

test("gateway does not export spans for disabled, missing or unsampled trace contexts", async () => {
  let sends = 0;
  const send = async () => { sends++; return new Response(); };
  const config = { OTEL_EXPORTER_OTLP_ENDPOINT: "http://collector.test" };
  const route = { provider: "custom", model: "fixture", api: "openai-responses" };
  const disabled = createUpstreamTelemetry(config, send);
  assert.equal(disabled.begin({ headers: { traceparent } }, route), undefined);
  await disabled.close();
  const enabled = createUpstreamTelemetry({ ...config, OTEL_SDK_DISABLED: "false" }, send);
  for (const header of [undefined, "bad", traceparent.replace(/01$/, "00")]) {
    assert.equal(enabled.begin({ headers: { traceparent: header } }, route), undefined);
  }
  await enabled.close();
  assert.equal(sends, 0);
});
