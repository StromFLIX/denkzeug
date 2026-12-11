import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { once } from "node:events";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { zstdDecompressSync } from "node:zlib";
import OpenAI from "openai";
import { streamSimple } from "@earendil-works/pi-ai/api/pi-messages";
import { startGateway } from "../dist/index.js";

const schema = {
  type: "object", properties: { answer: { type: "integer" } }, required: ["answer"], additionalProperties: false,
};
const config = { name: "answer", description: "One answer", strict: true, schema };
const chatFormat = { type: "json_schema", json_schema: config };
const responsesFormat = { type: "json_schema", ...config };
const json = '{"answer":42}';
const messages = [{ role: "user", content: "Return JSON" }];

function chatUpstream(res, body) {
  const chunks = body.model === "refusal" ? [{ refusal: "Cannot comply" }] :
    body.model === "filtered" ? [] :
    body.model === "malformed" ? [{ content: "not JSON" }] :
    body.model === "array" ? [{ content: "[]" }] :
    body.model === "length" ? [{ content: '{"answer":' }] :
    [{ content: '{"answer":' }, { content: "42}" }];
  const send = (delta, finish_reason) => res.write(`data: ${JSON.stringify({
    id: "chatcmpl-upstream", object: "chat.completion.chunk", created: 1, model: body.model,
    choices: [{ index: 0, delta, finish_reason }],
    usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15, prompt_tokens_details: { cached_tokens: 2 } },
  })}\n\n`);
  for (const delta of chunks) send(delta, null);
  if (body.model !== "broken") send({}, body.model === "length" ? "length" : body.model === "filtered" ? "content_filter" : "stop");
  res.end("data: [DONE]\n\n");
}

function responsesUpstream(res, body) {
  const reason = body.model.endsWith("length") ? "max_output_tokens" : body.model.endsWith("filtered") ? "content_filter" : null;
  const status = reason ? "incomplete" : "completed";
  const kind = body.model.endsWith("refusal") ? "refusal" : "output_text";
  const value = kind === "refusal" ? "Cannot comply" : status === "incomplete" ? '{"answer":' : json;
  const item = { id: "msg_upstream", type: "message", role: "assistant", status: "in_progress", content: [] };
  const doneItem = { ...item, status, content: [kind === "refusal" ? { type: kind, refusal: value } : { type: kind, text: value, annotations: [] }] };
  const id = "resp_upstream";
  const send = (type, data) => res.write(`event: ${type}\ndata: ${JSON.stringify({ type, ...data })}\n\n`);
  send("response.created", { response: { id, status: "in_progress", output: [] } });
  const withNotes = body.model === "notes" || body.model === "notes-final-only" || body.input?.some?.(item => item.role === "user" && JSON.stringify(item).includes("Check staging"));
  let outputIndex = 0;
  if (withNotes) {
    const note = { id: "rs_upstream", type: "reasoning", summary: [] };
    send("response.output_item.added", { output_index: outputIndex, item: note });
    send("response.reasoning_text.delta", { output_index: outputIndex, item_id: note.id, delta: "private reasoning" });
    if (body.model !== "notes-final-only") {
      for (const delta of ["**Review**\n\n", "Check staging."]) {
        send("response.reasoning_summary_text.delta", { output_index: outputIndex, summary_index: 0, item_id: note.id, delta });
      }
    }
    send("response.output_item.done", { output_index: outputIndex++, item: { ...note,
      summary: [{ type: "summary_text", text: "**Review**\n\nCheck staging." }], encrypted_content: "opaque-replay-token",
    } });
  }
  send("response.output_item.added", { output_index: outputIndex, item });
  if (!body.model.endsWith("final-only") || withNotes) {
    send(`response.${kind}.delta`, { output_index: outputIndex, content_index: 0, item_id: item.id, delta: value });
  }
  send("response.output_item.done", { output_index: outputIndex, item: doneItem });
  if (body.model.endsWith("failed")) {
    send("response.failed", { response: { id, status: "failed", error: { code: "server_error", message: "Upstream failed" } } });
    res.end();
    return;
  }
  send(`response.${status}`, { response: {
    id, status, output: [doneItem],
    incomplete_details: reason ? { reason } : null,
    usage: { input_tokens: 10, output_tokens: 5, total_tokens: 15, input_tokens_details: { cached_tokens: 2 } },
  } });
  res.end();
}

async function fixture(t) {
  const requests = [];
  const dir = mkdtempSync(join(tmpdir(), "denkzeug-compat-"));
  const upstream = createServer(async (req, res) => {
    // Avoid waiting for undici's idle connection timeout during fixture teardown.
    res.setHeader("connection", "close");
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const bytes = Buffer.concat(chunks);
    const body = JSON.parse((req.headers["content-encoding"] === "zstd" ? zstdDecompressSync(bytes) : bytes).toString("utf8"));
    requests.push({ path: req.url, body });
    if (body.model === "hold") {
      res.writeHead(200, { "content-type": "text/event-stream" });
      res.flushHeaders();
      return;
    }
    if (body.model === "unsupported") {
      res.writeHead(400, { "content-type": "application/json" });
      res.end(JSON.stringify({ error: { message: "response_format is not supported on this model" } }));
      return;
    }
    res.writeHead(200, { "content-type": "text/event-stream" });
    if (new URL(req.url, "http://upstream").pathname.endsWith("/responses")) responsesUpstream(res, body);
    else chatUpstream(res, body);
  });
  // Codex tries WebSocket first; exercise its normal SSE fallback in this fixture.
  upstream.on("upgrade", (_req, socket) => socket.end("HTTP/1.1 426 Upgrade Required\r\nConnection: close\r\nContent-Length: 0\r\n\r\n"));
  upstream.listen(0, "127.0.0.1");
  await once(upstream, "listening");
  const gw = await startGateway({ port: 0, host: "127.0.0.1", healthPort: null, dbPath: join(dir, "gateway.db"), baselineTargets: [] });
  t.after(async () => {
    gw.server.closeAllConnections();
    upstream.closeAllConnections();
    await gw.close();
    await new Promise(resolve => upstream.close(resolve));
    rmSync(dir, { recursive: true, force: true });
  });
  const baseURL = `http://127.0.0.1:${gw.port}/v1`;
  const host = `http://127.0.0.1:${upstream.address().port}/v1`;
  // Codex is OAuth-only in the pinned registry. Seed a fake unexpired credential in the isolated DB.
  const access = `test.${Buffer.from(JSON.stringify({ "https://api.openai.com/auth": { chatgpt_account_id: "test" } })).toString("base64url")}.test`;
  gw.store.getDatabase().prepare("INSERT INTO credentials VALUES (?, ?, ?)").run("openai-codex", JSON.stringify({
    type: "oauth", access, refresh: "unused", expires: Date.now() + 3_600_000, accountId: "test",
  }), Date.now());
  const result = await fetch(`http://127.0.0.1:${gw.port}/api/config/resources/llm.model`, {
    method: "PUT", headers: { "content-type": "application/json" },
    body: JSON.stringify({ resources: ["custom", "openai", "openrouter", "anthropic", "copilot", "azure", "openai-codex"].map(provider => ({ value: {
      id: `test-${provider}`, name: `${provider}/*`, provider,
      params: provider === "openai-codex" ? { host } : { host, apiKey: "test" },
    } })) }),
  });
  assert.equal(result.status, 200);
  const post = (endpoint, body, signal) => fetch(`${baseURL}/${endpoint}`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body), signal,
  });
  return { requests, upstream, post, baseURL, client: new OpenAI({ baseURL, apiKey: "gateway", maxRetries: 0 }) };
}

function events(sse) {
  return sse.trim().split("\n\n").map(frame => {
    const lines = frame.split("\n");
    const data = lines.find(line => line.startsWith("data: ")).slice(6);
    if (data === "[DONE]") return data;
    const payload = JSON.parse(data);
    if (lines[0].startsWith("event: ")) assert.equal(lines[0].slice(7), payload.type);
    return payload;
  });
}

test("Pi receives only provider summaries as displayable model notes, including final-only summaries", async t => {
  const { baseURL } = await fixture(t);
  for (const id of ["openai/notes", "openai/notes-final-only", "openai-codex/gpt-6-astra", "copilot/gpt-6-sol", "custom/plain"]) {
    const stream = streamSimple({
      id, name: id, api: "pi-messages", provider: "nautionette", baseUrl: baseURL,
      reasoning: true, input: ["text"], contextWindow: 32000, maxTokens: 4096,
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
    }, { messages: [{ role: "user", content: "Check staging", timestamp: 0 }] }, { apiKey: "gateway" });
    const updates = [];
    let finalAnswerStarted = false;
    for await (const event of stream) {
      if (event.modelNotes) {
        assert.ok(event.modelNotes.every(note => !/private reasoning|opaque-replay-token/.test(note.text)));
        assert.ok(!finalAnswerStarted);
        updates.push(...event.modelNotes);
      }
      if (event.type === "text_delta") finalAnswerStarted = true;
    }
    const expected = [];
    if (!id.startsWith("custom/") && !id.endsWith("final-only")) expected.push({ id: "0", text: "**Review**\n\n" }, { id: "0", text: "Check staging." });
    if (!id.startsWith("custom/")) expected.push({ id: "0", text: "**Review**\n\nCheck staging.", replace: true });
    assert.deepEqual(updates, expected, id);
    const final = await stream.result();
    assert.equal(final.stopReason, "stop");
    assert.equal(final.content.at(-1).text, json);
    assert.ok(!final.content.some(block => "modelNotes" in block));
  }
});

test("routes structured formats using the actual upstream API, independent of the client endpoint", async t => {
  const { requests, client } = await fixture(t);
  for (const model of ["custom/plain", "openai/gpt-4o", "copilot/gpt-6-astra", "copilot/gemini-4-carbon", "openrouter/google/gemini-2.5-flash", "azure/gpt-4o", "openai-codex/gpt-6-astra"]) {
    const response = await client.chat.completions.parse({ model, messages, response_format: chatFormat });
    assert.deepEqual(response.choices[0].message.parsed, { answer: 42 });
    const { path, body } = requests.at(-1);
    if (["openai/gpt-4o", "copilot/gpt-6-astra", "azure/gpt-4o", "openai-codex/gpt-6-astra"].includes(model)) {
      assert.match(path, /^\/v1\/(?:codex\/)?responses(?:\?api-version=v1)?$/);
      assert.deepEqual(body.text.format, responsesFormat);
      assert.equal(body.response_format, undefined);
      if (model.startsWith("openai-codex/")) assert.equal(body.text.verbosity, "low");
    } else {
      assert.equal(path, "/v1/chat/completions");
      assert.deepEqual(body.response_format, chatFormat);
      assert.equal(body.text, undefined);
      if (model.startsWith("openrouter/")) assert.equal(body.provider.require_parameters, true);
    }
    assert.equal(response.usage.prompt_tokens, 10);
  }
  const response = await client.responses.parse({
    model: "custom/plain", instructions: "Be concise", input: [{ role: "user", content: [{ type: "input_text", text: "Return JSON" }] }],
    text: { format: { ...responsesFormat, strict: false } },
  });
  assert.deepEqual(response.output_parsed, { answer: 42 });
  assert.equal(response.usage.input_tokens, 10);
  assert.deepEqual(requests.at(-1).body.response_format, { ...chatFormat, json_schema: { ...config, strict: false } });
  assert.equal(requests.at(-1).body.messages[0].content, "Be concise");
  assert.equal(requests.at(-1).body.messages[1].content, "Return JSON");
});

test("rejects malformed, misplaced, or unsupported structured parameters before calling upstream", async t => {
  const { requests, post } = await fixture(t);
  const chat = { model: "custom/plain", messages };
  const responses = { model: "openai/gpt-4o", input: "JSON" };
  for (const [endpoint, body, param, code] of [
    ["chat/completions", { ...chat, response_format: null }, "response_format", "invalid_request"],
    ["chat/completions", { ...chat, response_format: { type: "json_schema" } }, "response_format.json_schema", "invalid_request"],
    ["chat/completions", { ...chat, response_format: { ...chatFormat, json_schema: { ...config, strict: "true" } } }, "response_format.json_schema.strict", "invalid_request"],
    ["chat/completions", { ...chat, response_format: chatFormat, n: 2 }, "n", "unsupported_parameter"],
    ["chat/completions", { ...chat, response_format: chatFormat, tool_choice: "required" }, "response_format", "unsupported_parameter"],
    ["chat/completions", { ...chat, response_format: chatFormat, modalities: ["text", "audio"] }, "modalities", "unsupported_parameter"],
    ["chat/completions", { ...chat, response_format: chatFormat, messages: [{ role: "user", content: [{ type: "image_url", image_url: { url: "https://example.com/image.jpg" } }] }] }, "messages", "unsupported_parameter"],
    ["chat/completions", { ...chat, text: { format: responsesFormat } }, "text.format", "unsupported_parameter"],
    ["chat/completions", { ...chat, model: "anthropic/claude-test", response_format: chatFormat, stream: true }, "response_format", "unsupported_parameter"],
    ["responses", { ...responses, model: "anthropic/claude-test", text: { format: responsesFormat } }, "text.format", "unsupported_parameter"],
    ["responses", { ...responses, response_format: chatFormat }, "response_format", "unsupported_parameter"],
    ["responses", { ...responses, text: { format: { type: "json_schema", name: "bad name", schema } } }, "text.format.name", "invalid_request"],
    ["responses", { ...responses, text: { format: { type: "json_schema", name: "ok", schema: [] } } }, "text.format.schema", "invalid_request"],
    ["responses", { ...responses, stream: "true" }, "stream", "invalid_request"],
    ["responses", { ...responses, stream: true, tools: [{ type: "web_search" }] }, "tools", "unsupported_parameter"],
    ["responses", { ...responses, stream: true, previous_response_id: "resp_previous" }, "previous_response_id", "unsupported_parameter"],
    ["responses", { ...responses, stream: true, input: [{ type: "function_call_output", call_id: "call_1", output: "result" }] }, "input", "unsupported_parameter"],
  ]) {
    const response = await post(endpoint, body);
    assert.equal(response.status, 400, JSON.stringify(body));
    assert.match(response.headers.get("content-type"), /^application\/json/);
    const { error } = await response.json();
    assert.equal(error.param, param);
    assert.equal(error.code, code);
    assert.equal(error.type, "invalid_request_error");
  }
  assert.deepEqual(requests, []);
});

test("preserves plain responses and JSON mode; surfaces upstream rejection without falling back", async t => {
  const { requests, post } = await fixture(t);
  for (const [endpoint, model, input, content] of [
    ["chat/completions", "custom/plain", { messages, response_format: { type: "text" } }, payload => payload.choices[0].message.content],
    ["responses", "openai/gpt-4o", { input: { legacy: true }, stream: false }, payload => payload.output[0].content[0].text],
  ]) {
    const response = await post(endpoint, { model, ...input });
    assert.equal(response.status, 200);
    assert.equal(content(await response.json()), json);
    assert.equal(requests.at(-1).body.response_format, undefined);
    assert.equal(requests.at(-1).body.text?.format, undefined);
  }
  const format = { type: "json_object" };
  const valid = await post("responses", { model: "openai/gpt-4o", input: "JSON", text: { format } });
  assert.equal(valid.status, 200);
  assert.deepEqual(requests.at(-1).body.text.format, format);
  for (const [model, code] of [["array", "invalid_structured_output"], ["malformed", "invalid_structured_output"], ["unsupported", "upstream_model_error"]]) {
    const before = requests.length;
    const response = await post("chat/completions", { model: `custom/${model}`, messages, response_format: format });
    assert.equal(response.status, 502);
    const { error } = await response.json();
    assert.equal(error.code, code);
    if (model === "unsupported") assert.match(error.message, /response_format is not supported/);
    assert.equal(requests.length, before + 1);
    assert.deepEqual(requests.at(-1).body.response_format, format);
  }
});

test("streams Responses lifecycle and structured output that the official OpenAI SDK can parse", async t => {
  const { client, post } = await fixture(t);
  for (const model of ["custom/plain", "openai/gpt-test", "openai/gpt-final-only"]) {
    const deltas = [];
    const stream = client.responses.stream({ model, input: "Return JSON", text: { format: responsesFormat } });
    for await (const event of stream) if (event.type === "response.output_text.delta") deltas.push(event.delta);
    const final = await stream.finalResponse();
    assert.equal(deltas.join(""), json);
    assert.equal(final.status, "completed");
    assert.equal(final.output_text, json);
    assert.deepEqual(final.output_parsed, { answer: 42 });
  }
  const response = await post("responses", { model: "custom/plain", input: "JSON", stream: true });
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-type"), /^text\/event-stream/);
  const frames = events(await response.text());
  assert.deepEqual(frames.map(f => f.type), [
    "response.created", "response.in_progress", "response.output_item.added", "response.content_part.added",
    "response.output_text.delta", "response.output_text.delta", "response.output_text.done", "response.content_part.done",
    "response.output_item.done", "response.completed",
  ]);
  assert.deepEqual(frames.map(f => f.sequence_number), frames.map((_, i) => i));
  assert.equal(frames[0].response.id, frames.at(-1).response.id);
  assert.equal(frames[4].item_id, frames.at(-1).response.output[0].id);
  assert.deepEqual(frames[8].item, frames.at(-1).response.output[0]);
});

test("structured streams distinguish refusal, truncation, invalid JSON, and upstream stream failure", async t => {
  const { post, client } = await fixture(t);
  for (const model of ["custom/refusal", "openai/gpt-refusal"]) {
    const stream = client.responses.stream({ model, input: "JSON", text: { format: responsesFormat } });
    let refusal = "";
    for await (const frame of stream) if (frame.type === "response.refusal.delta") refusal += frame.delta;
    assert.equal(refusal, "Cannot comply");
    assert.deepEqual((await stream.finalResponse()).output[0].content[0], { type: "refusal", refusal });
    const chat = await client.chat.completions.parse({ model, messages, response_format: chatFormat });
    assert.equal(chat.choices[0].message.refusal, refusal);
    assert.equal(chat.choices[0].message.parsed, null);
  }
  for (const model of ["custom/length", "openai/gpt-length", "custom/filtered", "openai/gpt-filtered"]) {
    for (const stream of [false, true]) {
      const response = await post("responses", { model, input: "JSON", stream, text: { format: responsesFormat } });
      const final = stream ? events(await response.text()).at(-1) : { type: "response.incomplete", response: await response.json() };
      assert.equal(final.type, "response.incomplete");
      assert.equal(final.response.status, "incomplete");
      assert.equal(final.response.incomplete_details.reason, model.endsWith("length") ? "max_output_tokens" : "content_filter");
      assert.equal(final.response.output[0].status, "incomplete");
    }
  }
  for (const [model, code] of [["custom/malformed", "invalid_structured_output"], ["custom/broken", "upstream_model_error"], ["custom/unsupported", "upstream_model_error"], ["openai/gpt-failed", "upstream_model_error"]]) {
    const response = await post("responses", { model, input: "JSON", stream: true, text: { format: responsesFormat } });
    const frames = events(await response.text());
    assert.equal(frames.at(-1).type, "response.failed");
    assert.equal(frames.at(-1).response.error.code, code);
    assert.ok(!frames.some(f => f.type === "response.completed"));
    if (model === "custom/malformed") assert.equal(frames.at(-1).response.output[0].status, "incomplete");
    if (model === "openai/gpt-failed") assert.match(frames.at(-1).response.error.message, /Upstream failed/);
  }
});

test("structured Chat streaming keeps the Chat SSE protocol on both upstream transports", async t => {
  const { post, requests } = await fixture(t);
  for (const model of ["custom/plain", "openai/gpt-test"]) {
    const response = await post("chat/completions", { model, messages, stream: true, response_format: chatFormat });
    const data = events(await response.text());
    assert.equal(data.at(-1), "[DONE]");
    assert.equal(data.at(-2).choices[0].finish_reason, "stop");
    assert.equal(data.slice(0, -1).map(f => f.choices[0].delta.content ?? "").join(""), json);
    assert.equal(requests.at(-1).body.stream, true);
  }
  const response = await post("chat/completions", { model: "custom/malformed", messages, stream: true, response_format: chatFormat });
  const data = events(await response.text());
  assert.equal(data.at(-1).error.code, "invalid_structured_output");
  assert.ok(!data.includes("[DONE]"));
});

test("disconnecting a Responses stream cancels the upstream request", { timeout: 5000 }, async t => {
  const { post, upstream } = await fixture(t);
  const controller = new AbortController();
  const upstreamRequest = once(upstream, "request");
  const response = await post("responses", { model: "custom/hold", input: "JSON", stream: true }, controller.signal);
  const [, upstreamResponse] = await upstreamRequest;
  assert.match(new TextDecoder().decode((await response.body.getReader().read()).value), /response.created/);
  const closed = once(upstreamResponse, "close");
  controller.abort();
  await closed;
});
