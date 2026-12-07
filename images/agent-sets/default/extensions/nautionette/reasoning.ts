// The backend pins provider-advertised capabilities and the user's selection
// into each durable job. Do not infer capabilities from model names here.
// The gateway speaks pi-messages and handles provider-specific reasoning dialects.
const LEVELS = ["off", "minimal", "low", "medium", "high", "xhigh", "max"] as const;
type Level = typeof LEVELS[number];
export const EFFORTS = ["none", ...LEVELS.slice(1)];

export type ReasoningConfig = {
  effort: string | null;
  reasoning: boolean;
  thinkingLevelMap: Partial<Record<Level, string | null>>;
  level: Level;
  tierDefaultLevel: Level | null;
};

export function reasoningConfig(env: NodeJS.ProcessEnv = process.env): ReasoningConfig {
  const metadata = JSON.parse(env.NAUTIONETTE_MODEL_REASONING || "{}");
  const efforts = Array.isArray(metadata.efforts)
    ? EFFORTS.filter((effort) => metadata.efforts.includes(effort)) : [];
  const effort = env.NAUTIONETTE_REASONING_EFFORT || null;
  if (effort !== null && !efforts.includes(effort)) {
    throw new Error("Selected reasoning effort is not supported by the pinned model capabilities");
  }
  const thinkingLevelMap = Object.fromEntries(LEVELS.map((level) => [
    level, level === "off" ? (effort === "none" ? "none" : null) : efforts.includes(level) ? level : null,
  ]));
  return {
    effort,
    reasoning: metadata.supported === true || efforts.length > 0,
    thinkingLevelMap,
    level: (effort === null || effort === "none" ? "off" : effort) as Level,
    // Pi clamps “off” to the first supported level when the model cannot
    // switch reasoning off. Preserve that baseline for model switches.
    tierDefaultLevel: effort !== null && metadata.tier_auto === true
      ? LEVELS.find((level) => efforts.includes(level)) ?? "off"
      : null,
  };
}
