/** Local wrappers: the turn capability is never model input or tool history. */
import type { ExtensionAPI, ToolDefinition } from "@earendil-works/pi-coding-agent";
import { publicationRequestId } from "./outputs.ts";
import { EFFORTS } from "./reasoning.ts";
import { exposureFor } from "./tool-exposure.ts";

type Rpc = (method: string, params: Record<string, unknown>, signal?: AbortSignal) => Promise<Record<string, any>>;
type SubagentSummary = { id: string; name: string; description: string };
type SubagentList = {
  agents: SubagentSummary[];
  limits: { subagent_max_depth: number; subagent_max_width: number; subagent_max_parallel: number };
};
export const SUBAGENT_TOOLS = new Set([
  "list_subagents", "call_subagent", "wait_for_subagent",
  "backend_list_callable_agents", "backend_call_subagent", "backend_wait_for_subagent",
]);

export function registerSubagentTools(pi: ExtensionAPI, rpc: Rpc, grant: { grant: string } | null, allowed: Set<string> | null = null) {
  const registered: { name: string; exposure: "direct" | "codemode" }[] = [];
  if (!grant) return registered;
  function register(tool: ToolDefinition) {
    const exposure = exposureFor(tool.name, "Agents");
    pi.registerTool({ ...tool, exposure, namespace: { name: "Agents", description: "Delegate to allowed agents" } });
    registered.push({ name: tool.name, exposure });
  }
  async function transport(name: string, body: Record<string, unknown>, signal?: AbortSignal) {
    signal?.throwIfAborted();
    const result = await rpc("tools/call", { name, arguments: { body: { ...body, ...grant } } }, signal);
    const text = (result.content || []).filter((part: any) => part.type === "text").map((part: any) => part.text).join("\n");
    if (result.isError) throw new Error(text || "Subagent request failed");
    return JSON.parse(text);
  }
  const response = (value: any) => ({ content: [{ type: "text" as const, text: JSON.stringify(value) }], details: value });
  if (allowed === null || allowed.has("list_subagents")) register({
    name: "list_subagents", label: "Allowed subagents",
    description: "List allowed subagent IDs, names, short descriptions, and tree limits. Set compact=false for full descriptions. Avatars and profile configuration are never included.",
    parameters: { type: "object", properties: { compact: { type: "boolean", default: true } }, additionalProperties: false },
    async execute(_id, params: { compact?: boolean }, signal) {
      // Omit the default flag so updated runners also work with an older backend.
      const body = params.compact === false ? { compact: false } : {};
      const listed: SubagentList = await transport("backend_list_callable_agents", body, signal);
      const { subagent_max_depth, subagent_max_width, subagent_max_parallel } = listed.limits;
      return response({
        agents: listed.agents.map(({ id, name, description }) => ({ id, name, description })),
        limits: { subagent_max_depth, subagent_max_width, subagent_max_parallel },
      });
    },
  });
  if (allowed === null || allowed.has("call_subagent")) register({
    name: "call_subagent", label: "Call agent",
    description: "Start an allowed agent asynchronously. Omit chat_id for a new conversation, or continue a chat previously opened by this caller chat with that agent. Returns a durable call ID and chat ID. Use wait_for_subagent for results. Depth, total children per turn and whole-tree parallelism are enforced server-side. At capacity, wait for an existing child before retrying; nested parents retain slots. Messages are attributed to the sending agent, not the human. Optional model, reasoning effort and selectable-tool overrides apply only to the child turn.",
    parameters: { type: "object", required: ["agent_id", "text"], additionalProperties: false, properties: {
      agent_id: { type: "string", minLength: 1, maxLength: 64 },
      text: { type: "string", minLength: 1, maxLength: 32000 },
      chat_id: { type: ["string", "null"] },
      model: { type: "string", minLength: 1, maxLength: 256, description: "Exact model ID from the configured model catalog. Omit to use the target chat's model." },
      reasoning_effort: { type: ["string", "null"], enum: [...EFFORTS, null], description: "Use an effort advertised by the selected model (see reasoning_efforts in the model catalog). Omit to keep the target chat's effort unless switching models. Use null for provider default; 'none' disables reasoning only where supported." },
      tools: { type: "array", maxItems: 2000, items: { type: "string", minLength: 1, maxLength: 256 }, description: "Exact selectable tool names, limited to those allowed by both caller and target. Omit to use their intersection; [] disables selectable tools for this child turn." },
    } },
    async execute(id, params: any, signal) {
      return response(await transport("backend_call_subagent", { ...params, request_id: publicationRequestId(id) }, signal));
    },
  });
  if (allowed === null || allowed.has("wait_for_subagent")) register({
    name: "wait_for_subagent", label: "Wait for agent",
    description: "Wait for this turn's child call to finish, or poll with timeout_seconds=0. Defaults to 300 seconds; a timeout returns current state without cancelling the child. Repeat if still running. Returns completion, bounded answer text, and errors; a started call is not a successful result.",
    parameters: { type: "object", required: ["call_id"], additionalProperties: false, properties: {
      call_id: { type: "string", minLength: 1, maxLength: 64 },
      timeout_seconds: { type: "integer", minimum: 0, maximum: 300 },
    } },
    async execute(_id, params: any, signal) {
      const deadline = Date.now() + (params.timeout_seconds ?? 300) * 1000;
      let result: any;
      do {
        result = await transport("backend_wait_for_subagent", {
          call_id: params.call_id, timeout_seconds: Math.min(20, Math.max(0, Math.ceil((deadline - Date.now()) / 1000))),
        }, signal);
      } while (["running", "queued"].includes(result.state) && Date.now() < deadline);
      return response(result);
    },
  });
  return registered;
}
