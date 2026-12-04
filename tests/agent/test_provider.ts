import assert from "node:assert/strict";
import { test } from "node:test";
import { modelLimits } from "../../images/agent-sets/default/extensions/nautionette/model-limits.ts";

for (const [model, images] of [
  ["copilot/gpt-4o", undefined],
  ["copilot/claude-sonnet-5", "true"],
  ["copilot/gemini-3.5-flash", "true"],
  ["copilot/gpt-5", "true"],
  ["openai/gpt-4o-mini", "true"],
  ["anthropic/claude-sonnet-4", undefined],
  ["text-only/model", "false"],
]) {
  test(`${model} uses native pi-messages through the gateway with image support ${images}`, async () => {
    const originalModel = process.env.AGENT_MODEL;
    const originalImages = process.env.NAUTIONETTE_MODEL_IMAGES;
    const originalFetch = globalThis.fetch;
    const capabilityKeys = ['NAUTIONETTE_MODEL_API', 'NAUTIONETTE_MODEL_LIMITS', 'NAUTIONETTE_MODEL_REASONING', 'NAUTIONETTE_REASONING_EFFORT'];
    const originalCapabilities = Object.fromEntries(capabilityKeys.map((key) => [key, process.env[key]]));
    for (const key of capabilityKeys) delete process.env[key];
    process.env.AGENT_MODEL = model;
    process.env.NAUTIONETTE_MODEL_LIMITS = JSON.stringify({
      context_window: 1050000, max_input_tokens: 922000, max_output_tokens: 128000,
    });
    if (images === undefined) delete process.env.NAUTIONETTE_MODEL_IMAGES;
    else process.env.NAUTIONETTE_MODEL_IMAGES = images;
    globalThis.fetch = async () => Response.json({ result: { tools: [] } });
    try {
      const url = new URL("../../images/agent-sets/default/extensions/nautionette/index.ts", import.meta.url);
      url.searchParams.set("model", model);
      const { default: extension } = await import(url.href);
      let registration;
      const hooks = {};
      await extension({
        registerProvider(name, config) {
          assert.equal(name, "nautionette");
          registration = config;
        },
        on(name, handler) { hooks[name] = handler; },
        registerTool() {},
      });
      assert.equal(registration.api, "pi-messages");
      assert.equal(registration.models[0].api, "pi-messages");
      assert.equal(registration.models[0].id, model);
      assert.equal(registration.models[0].contextWindow, 922000);
      assert.equal(registration.models[0].maxTokens, 128000);
      assert.equal(registration.models[0].thinkingLevelMap.off, null);
      assert.deepEqual(registration.models[0].input, images === "false" ? ["text"] : ["text", "image"]);
      assert.equal(registration.baseUrl.endsWith("/v1"), true);
      assert.equal(registration.apiKey, "gateway");
      assert.equal(hooks.before_provider_request, undefined, "wire-level adaptation belongs in the gateway");
    } finally {
      globalThis.fetch = originalFetch;
      for (const [key, value] of Object.entries(originalCapabilities)) {
        if (value === undefined) delete process.env[key];
        else process.env[key] = value;
      }
      if (originalModel === undefined) delete process.env.AGENT_MODEL;
      else process.env.AGENT_MODEL = originalModel;
      if (originalImages === undefined) delete process.env.NAUTIONETTE_MODEL_IMAGES;
      else process.env.NAUTIONETTE_MODEL_IMAGES = originalImages;
    }
  });
}

test('modelLimits clamps contextWindow to max_input_tokens and falls back on null', () => {
  assert.deepEqual(
    modelLimits({ NAUTIONETTE_MODEL_LIMITS: '{"context_window":null,"max_output_tokens":null}' }),
    { contextWindow: 200000, maxTokens: 8192 },
  );
  assert.deepEqual(
    modelLimits({ NAUTIONETTE_MODEL_LIMITS: '{"context_window":1000000,"max_input_tokens":500000,"max_output_tokens":64000}' }),
    { contextWindow: 500000, maxTokens: 64000 },
  );
});
