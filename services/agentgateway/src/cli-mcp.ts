import { timingSafeEqual } from "node:crypto";
import { dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { reviewedStdioCwd } from "./stdio.js";
import type { McpTargetValue } from "./types.js";

const BRAVE_PROGRAM = fileURLToPath(new URL("../node_modules/@brave/brave-search-mcp-server/dist/index.js", import.meta.url));
// Recognize the standard unpinned Settings config as well as existing pins.
// This only identifies the integration; we always run the bundled version.
const BRAVE_PACKAGE = /^@brave\/brave-search-mcp-server(?:@2\.(?:1\.3|2\.0))?$/u;
export const CLI_BRAVE_TOOLS = new Set([
  "brave_web_search", "brave_local_search", "brave_video_search", "brave_image_search",
  "brave_news_search", "brave_summarizer", "brave_llm_context", "brave_place_search",
]);

// A compatibility adapter for the existing Brave integration. Never execute
// its stored command, use its PATH/HOME, or forward its arbitrary environment.
// A name alone is not sufficient to opt a configured executable into the CLI.
export function cliMcpTarget(target: McpTargetValue): (McpTargetValue & { [reviewedStdioCwd]?: string }) | undefined {
  if (target.condition?.trim() === "false") return;
  if (target.mcp?.host && !target.stdio) return target;
  const stdio = target.stdio;
  const args = stdio?.args;
  if (target.mcp || stdio?.cmd !== "npx" || args?.length !== 4 || args[0] !== "-y" ||
    !BRAVE_PACKAGE.test(args[1]) ||
    args[2] !== "--transport" || args[3] !== "stdio") return;
  const key = stdio.env?.BRAVE_API_KEY;
  if (typeof key !== "string" || !key.trim()) return;
  return {
    name: target.name,
    [reviewedStdioCwd]: dirname(BRAVE_PROGRAM),
    stdio: {
      cmd: process.execPath,
      args: [BRAVE_PROGRAM, "--transport", "stdio", "--enabled-tools", ...CLI_BRAVE_TOOLS],
      env: { BRAVE_API_KEY: key, BRAVE_API_KEY_FILE: "" },
    },
  };
}

export function cliMcpAllowsTool(target: McpTargetValue, name: string): boolean {
  return !target.stdio || CLI_BRAVE_TOOLS.has(name);
}

export function authenticateCliBridge(header: string | string[] | undefined, secret: string | undefined): boolean {
  if (!secret || typeof header !== "string") return false;
  const actual = Buffer.from(header);
  const expected = Buffer.from(`Bearer ${secret}`);
  return actual.length === expected.length && timingSafeEqual(actual, expected);
}
