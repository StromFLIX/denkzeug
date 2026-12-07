import type { IncomingMessage, ServerResponse } from "node:http";
import { normalizeContext } from "@earendil-works/pi-ai";
import type {
  Api,
  AssistantMessage,
  AssistantMessageEvent,
  Context,
  CredentialStore,
  Message,
  Model,
  MutableModels,
  PiMessagesEvent,
  ThinkingLevel,
  Tool,
  ToolCall,
} from "@earendil-works/pi-ai";
import { streamSimple as streamOpenAICompletions } from "@earendil-works/pi-ai/api/openai-completions";
import { streamSimple as streamOpenAIResponses } from "@earendil-works/pi-ai/api/openai-responses";
import { streamSimple as streamAnthropicMessages } from "@earendil-works/pi-ai/api/anthropic-messages";
import type { GatewayStore } from "./store.js";
import { EnvVarMissingError, resolveEnvRef, type LlmModelValue } from "./types.js";

function streamForModel(
  modelsRegistry: MutableModels,
  model: Model<Api>,
  context: Context,
  options: Parameters<MutableModels["streamSimple"]>[2],
) {
  if (modelsRegistry.getProvider(model.provider)) {
    return modelsRegistry.streamSimple(model, context, options);
  }
  const transcript = normalizeContext(context);
  if (model.api === "openai-responses") {
    return streamOpenAIResponses(model as Model<"openai-responses">, transcript, options);
  }
  if (model.api === "anthropic-messages") {
    return streamAnthropicMessages(model as Model<"anthropic-messages">, transcript, options);
  }
  return streamOpenAICompletions(model as Model<"openai-completions">, transcript, options);
}

async function completeForModel(
  modelsRegistry: MutableModels,
  model: Model<Api>,
  context: Context,
  options: Parameters<MutableModels["streamSimple"]>[2],
): Promise<AssistantMessage> {
  const s = streamForModel(modelsRegistry, model, context, options);
  return await s.result();
}

const PROVIDER_DEFAULTS: Record<
  string,
  { piProvider: string; baseUrl: string; defaultApi: Api; envFallback?: string }
> = {
  openrouter: {
    piProvider: "openrouter",
    baseUrl: "https://openrouter.ai/api/v1",
    defaultApi: "openai-completions",
    envFallback: "OPENROUTER_API_KEY",
  },
  copilot: {
    piProvider: "github-copilot",
    baseUrl: "https://api.githubcopilot.com",
    defaultApi: "openai-completions",
    envFallback: "GH_COPILOT_TOKEN",
  },
  openAI: {
    piProvider: "openai",
    baseUrl: "https://api.openai.com/v1",
    defaultApi: "openai-responses",
    envFallback: "OPENAI_API_KEY",
  },
  openai: {
    piProvider: "openai",
    baseUrl: "https://api.openai.com/v1",
    defaultApi: "openai-responses",
    envFallback: "OPENAI_API_KEY",
  },
  anthropic: {
    piProvider: "anthropic",
    baseUrl: "https://api.anthropic.com",
    defaultApi: "anthropic-messages",
    envFallback: "ANTHROPIC_API_KEY",
  },
  groq: {
    piProvider: "groq",
    baseUrl: "https://api.groq.com/openai/v1",
    defaultApi: "openai-completions",
    envFallback: "GROQ_API_KEY",
  },
  mistral: {
    piProvider: "mistral",
    baseUrl: "https://api.mistral.ai/v1",
    defaultApi: "openai-completions",
    envFallback: "MISTRAL_API_KEY",
  },
  deepseek: {
    piProvider: "deepseek",
    baseUrl: "https://api.deepseek.com",
    defaultApi: "openai-completions",
    envFallback: "DEEPSEEK_API_KEY",
  },
  xai: {
    piProvider: "xai",
    baseUrl: "https://api.x.ai/v1",
    defaultApi: "openai-completions",
    envFallback: "XAI_API_KEY",
  },
};

const MAP_SCHEMAS = new Set(["properties", "patternProperties", "$defs", "definitions", "dependentSchemas"]);
const SINGLE_SCHEMAS = new Set([
  "items",
  "additionalItems",
  "additionalProperties",
  "unevaluatedItems",
  "unevaluatedProperties",
  "contains",
  "propertyNames",
  "not",
  "if",
  "then",
  "else",
]);
const ARRAY_SCHEMAS = new Set(["anyOf", "oneOf", "allOf", "prefixItems"]);
const ARRAY_KEYWORDS = [
  "items",
  "additionalItems",
  "prefixItems",
  "contains",
  "minContains",
  "maxContains",
  "minItems",
  "maxItems",
  "uniqueItems",
  "unevaluatedItems",
];

/** Copilot Gemini rejects type:["array","string"] with sibling items; rewrite to anyOf. */
export function normalizeGeminiToolSchema(schema: unknown): unknown {
  if (!schema || typeof schema !== "object" || Array.isArray(schema)) return schema;
  const next: Record<string, unknown> = { ...(schema as Record<string, unknown>) };
  for (const [key, value] of Object.entries(next)) {
    if (MAP_SCHEMAS.has(key) && value && typeof value === "object" && !Array.isArray(value)) {
      next[key] = Object.fromEntries(
        Object.entries(value as Record<string, unknown>).map(([name, child]) => [
          name,
          normalizeGeminiToolSchema(child),
        ]),
      );
    } else if (ARRAY_SCHEMAS.has(key) && Array.isArray(value)) {
      next[key] = value.map(normalizeGeminiToolSchema);
    } else if (SINGLE_SCHEMAS.has(key)) {
      next[key] = Array.isArray(value) ? value.map(normalizeGeminiToolSchema) : normalizeGeminiToolSchema(value);
    }
  }
  const types = next.type;
  if (Array.isArray(types) && types.includes("array") && types.some((t) => t !== "array" && t !== "null")) {
    const arrayConstraints: Record<string, unknown> = {};
    for (const key of ARRAY_KEYWORDS) {
      if (Object.hasOwn(next, key)) {
        arrayConstraints[key] = next[key];
        delete next[key];
      }
    }
    delete next.type;
    const anyOf = types.map((type) => ({ type, ...(type === "array" ? arrayConstraints : {}) }));
    if (Object.hasOwn(next, "anyOf") && Array.isArray(next.anyOf)) {
      next.allOf = [...(Array.isArray(next.allOf) ? next.allOf : []), { anyOf }];
    } else {
      next.anyOf = anyOf;
    }
  }
  return next;
}

export function providerNameOf(provider: LlmModelValue["provider"]): string {
  if (typeof provider === "string") return provider;
  if (provider && typeof provider === "object") {
    const ref = (provider as Record<string, unknown>).reference;
    if (typeof ref === "string" && ref) return ref;
    const keys = Object.keys(provider);
    if (keys.length > 0) return keys[0];
  }
  return "";
}

interface ResolvedRoute {
  route: LlmModelValue;
  providerKey: string;
  upstreamModelId: string;
  model: Model<Api>;
  apiKey?: string;
  env?: Record<string, string>;
}

function matchModelRoute(routes: LlmModelValue[], requestedModel: string): LlmModelValue | undefined {
  let exact: LlmModelValue | undefined;
  let bestPrefix: LlmModelValue | undefined;
  let bestPrefixLen = -1;
  let wildcard: LlmModelValue | undefined;

  for (const route of routes) {
    if (route.name === requestedModel) {
      exact = route;
      break;
    }
    if (route.name === "*") {
      wildcard = route;
      continue;
    }
    if (route.name.endsWith("/*")) {
      const prefix = route.name.slice(0, -1); // includes trailing "/"
      if (requestedModel.startsWith(prefix) && prefix.length > bestPrefixLen) {
        bestPrefix = route;
        bestPrefixLen = prefix.length;
      }
    }
  }
  return exact ?? bestPrefix ?? wildcard;
}

function stripRoutePrefix(route: LlmModelValue, requestedModel: string): string {
  const expr = route.transformation?.model;
  if (typeof expr === "string") {
    const match = /stripPrefix\("([^"]+)"\)/u.exec(expr);
    if (match && requestedModel.startsWith(match[1])) {
      return requestedModel.slice(match[1].length);
    }
  }
  if (route.name.endsWith("/*")) {
    const prefix = route.name.slice(0, -1);
    if (requestedModel.startsWith(prefix)) {
      return requestedModel.slice(prefix.length);
    }
  }
  return requestedModel;
}

function inferCopilotApi(upstreamId: string): Api {
  const version = /^gpt-(\d+)(?:[.\-]|$)/u.exec(upstreamId);
  return version && Number(version[1]) >= 5 ? "openai-responses" : "openai-completions";
}

async function resolveRoute(
  store: GatewayStore,
  modelsRegistry: MutableModels,
  credentialStore: CredentialStore,
  requestedModel: string,
  requestedReasoning?: ThinkingLevel,
): Promise<ResolvedRoute> {
  const routes = store.allLlmModels().map((r) => r.value);
  const route = matchModelRoute(routes, requestedModel);
  if (!route) {
    const err = new Error(`No configured model route matches '${requestedModel}'`) as Error & { status?: number };
    err.status = 404;
    throw err;
  }
  const providerKey = providerNameOf(route.provider);
  const upstreamModelId = stripRoutePrefix(route, requestedModel);
  const defaults = PROVIDER_DEFAULTS[providerKey];
  const piProviderId = defaults?.piProvider ?? providerKey;
  const builtinProvider = modelsRegistry.getProvider(piProviderId);

  let apiKey: string | undefined;
  const rawKey = route.params?.apiKey;
  if (typeof rawKey === "string" && rawKey) {
    apiKey = resolveEnvRef(rawKey);
  } else if (defaults?.envFallback && process.env[defaults.envFallback]) {
    apiKey = process.env[defaults.envFallback];
  }

  // Build provider-scoped env (for cloud providers: Bedrock, Azure, Vertex, Cloudflare).
  let routeEnv: Record<string, string> | undefined;
  const rawEnv = route.params?.env;
  if (rawEnv && typeof rawEnv === "object" && !Array.isArray(rawEnv)) {
    routeEnv = {};
    for (const [k, v] of Object.entries(rawEnv)) {
      if (typeof v === "string" && v) {
        routeEnv[k] = v.startsWith("$") ? resolveEnvRef(v) : v;
      }
    }
  }

  // If no explicit apiKey, allow stored OAuth credential (or cloud ambient/env auth in pi-ai).
  const storedCred = await credentialStore.read(piProviderId);
  const hasOAuth = storedCred?.type === "oauth";
  const hasCloudEnv = Boolean(routeEnv && Object.keys(routeEnv).length > 0);
  if (!apiKey && !hasOAuth && !hasCloudEnv && !builtinProvider?.auth?.apiKey) {
    const err = new Error(`No API key or OAuth credential configured for provider '${providerKey}'`) as Error & {
      status?: number;
    };
    err.status = 401;
    throw err;
  }

  const routeHeaders = route.requestHeaders?.set ? { ...route.requestHeaders.set } : {};

  // Try pi-ai's built-in catalog first for native API, cost table, limits & thinking map.
  const builtin = modelsRegistry.getModel(piProviderId, upstreamModelId);
  let model: Model<Api>;

  if (builtin) {
    const customHost = typeof route.params?.host === "string" ? route.params.host.replace(/\/+$/u, "") : "";
    const baseUrl =
      customHost ||
      (providerKey === "copilot" && !hasOAuth ? "https://api.githubcopilot.com" : builtin.baseUrl);
    model = {
      ...builtin,
      baseUrl,
      headers: { ...(builtin.headers ?? {}), ...routeHeaders },
    };
  } else {
    const customHost = typeof route.params?.host === "string" ? route.params.host.replace(/\/+$/u, "") : "";
    const baseUrl = customHost || builtinProvider?.baseUrl || defaults?.baseUrl || "";
    if (!baseUrl && !builtinProvider) {
      const err = new Error(`Provider '${providerKey}' has no base URL`) as Error & { status?: number };
      err.status = 400;
      throw err;
    }
    const api: Api =
      providerKey === "copilot"
        ? inferCopilotApi(upstreamModelId)
        : (defaults?.defaultApi ?? "openai-completions");
    model = {
      id: upstreamModelId,
      name: upstreamModelId,
      api,
      provider: piProviderId,
      baseUrl,
      reasoning: true,
      // A model can be discoverable before it ships in pi-ai's catalog.
      // Copilot and OpenRouter validate these efforts upstream; avoid pi-ai
      // silently clamping an explicit extended effort on the generic model.
      ...((providerKey === "copilot" || providerKey === "openrouter") &&
          (requestedReasoning === "max" || requestedReasoning === "xhigh")
        ? { thinkingLevelMap: { [requestedReasoning]: requestedReasoning } }
        : {}),
      input: ["text", "image"],
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
      contextWindow: 200_000,
      maxTokens: 16_384,
      headers: Object.keys(routeHeaders).length > 0 ? routeHeaders : undefined,
    };
  }

  return {
    route,
    providerKey,
    upstreamModelId,
    model,
    ...(apiKey ? { apiKey } : {}),
    ...(routeEnv && Object.keys(routeEnv).length > 0 ? { env: { ...process.env, ...routeEnv } as Record<string, string> } : {}),
  };
}

function toPiMessagesEvent(event: AssistantMessageEvent, responseModel: string): PiMessagesEvent | null {
  switch (event.type) {
    case "start":
      return { type: "start" };
    case "text_start":
      return { type: "text_start", contentIndex: event.contentIndex };
    case "text_delta":
      return { type: "text_delta", contentIndex: event.contentIndex, delta: event.delta };
    case "text_end": {
      const block = event.partial.content[event.contentIndex];
      return {
        type: "text_end",
        contentIndex: event.contentIndex,
        content: event.content,
        ...(block?.type === "text" && block.textSignature ? { contentSignature: block.textSignature } : {}),
      };
    }
    case "thinking_start":
      return { type: "thinking_start", contentIndex: event.contentIndex };
    case "thinking_delta":
      return { type: "thinking_delta", contentIndex: event.contentIndex, delta: event.delta };
    case "thinking_end": {
      const block = event.partial.content[event.contentIndex];
      return {
        type: "thinking_end",
        contentIndex: event.contentIndex,
        content: event.content,
        ...(block?.type === "thinking" && block.thinkingSignature
          ? { contentSignature: block.thinkingSignature }
          : {}),
        ...(block?.type === "thinking" && block.redacted !== undefined ? { redacted: block.redacted } : {}),
      };
    }
    case "toolcall_start": {
      const block = event.partial.content[event.contentIndex];
      if (block?.type !== "toolCall") return null;
      return {
        type: "toolcall_start",
        contentIndex: event.contentIndex,
        id: block.id,
        toolName: block.name,
      };
    }
    case "toolcall_delta":
      return { type: "toolcall_delta", contentIndex: event.contentIndex, delta: event.delta };
    case "toolcall_end":
      return {
        type: "toolcall_end",
        contentIndex: event.contentIndex,
        toolCall: event.toolCall,
      };
    case "done": {
      const doneReason =
        event.reason === "length" || event.reason === "toolUse" ? event.reason : "stop";
      return {
        type: "done",
        reason: doneReason,
        usage: event.message.usage,
        ...(event.message.responseId ? { responseId: event.message.responseId } : {}),
        responseModel,
      };
    }
    case "error":
      return {
        type: "error",
        reason: event.reason,
        usage: event.error.usage,
        ...(event.error.errorMessage ? { errorMessage: event.error.errorMessage } : {}),
        ...(event.error.responseId ? { responseId: event.error.responseId } : {}),
        responseModel,
      };
    default:
      return null;
  }
}

type RequestedEffort = ThinkingLevel | "none";

function makeOnPayload(resolved: ResolvedRoute, effort?: RequestedEffort) {
  return (payload: unknown): unknown => {
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) return payload;
    const next = { ...(payload as Record<string, unknown>) };
    if (effort === "none" && (resolved.providerKey === "copilot" || resolved.providerKey === "openrouter")) {
      if (resolved.model.api === "openai-responses") {
        next.reasoning = { effort: "none" };
      } else if (resolved.model.api === "openai-completions") {
        if (resolved.providerKey === "openrouter") next.reasoning = { effort: "none" };
        else next.reasoning_effort = "none";
      }
    }
    if (
      resolved.model.api === "openai-responses" &&
      Array.isArray(next.tools)
    ) {
      // Responses API defaults omitted `strict` to true, which makes large non-strict
      // MCP tool sets stall and 503 on Copilot GPT models; emit explicit strict: false.
      next.tools = next.tools.map((tool: unknown) => {
        const t = tool as { type?: string; strict?: unknown; [k: string]: unknown };
        if (t?.type === "function" && t.strict === undefined) {
          return { ...t, strict: false };
        }
        return tool;
      });
    }
    if (
      resolved.providerKey === "copilot" &&
      resolved.upstreamModelId.startsWith("gemini-") &&
      resolved.model.api === "openai-completions" &&
      Array.isArray(next.tools)
    ) {
      next.tools = next.tools.map((tool: unknown) => {
        const t = tool as { type?: string; function?: { parameters?: unknown; [k: string]: unknown } };
        if (t?.type === "function" && t.function?.parameters) {
          return {
            ...t,
            function: { ...t.function, parameters: normalizeGeminiToolSchema(t.function.parameters) },
          };
        }
        return tool;
      });
    }
    return next;
  };
}

function writeJsonError(res: ServerResponse, status: number, message: string, code?: string): void {
  const payload = JSON.stringify({ error: { message, ...(code ? { code } : {}) } });
  res.writeHead(status, {
    "content-type": "application/json",
    "content-length": Buffer.byteLength(payload).toString(),
  });
  res.end(payload);
}

/** Native pi-messages SSE endpoint: POST /v1/messages */
export async function handlePiMessages(
  store: GatewayStore,
  modelsRegistry: MutableModels,
  credentialStore: CredentialStore,
  req: IncomingMessage,
  res: ServerResponse,
  rawBody: Buffer,
): Promise<void> {
  let body: {
    model?: string;
    context?: Context;
    options?: {
      temperature?: number;
      maxTokens?: number;
      reasoning?: RequestedEffort;
      cacheRetention?: "none" | "short" | "long";
      sessionId?: string;
      toolChoice?: "auto" | "none" | "required" | { type: "function"; function: { name: string } };
    };
  };
  try {
    body = JSON.parse(rawBody.toString("utf8"));
  } catch {
    writeJsonError(res, 400, "Invalid JSON request body", "invalid_request");
    return;
  }
  if (!body?.model || typeof body.model !== "string" || !body.context || !Array.isArray(body.context.messages)) {
    writeJsonError(res, 400, "pi-messages requires 'model' and 'context.messages'", "invalid_request");
    return;
  }

  const effort = body.options?.reasoning ?? (req.headers["x-denkzeug-explicit-off"] === "1" ? "none" : undefined);
  const reasoning = effort === "none" ? undefined : effort;
  let resolved: ResolvedRoute;
  try {
    resolved = await resolveRoute(store, modelsRegistry, credentialStore, body.model, reasoning);
  } catch (error) {
    if (error instanceof EnvVarMissingError) {
      writeJsonError(res, 400, error.message, "missing_credential");
      return;
    }
    const status = (error as { status?: number }).status ?? 500;
    writeJsonError(res, status, error instanceof Error ? error.message : String(error));
    return;
  }

  const abortController = new AbortController();
  res.once("close", () => {
    if (!res.writableEnded) abortController.abort();
  });

  res.writeHead(200, {
    "content-type": "text/event-stream; charset=utf-8",
    "cache-control": "no-cache, no-transform",
    connection: "keep-alive",
  });

  try {
    const stream = streamForModel(modelsRegistry, resolved.model, body.context, {
      ...(resolved.apiKey ? { apiKey: resolved.apiKey } : {}),
      ...(resolved.env ? { env: resolved.env } : {}),
      temperature: body.options?.temperature,
      maxTokens: body.options?.maxTokens,
      reasoning,
      cacheRetention: body.options?.cacheRetention,
      sessionId: body.options?.sessionId,
      signal: abortController.signal,
      onPayload: makeOnPayload(resolved, effort),
    });
    for await (const event of stream) {
      const wire = toPiMessagesEvent(event, resolved.upstreamModelId);
      if (wire) {
        res.write(`data: ${JSON.stringify(wire)}\n\n`);
      }
    }
  } catch (error) {
    const errorEvent: PiMessagesEvent = {
      type: "error",
      reason: abortController.signal.aborted ? "aborted" : "error",
      usage: {
        input: 0,
        output: 0,
        cacheRead: 0,
        cacheWrite: 0,
        totalTokens: 0,
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
      },
      errorMessage: error instanceof Error ? error.message : String(error),
      responseModel: resolved.upstreamModelId,
    };
    res.write(`data: ${JSON.stringify(errorEvent)}\n\n`);
  } finally {
    res.end();
  }
}

function openAiMessagesToContext(
  rawMessages: Array<{ role: string; content: unknown; tool_call_id?: string; name?: string }>,
  rawTools?: Array<{ type?: string; function?: { name: string; description?: string; parameters?: unknown } }>,
): Context {
  const systemParts: string[] = [];
  const messages: Message[] = [];
  const now = Date.now();

  for (const msg of rawMessages) {
    const textContent =
      typeof msg.content === "string"
        ? msg.content
        : Array.isArray(msg.content)
          ? msg.content
              .map((part: unknown) => {
                const p = part as { type?: string; text?: string };
                return p?.type === "text" && typeof p.text === "string" ? p.text : "";
              })
              .join("\n")
          : "";

    if (msg.role === "system" || msg.role === "developer") {
      if (textContent) systemParts.push(textContent);
    } else if (msg.role === "user") {
      messages.push({ role: "user", content: textContent, timestamp: now });
    } else if (msg.role === "assistant") {
      messages.push({
        role: "assistant",
        content: textContent ? [{ type: "text", text: textContent }] : [],
        api: "openai-completions",
        provider: "gateway",
        model: "assistant",
        usage: {
          input: 0,
          output: 0,
          cacheRead: 0,
          cacheWrite: 0,
          totalTokens: 0,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
        },
        stopReason: "stop",
        timestamp: now,
      });
    } else if (msg.role === "tool") {
      messages.push({
        role: "toolResult",
        toolCallId: msg.tool_call_id ?? "",
        toolName: msg.name ?? "tool",
        content: [{ type: "text", text: textContent }],
        isError: false,
        timestamp: now,
      });
    }
  }

  const tools: Tool[] | undefined = Array.isArray(rawTools)
    ? rawTools
        .filter((t) => t?.type === "function" && t.function?.name)
        .map((t) => ({
          name: t.function!.name,
          description: t.function!.description ?? "",
          parameters: (t.function!.parameters ?? { type: "object", properties: {} }) as Tool["parameters"],
        }))
    : undefined;

  return {
    ...(systemParts.length > 0 ? { systemPrompt: systemParts.join("\n\n") } : {}),
    messages,
    ...(tools && tools.length > 0 ? { tools } : {}),
  };
}

function assistantText(message: AssistantMessage): string {
  return message.content
    .filter((b): b is { type: "text"; text: string } => b.type === "text")
    .map((b) => b.text)
    .join("");
}

function assistantToolCalls(message: AssistantMessage): ToolCall[] {
  return message.content.filter((b): b is ToolCall => b.type === "toolCall");
}

/** OpenAI Chat Completions compatibility endpoint: POST /v1/chat/completions */
export async function handleChatCompletions(
  store: GatewayStore,
  modelsRegistry: MutableModels,
  credentialStore: CredentialStore,
  _req: IncomingMessage,
  res: ServerResponse,
  rawBody: Buffer,
): Promise<void> {
  let body: {
    model?: string;
    messages?: Array<{ role: string; content: unknown; tool_call_id?: string; name?: string }>;
    tools?: Array<{ type?: string; function?: { name: string; description?: string; parameters?: unknown } }>;
    max_tokens?: number;
    max_completion_tokens?: number;
    reasoning_effort?: RequestedEffort;
    temperature?: number;
    stream?: boolean;
  };
  try {
    body = JSON.parse(rawBody.toString("utf8"));
  } catch {
    writeJsonError(res, 400, "Invalid JSON request body", "invalid_request");
    return;
  }
  if (!body?.model || !Array.isArray(body.messages)) {
    writeJsonError(res, 400, "chat/completions requires 'model' and 'messages'", "invalid_request");
    return;
  }

  const effort = body.reasoning_effort;
  const reasoning = effort === "none" ? undefined : effort;
  let resolved: ResolvedRoute;
  try {
    resolved = await resolveRoute(store, modelsRegistry, credentialStore, body.model, reasoning);
  } catch (error) {
    if (error instanceof EnvVarMissingError) {
      writeJsonError(res, 400, error.message, "missing_credential");
      return;
    }
    const status = (error as { status?: number }).status ?? 500;
    writeJsonError(res, status, error instanceof Error ? error.message : String(error));
    return;
  }

  const context = openAiMessagesToContext(body.messages, body.tools);
  const maxTokens = body.max_completion_tokens ?? body.max_tokens;
  const abortController = new AbortController();
  res.once("close", () => {
    if (!res.writableEnded) abortController.abort();
  });

  if (body.stream) {
    res.writeHead(200, {
      "content-type": "text/event-stream; charset=utf-8",
      "cache-control": "no-cache, no-transform",
      connection: "keep-alive",
    });
    const completionId = `chatcmpl-${Date.now()}`;
    const created = Math.floor(Date.now() / 1000);
    try {
      const stream = streamForModel(modelsRegistry, resolved.model, context, {
        ...(resolved.apiKey ? { apiKey: resolved.apiKey } : {}),
        ...(resolved.env ? { env: resolved.env } : {}),
        temperature: body.temperature,
        maxTokens,
        reasoning,
        signal: abortController.signal,
        onPayload: makeOnPayload(resolved, effort),
      });
      for await (const event of stream) {
        if (event.type === "text_delta") {
          const chunk = {
            id: completionId,
            object: "chat.completion.chunk",
            created,
            model: resolved.upstreamModelId,
            choices: [{ index: 0, delta: { content: event.delta }, finish_reason: null }],
          };
          res.write(`data: ${JSON.stringify(chunk)}\n\n`);
        } else if (event.type === "done") {
          const finishReason = event.reason === "toolUse" ? "tool_calls" : event.reason === "length" ? "length" : "stop";
          const chunk = {
            id: completionId,
            object: "chat.completion.chunk",
            created,
            model: resolved.upstreamModelId,
            choices: [{ index: 0, delta: {}, finish_reason: finishReason }],
            usage: {
              prompt_tokens: event.message.usage.input,
              completion_tokens: event.message.usage.output,
              total_tokens: event.message.usage.totalTokens,
            },
          };
          res.write(`data: ${JSON.stringify(chunk)}\n\n`);
          res.write("data: [DONE]\n\n");
        } else if (event.type === "error") {
          res.write(`data: ${JSON.stringify({ error: { message: event.error.errorMessage ?? "Model error" } })}\n\n`);
        }
      }
    } catch (error) {
      res.write(`data: ${JSON.stringify({ error: { message: error instanceof Error ? error.message : String(error) } })}\n\n`);
    } finally {
      res.end();
    }
    return;
  }

  try {
    const message = await completeForModel(modelsRegistry, resolved.model, context, {
      ...(resolved.apiKey ? { apiKey: resolved.apiKey } : {}),
      ...(resolved.env ? { env: resolved.env } : {}),
      temperature: body.temperature,
      maxTokens,
      reasoning,
      signal: abortController.signal,
      onPayload: makeOnPayload(resolved, effort),
    });
    if (message.stopReason === "error") {
      writeJsonError(res, 502, message.errorMessage || "Upstream model request failed");
      return;
    }
    const text = assistantText(message);
    const toolCalls = assistantToolCalls(message);
    const finishReason =
      message.stopReason === "toolUse" ? "tool_calls" : message.stopReason === "length" ? "length" : "stop";
    const payload = JSON.stringify({
      id: message.responseId || `chatcmpl-${Date.now()}`,
      object: "chat.completion",
      created: Math.floor(Date.now() / 1000),
      model: resolved.upstreamModelId,
      choices: [
        {
          index: 0,
          message: {
            role: "assistant",
            content: text || null,
            ...(toolCalls.length > 0
              ? {
                  tool_calls: toolCalls.map((tc) => ({
                    id: tc.id,
                    type: "function",
                    function: { name: tc.name, arguments: JSON.stringify(tc.arguments) },
                  })),
                }
              : {}),
          },
          finish_reason: finishReason,
        },
      ],
      usage: {
        prompt_tokens: message.usage.input,
        completion_tokens: message.usage.output,
        total_tokens: message.usage.totalTokens,
      },
    });
    res.writeHead(200, {
      "content-type": "application/json",
      "content-length": Buffer.byteLength(payload).toString(),
    });
    res.end(payload);
  } catch (error) {
    writeJsonError(res, 502, error instanceof Error ? error.message : String(error));
  }
}

/** OpenAI Responses compatibility endpoint: POST /v1/responses */
export async function handleResponses(
  store: GatewayStore,
  modelsRegistry: MutableModels,
  credentialStore: CredentialStore,
  _req: IncomingMessage,
  res: ServerResponse,
  rawBody: Buffer,
): Promise<void> {
  let body: {
    model?: string;
    instructions?: string;
    input?: unknown;
    max_output_tokens?: number;
    reasoning?: { effort?: RequestedEffort };
    temperature?: number;
  };
  try {
    body = JSON.parse(rawBody.toString("utf8"));
  } catch {
    writeJsonError(res, 400, "Invalid JSON request body", "invalid_request");
    return;
  }
  if (!body?.model || body.input === undefined) {
    writeJsonError(res, 400, "responses requires 'model' and 'input'", "invalid_request");
    return;
  }

  const effort = body.reasoning?.effort;
  const reasoning = effort === "none" ? undefined : effort;
  let resolved: ResolvedRoute;
  try {
    resolved = await resolveRoute(store, modelsRegistry, credentialStore, body.model, reasoning);
  } catch (error) {
    if (error instanceof EnvVarMissingError) {
      writeJsonError(res, 400, error.message, "missing_credential");
      return;
    }
    const status = (error as { status?: number }).status ?? 500;
    writeJsonError(res, status, error instanceof Error ? error.message : String(error));
    return;
  }

  const userText = typeof body.input === "string" ? body.input : JSON.stringify(body.input);
  const context: Context = {
    ...(body.instructions ? { systemPrompt: body.instructions } : {}),
    messages: [{ role: "user", content: userText, timestamp: Date.now() }],
  };

  try {
    const message = await completeForModel(modelsRegistry, resolved.model, context, {
      ...(resolved.apiKey ? { apiKey: resolved.apiKey } : {}),
      ...(resolved.env ? { env: resolved.env } : {}),
      temperature: body.temperature,
      maxTokens: body.max_output_tokens,
      reasoning,
      onPayload: makeOnPayload(resolved, effort),
    });
    if (message.stopReason === "error") {
      writeJsonError(res, 502, message.errorMessage || "Upstream model request failed");
      return;
    }
    const text = assistantText(message);
    const payload = JSON.stringify({
      id: message.responseId || `resp_${Date.now()}`,
      object: "response",
      model: resolved.upstreamModelId,
      status: "completed",
      output: [
        {
          type: "message",
          role: "assistant",
          content: [{ type: "output_text", text }],
        },
      ],
      usage: {
        input_tokens: message.usage.input,
        output_tokens: message.usage.output,
        total_tokens: message.usage.totalTokens,
      },
    });
    res.writeHead(200, {
      "content-type": "application/json",
      "content-length": Buffer.byteLength(payload).toString(),
    });
    res.end(payload);
  } catch (error) {
    writeJsonError(res, 502, error instanceof Error ? error.message : String(error));
  }
}

/** GET /v1/models */
export function handleListModels(store: GatewayStore, res: ServerResponse): void {
  const data = store.allLlmModels().map((item) => ({
    id: item.value.name,
    object: "model",
    owned_by: providerNameOf(item.value.provider) || "gateway",
  }));
  const payload = JSON.stringify({ object: "list", data });
  res.writeHead(200, {
    "content-type": "application/json",
    "content-length": Buffer.byteLength(payload).toString(),
  });
  res.end(payload);
}
