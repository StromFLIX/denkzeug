import assert from "node:assert/strict";
import { test } from "node:test";
import { reasoningConfig } from "../../images/agent-sets/default/extensions/nautionette/reasoning.ts";

test("model defaults omit the off override even when disabling is supported", () => {
  for (const metadata of [{}, { supported: true }, { efforts: ["low", "medium", "high"] }, { efforts: ["none", "low", "high"] }]) {
    const config = reasoningConfig({ NAUTIONETTE_MODEL_REASONING: JSON.stringify(metadata) });
    assert.equal(config.thinkingLevelMap.off, null);
    assert.equal(config.level, "off");
  }
});

test("explicit supported disabling is preserved in thinkingLevelMap", () => {
  const config = reasoningConfig({
    NAUTIONETTE_MODEL_REASONING: JSON.stringify({ efforts: ["none", "low", "high"] }),
    NAUTIONETTE_REASONING_EFFORT: "none",
  });
  assert.equal(config.thinkingLevelMap.off, "none");
  assert.equal(config.level, "off");
});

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
