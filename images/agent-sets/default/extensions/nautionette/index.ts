/**
 * The default agent set.
 *
 * Two jobs, both of them about openness:
 *  1. point Pi at agentgateway instead of a provider, so no model key ever
 *     enters this container;
 *  2. bridge whatever MCP tools the gateway federates into Pi tools, so adding
 *     a tool to the gateway is enough to give the agent a new capability.
 */
import { writeFileSync } from "node:fs";
import brand from "./brand.json" with { type: "json" };
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { createMcpTransport } from "./mcp-transport.ts";
import { modelVisible, modelResult, snapshotApp, storeAppSnapshot } from "./mcp-apps.ts";
import { appAuthoringSchema, appAuthoringInput, appAuthoringResult } from "./app-authoring.ts";
import { workflowAuthoringSchema, workflowAuthoringInput } from "./workflow-authoring.ts";
import { MCP_TIMEOUT_TOOL, currentMcpTimeout, registerMcpTimeoutTool } from "./mcp-timeout.ts";
import { AUTH_TRANSPORT_TOOLS, authControl, waitForMcpAuth } from "./mcp-auth.ts";
import { modelLimits } from "./model-limits.ts";
import { reasoningConfig } from "./reasoning.ts";
import { allowedTools } from "./tool-selection.ts";
import { registerMcpTools } from "./mcp-tools.ts";
import { exposureFor, manageToolExposure, toolGroup } from "./tool-exposure.ts";
import { isOutputTransportTool, loadOutputGrant, registerOutputTools } from "./outputs.ts";
import { CRAFT_TOOL_NAMES, registerCraftTools } from "./artcraft.ts";
import { SUBAGENT_TOOLS, registerSubagentTools } from "./subagents.ts";

const GATEWAY = (process.env.AGENTGATEWAY_URL ?? "http://agentgateway:4000").replace(/\/$/, "");
const GATEWAY_TOKEN = (process.env.AGENT_GATEWAY_TOKEN ?? "").trim() || null;
const MODEL = process.env.AGENT_MODEL ?? '';
const MCP_URL = process.env.MCP_URL ?? `${GATEWAY}/mcp`;
const PROVIDER = "nautionette";
// A null selection means all tools; an empty set deliberately bridges none.
const ALLOWED = allowedTools(process.env.NAUTIONETTE_TOOLS_JSON, process.env.NAUTIONETTE_TOOLS);

const TARGETS = allowedTools(process.env.NAUTIONETTE_MCP_TARGETS_JSON);
const transport = createMcpTransport(MCP_URL, fetch, TARGETS === null ? null : [...TARGETS], GATEWAY_TOKEN);
// First-party control must not retain an external session snapshot from before
// login. New remote targets cannot invalidate this backend/workflows-only scope.
const control = createMcpTransport(MCP_URL, fetch, [], GATEWAY_TOKEN);
const rpc = transport.rpc;

const renderToolResult = modelResult;

// Private, fixed-name timing records consumed by the supervisor. No separate
// collector connection from Pi, and no URLs, tool names or payloads in records.
async function timed<T>(stage: string, operation: () => Promise<T>): Promise<T> {
  if (process.env.NAUTIONETTE_PI_STARTUP_TIMING !== "1") return operation();
  const start = performance.now();
  let failed = false;
  try { return await operation(); }
  catch (error) { failed = true; throw error; }
  finally {
    console.error(`denkzeug-pi-startup ${stage} ${performance.timeOrigin + start} ${performance.timeOrigin + performance.now()} ${Number(failed)}`);
  }
}

export default async function (pi: ExtensionAPI) {
  pi.on("session_shutdown", () => Promise.all([transport.close(), control.close()]));
  const api = "pi-messages" as const;
  const reasoning = reasoningConfig();
  const rawFallbacks: any[] = (() => {
    try {
      const parsed = JSON.parse(process.env.NAUTIONETTE_MODEL_FALLBACKS || "[]");
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  })();

  const seenModels = new Set<string>([MODEL]);
  const pinnedLevels = new Map<string, typeof reasoning.level>();
  if (reasoning.effort !== null) pinnedLevels.set(MODEL, reasoning.level);
  // Pi omits reasoning from the payload in its off state. The model-local
  // header distinguishes explicit "none" from a provider default, even during compaction.
  const offHeaders = (effort: string | null) => effort === "none" ? { "X-Denkzeug-Explicit-Off": "1" } : undefined;
  const registeredModels: any[] = [
    {
      id: MODEL,
      name: `${MODEL} (via Denkzeug gateway)`,
      api,
      reasoning: reasoning.reasoning,
      thinkingLevelMap: reasoning.thinkingLevelMap,
      headers: offHeaders(reasoning.effort),
      // Unknown catalogs must not cause Pi to silently strip image blocks.
      input: process.env.NAUTIONETTE_MODEL_IMAGES === "false" ? ["text"] : ["text", "image"],
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      ...modelLimits(),
    },
  ];
  for (const fb of rawFallbacks) {
    if (!fb || typeof fb.id !== "string" || !fb.id || seenModels.has(fb.id)) continue;
    seenModels.add(fb.id);
    const fbReasoning = reasoningConfig({
      NAUTIONETTE_MODEL_REASONING: JSON.stringify(fb.reasoning || {}),
      NAUTIONETTE_REASONING_EFFORT: typeof fb.reasoning_effort === "string" ? fb.reasoning_effort : "",
    });
    if (fbReasoning.effort !== null) pinnedLevels.set(fb.id, fbReasoning.level);
    const fbLimits = modelLimits({
      NAUTIONETTE_MODEL_LIMITS: JSON.stringify(fb.limits || {}),
    });
    registeredModels.push({
      id: fb.id,
      name: `${fb.id} (via Denkzeug gateway)`,
      api,
      reasoning: fbReasoning.reasoning,
      thinkingLevelMap: fbReasoning.thinkingLevelMap,
      headers: offHeaders(fbReasoning.effort),
      input: fb.supports_images === false ? ["text"] : ["text", "image"],
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      ...fbLimits,
    });
  }
  console.error(`[nautionette] model ${MODEL} uses ${api} through Denkzeug gateway (${registeredModels.length - 1} fallback(s))`);
  // Scope trace propagation to this provider. Pi installs its own HTTP
  // dispatcher during startup, so a Node preload wrapping fetch is not reliable.
  const traceParent = process.env.TRACEPARENT;
  const trace = /^00-([a-f0-9]{32})-([a-f0-9]{16})-[a-f0-9]{2}$/.exec(traceParent || "");
  const headers = trace && !/^0+$/.test(trace[1]) && !/^0+$/.test(trace[2]) && traceParent
    ? { traceparent: traceParent }
    : undefined;
  pi.registerProvider(PROVIDER, {
    name: `${brand.name} gateway`,
    baseUrl: `${GATEWAY}/v1`,
    // Per-turn gateway capability token (or fallback placeholder in isolated unit tests).
    apiKey: GATEWAY_TOKEN ?? "gateway",
    api,
    authHeader: true,
    headers,
    models: registeredModels,
  });

  pi.on("session_start", async (_event, ctx) => {
    const model = ctx.modelRegistry.find(PROVIDER, MODEL);
    if (model) await pi.setModel(model);
    pi.setThinkingLevel(reasoning.level);
  });

  // Each benchmark fallback carries its own pinned effort. Legacy automatic
  // tiers instead keep their old fallback defaults and per-model Pi settings.
  const tierDefaultLevel = reasoning.tierDefaultLevel;
  if (pinnedLevels.size > 1 || tierDefaultLevel !== null) {
    pi.on("model_select", ({ model, previousModel }) => {
      if (model.provider !== PROVIDER || !seenModels.has(model.id)) return;
      if (pinnedLevels.size > 1) {
        const level = pinnedLevels.get(model.id);
        if (level !== undefined) pi.setThinkingLevel(level);
        return;
      }
      if (tierDefaultLevel === null || previousModel?.provider !== PROVIDER || previousModel.id !== MODEL) return;
      const settings = pi.getSettings();
      if (settings.modelThinkingLevels?.[`${PROVIDER}/${model.id}`] === undefined &&
          settings.defaultThinkingLevel === undefined) {
        pi.setThinkingLevel(tierDefaultLevel);
      }
    });
  }

  // Local first-party tools hold a private, turn-scoped capability. The raw
  // transports must never be declared to the model or gated by MCP selection.
  const grant = loadOutputGrant();
  const chatGrant = process.env.NAUTIONETTE_TURN_ID ? grant : null;
  registerOutputTools(pi, control.rpc, chatGrant);
  const delegation = registerSubagentTools(pi, control.rpc, chatGrant, ALLOWED);
  const member = process.env.NAUTIONETTE_MEMBER_MODE === "true";
  if (!member) registerCraftTools(pi);

  // Explicitly no bridged tools: retain native tools and the legacy loadout
  // migration, but don't make any MCP requests until a local wrapper needs one.
  if (ALLOWED?.size === 0) {
    registerMcpTools(pi, []);
    manageToolExposure(pi, delegation);
    return;
  }

  // Tools are discovered, not hard-coded: federate a new MCP server behind the
  // gateway and this agent set picks it up on its next run.
  try {
    await timed("mcp_connect", () => transport.connect());
    const listed = await timed("mcp_list", () => rpc("tools/list"));
    const all: any[] = listed.tools ?? [];
    const authGates = all.some(tool => tool.name === "backend_mcp_oauth_gate");
    const oauthTools = new Set<string>();
    if (authGates) {
      const saved = await timed("mcp_oauth_catalog", () => authControl(control.rpc, "backend_mcp_oauth_tools", { targets: TARGETS === null ? null : [...TARGETS] }));
      for (const name of saved.oauth_tools || []) oauthTools.add(name);
      const names = new Set(all.map(tool => tool.name));
      for (const tool of saved.tools || []) {
        if (!names.has(tool.name)) { all.push(tool); names.add(tool.name); }
      }
    }
    transport.setReadOnlyTools(all.filter(tool => tool.annotations?.readOnlyHint === true).map(tool => tool.name));
    const tools = all.filter((tool) => modelVisible(tool) && tool.name !== MCP_TIMEOUT_TOOL && !AUTH_TRANSPORT_TOOLS.has(tool.name) && !isOutputTransportTool(tool.name) && !SUBAGENT_TOOLS.has(tool.name) && !CRAFT_TOOL_NAMES.has(tool.name) && (ALLOWED === null || ALLOWED.has(tool.name)));

    // Payload-free provenance for the supervisor's workflow accounting. Tool
    // names come from discovery, never namespace/name heuristics.
    if (process.env.NAUTIONETTE_MCP_CATALOG_FILE) {
      writeFileSync(process.env.NAUTIONETTE_MCP_CATALOG_FILE, JSON.stringify(tools.map(tool => tool.name)), { mode: 0o600 });
    }

    const definitions = tools.map(tool => ({
        name: tool.name,
        exposure: exposureFor(tool.name, toolGroup(tool.name, tool.server)),
        namespace: { name: toolGroup(tool.name, tool.server), description: "Selected MCP capabilities" },
        annotations: tool.annotations,
        label: tool.title ?? tool.name,
        description: tool.description ?? `MCP tool ${tool.name}`,
        parameters: workflowAuthoringSchema({ ...tool, inputSchema: appAuthoringSchema(tool, member) }, member)
          ?? { type: "object", properties: {} },
        async execute(_toolCallId: string, params: unknown, signal?: AbortSignal) {
          if (oauthTools.has(tool.name)) {
            await waitForMcpAuth(control.rpc, grant || {}, tool.name, _toolCallId, signal);
          }
          const dispatch = oauthTools.has(tool.name) ? transport.rpcFresh : rpc;
          // The gateway's service credential is transport-only. A hidden,
          // live turn capability carries this account's authority; it never
          // enters the model-visible schema or persisted tool arguments.
          const appParams = await appAuthoringInput(tool.name, params, member);
          const transportParams = await workflowAuthoringInput(tool, appParams, member, signal);
          const argumentsWithActor = (tool.name.startsWith("backend_") || tool.name.startsWith("workflows_")) && grant?.grant
            ? { ...transportParams, __denkzeug_actor: grant.grant }
            : transportParams ?? {};
          const result = await dispatch("tools/call", { name: tool.name, arguments: argumentsWithActor }, signal, currentMcpTimeout());
          const text = renderToolResult(appAuthoringResult(tool.name, result));
          if (result?.isError) throw new Error(text);
          let mcpAppRef;
          let mcpAppError;
          if (process.env.NAUTIONETTE_TURN_ID) {
            try {
              const snapshot = await snapshotApp(dispatch, tool, appParams, result, signal);
              if (snapshot) mcpAppRef = storeAppSnapshot(snapshot);
            } catch {
              // The business tool already finished. A failed view fetch must
              // never turn that success into a retryable tool failure.
              mcpAppError = "The MCP App interface could not be loaded. The original tool result is unchanged.";
            }
          }
          // Pi persists details in native history. Keep private result metadata
          // and executable HTML exclusively in the supervisor's one-shot file.
          return { content: [{ type: "text", text }], details: { mcpAppRef, mcpAppError } };
        },
      }));
    registerMcpTools(pi, definitions);
    manageToolExposure(pi, [...definitions, ...delegation]);
    registerMcpTimeoutTool(pi, definitions.filter(tool => tool.exposure === "direct").map(tool => tool.name));
    console.error(`[nautionette] bridged ${tools.length} of ${all.length} MCP tool(s) from ${MCP_URL}`);
  } catch (error) {
    // A missing gateway must not cost the agent its built-in tools.
    console.error(`[nautionette] MCP bridge unavailable: ${(error as Error).message}`);
    registerMcpTools(pi, []);
    manageToolExposure(pi, delegation);
  }
}
