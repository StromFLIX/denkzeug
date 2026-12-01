import assert from "node:assert/strict";
import { test } from "node:test";
import { reasoningConfig, reasoningPayload } from "../../images/agent-sets/default/extensions/nautionette/reasoning.ts";

for (const api of ["openai-completions", "openai-responses"]) {
  test(`${api}: default removes Pi's generated none/disabled overrides without mutating the request`, () => {
    const payload = { model: "reasoner", reasoning: { effort: "none", enabled: false }, reasoning_effort: "none", input: [] };
    const config = reasoningConfig({ NAUTIONETTE_MODEL_REASONING: JSON.stringify({ supported: true }) });
    const result = reasoningPayload(payload, api, config);
    assert.deepEqual(result, { model: "reasoner", input: [] });
    assert.equal(payload.reasoning.effort, "none");
    assert.equal(config.reasoning, true);
    assert.equal(config.level, "off");
  });
}

test("model defaults omit the off override even when disabling is supported", () => {
  for (const metadata of [{}, { supported: true }, { efforts: ["low", "medium", "high"] }, { efforts: ["none", "low", "high"] }]) {
    const config = reasoningConfig({ NAUTIONETTE_MODEL_REASONING: JSON.stringify(metadata) });
    assert.equal(config.thinkingLevelMap.off, null);
  }
});

for (const api of ["openai-completions", "openai-responses"]) {
  test(`${api}: explicit supported disabling is preserved in the model and wire payload`, () => {
    const config = reasoningConfig({
      NAUTIONETTE_MODEL_REASONING: JSON.stringify({ efforts: ["none", "low", "high"] }),
      NAUTIONETTE_REASONING_EFFORT: "none",
    });
    assert.equal(config.thinkingLevelMap.off, "none");
    const payload = reasoningPayload({ model: "reasoner", reasoning: { enabled: true } }, api, config);
    assert.equal(api === "openai-responses" ? payload.reasoning.effort : payload.reasoning_effort, "none");
  });
}

test("unadvertised choices fail instead of silently falling back", () => {
  for (const effort of ["max", "typo", "none"]) {
    assert.throws(() => reasoningConfig({
      NAUTIONETTE_MODEL_REASONING: JSON.stringify({ supported: true, efforts: ["low", "high"] }),
      NAUTIONETTE_REASONING_EFFORT: effort,
    }), /not supported/);
  }
  assert.equal(reasoningConfig({}).reasoning, false);
});

test("the Pi level map is model-specific and preserves max", () => {
  const config = reasoningConfig({
    NAUTIONETTE_MODEL_REASONING: JSON.stringify({ efforts: ["low", "high", "max"] }),
    NAUTIONETTE_REASONING_EFFORT: "max",
  });
  assert.equal(config.reasoning, true);
  assert.equal(config.level, "max");
  assert.deepEqual(config.thinkingLevelMap, {
    off: null, minimal: null, low: "low", medium: null, high: "high", xhigh: null, max: "max",
  });
});
