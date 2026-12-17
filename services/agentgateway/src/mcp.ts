import { randomUUID } from "node:crypto";
import type { IncomingMessage, ServerResponse } from "node:http";
import { StdioMcpClient } from "./stdio.js";
import { parseDurationMs, resolveEnvRef, type McpTargetValue } from "./types.js";

export const MCP_TARGETS_HEADER = "x-nautionette-mcp-targets";
const DEFAULT_HTTP_TIMEOUT_MS = 615_000;
const SESSION_IDLE_MS = 30 * 60_000;

interface JsonRpcRequest {
  jsonrpc?: string;
  id?: string | number | null;
  method?: string;
  params?: Record<string, unknown>;
}

interface UpstreamSession {
  target: McpTargetValue;
  kind: "http" | "stdio";
  httpUrl?: string;
  httpHeaders?: Record<string, string>;
  hasCustomHeaders?: boolean;
  httpSessionId?: string;
  protocolVersion?: string;
  timeoutMs: number;
  stdio?: StdioMcpClient;
  initialized: boolean;
}

interface GatewayMcpSession {
  id: string;
  protocolVersion: string;
  initParams: Record<string, unknown>;
  prefixTools: boolean;
  failOpen: boolean;
  targets: McpTargetValue[];
  allowTool?: (target: McpTargetValue, name: string) => boolean;
  ownerId?: string;
  upstreams: Map<string, UpstreamSession>;
  lastAccess: number;
}

function buildUpstreamHeaders(target: McpTargetValue): Record<string, string> {
  const headers: Record<string, string> = Object.assign(Object.create(null), {
    "content-type": "application/json",
    accept: "application/json, text/event-stream",
  });
  const extra = target.policies?.requestHeaderModifier?.set;
  if (extra) {
    for (const [key, value] of Object.entries(extra)) {
      headers[key.toLowerCase()] = value;
    }
  }
  const authKey = target.policies?.backendAuth?.key;
  if (authKey?.value) {
    const resolved = resolveEnvRef(authKey.value);
    const headerName = authKey.location?.header?.name?.toLowerCase();
    if (headerName) {
      headers[headerName] = resolved;
    } else {
      headers["authorization"] = /^bearer\s+/iu.test(resolved) ? resolved : `Bearer ${resolved}`;
    }
  }
  return headers;
}

function buildUpstreamUrl(target: McpTargetValue): string {
  const raw = target.mcp?.host;
  if (!raw) throw new Error(`Target '${target.name}' is missing mcp.host`);
  const authQuery = target.policies?.backendAuth?.key?.location?.query?.name;
  if (authQuery && target.policies?.backendAuth?.key?.value) {
    const url = new URL(raw);
    url.searchParams.set(authQuery, resolveEnvRef(target.policies.backendAuth.key.value));
    return url.toString();
  }
  return raw;
}

async function parseJsonRpcHttpResponse(response: Response): Promise<Record<string, unknown>> {
  const contentType = response.headers.get("content-type") ?? "";
  const text = await response.text();
  if (!text.trim()) return {};
  if (contentType.includes("text/event-stream")) {
    let lastPayload: Record<string, unknown> = {};
    for (const rawLine of text.split(/\r?\n/u)) {
      const line = rawLine.trim();
      if (!line.startsWith("data:")) continue;
      const data = line.slice(5).trim();
      if (!data || data === "[DONE]") continue;
      try {
        const parsed = JSON.parse(data) as Record<string, unknown>;
        lastPayload = parsed;
        if ("result" in parsed || "error" in parsed) {
          return parsed;
        }
      } catch {
        /* ignore non-JSON SSE data frames */
      }
    }
    return lastPayload;
  }
  return JSON.parse(text) as Record<string, unknown>;
}

async function httpRpc(
  upstream: UpstreamSession,
  method: string,
  params: Record<string, unknown>,
  requestId: string | number | null,
  signal?: AbortSignal,
): Promise<Record<string, unknown>> {
  const headers: Record<string, string> = { ...(upstream.httpHeaders ?? {}) };
  if (upstream.httpSessionId) {
    headers["mcp-session-id"] = upstream.httpSessionId;
  }
  if (upstream.protocolVersion) {
    headers["mcp-protocol-version"] = upstream.protocolVersion;
  }
  const body: Record<string, unknown> = { jsonrpc: "2.0", method, params };
  if (requestId !== null) body.id = requestId;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(new Error(`Upstream MCP '${upstream.target.name}' timed out`)), upstream.timeoutMs);
  timer.unref();
  const onParentAbort = () => controller.abort(signal?.reason);
  signal?.addEventListener("abort", onParentAbort, { once: true });

  try {
    const response = await fetch(upstream.httpUrl!, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
      // Fetch strips Authorization on a cross-origin redirect but not custom secrets.
      redirect: upstream.hasCustomHeaders ? "error" : "follow",
      signal: controller.signal,
    });
    const returnedSession = response.headers.get("mcp-session-id");
    if (returnedSession) {
      upstream.httpSessionId = returnedSession;
    }
    if (!response.ok) {
      // The response can echo a custom API key. Don't expose it in the gateway error.
      let detail = "";
      if (upstream.hasCustomHeaders) {
        await response.body?.cancel().catch(() => {});
      } else {
        const errText = (await response.text().catch(() => "")).slice(0, 512);
        if (errText) detail = `: ${errText}`;
      }
      const err = new Error(`Upstream MCP '${upstream.target.name}' HTTP ${response.status}${detail}`) as Error & {
        status?: number;
      };
      err.status = response.status;
      throw err;
    }
    if (requestId === null || response.status === 202 || response.status === 204) {
      await response.arrayBuffer().catch(() => {});
      return {};
    }
    return await parseJsonRpcHttpResponse(response);
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener("abort", onParentAbort);
  }
}

async function ensureUpstreamInitialized(
  session: GatewayMcpSession,
  target: McpTargetValue,
  signal?: AbortSignal,
): Promise<UpstreamSession> {
  const existing = session.upstreams.get(target.name);
  if (existing?.initialized) return existing;

  const timeoutMs = parseDurationMs(target.policies?.http?.requestTimeout, DEFAULT_HTTP_TIMEOUT_MS);
  if (target.stdio) {
    const stdio = new StdioMcpClient(target);
    const upstream: UpstreamSession = {
      target,
      kind: "stdio",
      timeoutMs,
      stdio,
      initialized: false,
    };
    session.upstreams.set(target.name, upstream);
    try {
      const initReply = await stdio.request("initialize", session.initParams);
      if (initReply.error) {
        throw new Error(`Upstream stdio '${target.name}' initialize failed`);
      }
      const result = (initReply.result as Record<string, unknown> | undefined) ?? {};
      upstream.protocolVersion =
        typeof result.protocolVersion === "string" ? result.protocolVersion : session.protocolVersion;
      stdio.notify("notifications/initialized", {});
      upstream.initialized = true;
      return upstream;
    } catch (error) {
      session.upstreams.delete(target.name);
      await stdio.close();
      throw error;
    }
  }

  const upstream: UpstreamSession = {
    target,
    kind: "http",
    httpUrl: buildUpstreamUrl(target),
    httpHeaders: buildUpstreamHeaders(target),
    hasCustomHeaders: Object.keys(target.policies?.requestHeaderModifier?.set ?? {}).length > 0,
    timeoutMs,
    initialized: false,
  };
  session.upstreams.set(target.name, upstream);
  try {
    const initReply = await httpRpc(upstream, "initialize", session.initParams, 1, signal);
    if (initReply.error) {
      throw new Error(`Upstream HTTP '${target.name}' initialize failed`);
    }
    const result = (initReply.result as Record<string, unknown> | undefined) ?? {};
    upstream.protocolVersion =
      typeof result.protocolVersion === "string" ? result.protocolVersion : session.protocolVersion;
    await httpRpc(upstream, "notifications/initialized", {}, null, signal).catch(() => {});
    upstream.initialized = true;
    return upstream;
  } catch (error) {
    session.upstreams.delete(target.name);
    throw error;
  }
}

async function closeUpstream(upstream: UpstreamSession): Promise<void> {
  if (upstream.kind === "stdio" && upstream.stdio) {
    await upstream.stdio.close();
    return;
  }
  if (upstream.kind === "http" && upstream.httpSessionId && upstream.httpUrl) {
    const headers: Record<string, string> = { ...(upstream.httpHeaders ?? {}) };
    headers["mcp-session-id"] = upstream.httpSessionId;
    if (upstream.protocolVersion) {
      headers["mcp-protocol-version"] = upstream.protocolVersion;
    }
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 3000);
      timer.unref();
      try {
        await fetch(upstream.httpUrl, {
          method: "DELETE", headers, signal: controller.signal,
          redirect: upstream.hasCustomHeaders ? "error" : "follow",
        });
      } finally {
        clearTimeout(timer);
      }
    } catch {
      /* best-effort upstream teardown */
    }
  }
}

function filterTargetsForRequest(
  targets: McpTargetValue[],
  headerValue: string | string[] | undefined,
  options: {
    allowedTargets?: Set<string> | null;
    includeFirstParty?: boolean;
  } = {},
): McpTargetValue[] {
  let active = targets.filter((t) => t.condition?.trim() !== "false");
  if (options.allowedTargets) {
    active = active.filter((t) => options.allowedTargets!.has(t.name));
  }
  if (headerValue === undefined) return active;
  const raw = Array.isArray(headerValue) ? headerValue.join(",") : headerValue;
  const requested = new Set(
    raw
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean),
  );
  const includeFirstParty = options.includeFirstParty !== false;
  // First-party targets (backend and baseline workflows) stay available under scoped target headers
  // when permitted by the caller's policy (still constrained by allowedTargets and allowTool).
  return active.filter(
    (t) =>
      (includeFirstParty && (t.name === "backend" || t.name === "workflows")) ||
      requested.has(t.name),
  );
}

function writeJson(
  res: ServerResponse,
  status: number,
  body: unknown,
  extraHeaders: Record<string, string> = {},
): void {
  const payload = JSON.stringify(body);
  res.writeHead(status, {
    "content-type": "application/json",
    "content-length": Buffer.byteLength(payload).toString(),
    ...extraHeaders,
  });
  res.end(payload);
}

export class McpFederation {
  private readonly sessions = new Map<string, GatewayMcpSession>();
  private readonly reaper: NodeJS.Timeout;

  constructor() {
    this.reaper = setInterval(() => {
      const cutoff = Date.now() - SESSION_IDLE_MS;
      for (const [id, session] of this.sessions.entries()) {
        if (session.lastAccess < cutoff) {
          void this.closeSession(id);
        }
      }
    }, 60_000);
    this.reaper.unref();
  }

  async closeSession(sessionId: string): Promise<void> {
    const session = this.sessions.get(sessionId);
    if (!session) return;
    this.sessions.delete(sessionId);
    await Promise.allSettled([...session.upstreams.values()].map(closeUpstream));
  }

  async closeAll(): Promise<void> {
    clearInterval(this.reaper);
    await Promise.allSettled([...this.sessions.keys()].map((id) => this.closeSession(id)));
  }

  async handleHttp(
    req: IncomingMessage,
    res: ServerResponse,
    rawBody: Buffer,
    options: {
      targets: McpTargetValue[];
      prefixTools: boolean;
      failOpen: boolean;
      allowTool?: (target: McpTargetValue, name: string) => boolean;
      allowedTargets?: Set<string> | null;
      includeFirstParty?: boolean;
      ownerId?: string;
    },
  ): Promise<void> {
    const sessionHeader = req.headers["mcp-session-id"];
    const sessionId = typeof sessionHeader === "string" ? sessionHeader.trim() : "";

    if (req.method === "DELETE") {
      if (sessionId) {
        const existing = this.sessions.get(sessionId);
        if (existing && (!existing.ownerId || existing.ownerId === options.ownerId)) {
          await this.closeSession(sessionId);
        }
      }
      res.writeHead(204);
      res.end();
      return;
    }

    if (req.method !== "POST") {
      writeJson(res, 405, {
        jsonrpc: "2.0",
        id: null,
        error: { code: -32600, message: "Method not allowed" },
      });
      return;
    }

    let message: JsonRpcRequest;
    try {
      message = JSON.parse(rawBody.toString("utf8")) as JsonRpcRequest;
    } catch {
      writeJson(res, 400, {
        jsonrpc: "2.0",
        id: null,
        error: { code: -32700, message: "fail to deserialize request body" },
      });
      return;
    }

    const method = message.method;
    const id = message.id ?? null;
    const params = (message.params && typeof message.params === "object" ? message.params : {}) as Record<
      string,
      unknown
    >;

    if (method === "initialize") {
      const requestedVersion =
        typeof params.protocolVersion === "string" && params.protocolVersion
          ? params.protocolVersion
          : "2025-06-18";
      const scopedTargets = filterTargetsForRequest(options.targets, req.headers[MCP_TARGETS_HEADER], {
        allowedTargets: options.allowedTargets,
        includeFirstParty: options.includeFirstParty,
      });
      const newSessionId = randomUUID();
      const session: GatewayMcpSession = {
        id: newSessionId,
        protocolVersion: requestedVersion,
        initParams: params,
        prefixTools: options.prefixTools,
        failOpen: options.failOpen,
        targets: scopedTargets,
        allowTool: options.allowTool,
        ownerId: options.ownerId,
        upstreams: new Map(),
        lastAccess: Date.now(),
      };
      this.sessions.set(newSessionId, session);

      // For isolated single-target probes (failOpen=false), verify upstream handshake immediately.
      if (!options.failOpen) {
        if (scopedTargets.length === 0) {
          this.sessions.delete(newSessionId);
          writeJson(res, 502, {
            jsonrpc: "2.0",
            id,
            error: { code: -32000, message: "No MCP targets available" },
          });
          return;
        }
        const abortController = new AbortController();
        res.once("close", () => {
          if (!res.writableEnded) abortController.abort();
        });
        try {
          const upstream = await ensureUpstreamInitialized(session, scopedTargets[0], abortController.signal);
          session.protocolVersion = upstream.protocolVersion || requestedVersion;
        } catch (error) {
          await this.closeSession(newSessionId);
          const status = (error as { status?: number }).status;
          writeJson(res, status && status >= 400 && status < 600 ? status : 502, {
            jsonrpc: "2.0",
            id,
            error: { code: -32000, message: error instanceof Error ? error.message : "MCP initialize failed" },
          });
          return;
        }
      }

      writeJson(
        res,
        200,
        {
          jsonrpc: "2.0",
          id,
          result: {
            protocolVersion: session.protocolVersion,
            capabilities: { tools: { listChanged: false } },
            serverInfo: { name: "denkzeug-gateway", version: "1.0.0" },
          },
        },
        {
          "mcp-session-id": newSessionId,
          "mcp-protocol-version": session.protocolVersion,
        },
      );
      return;
    }

    if (!sessionId) {
      writeJson(res, 400, {
        jsonrpc: "2.0",
        id,
        error: { code: -32600, message: "session header is required" },
      });
      return;
    }

    const session = this.sessions.get(sessionId);
    if (!session || (session.ownerId && session.ownerId !== options.ownerId)) {
      writeJson(res, 404, {
        jsonrpc: "2.0",
        id,
        error: { code: -32000, message: "invalid session ID" },
      });
      return;
    }
    session.lastAccess = Date.now();

    if (method === "notifications/initialized" || method === "notifications/cancelled") {
      res.writeHead(202, { "mcp-session-id": session.id });
      res.end();
      return;
    }

    if (method === "ping") {
      writeJson(res, 200, { jsonrpc: "2.0", id, result: {} }, { "mcp-session-id": session.id });
      return;
    }

    const abortController = new AbortController();
    res.once("close", () => {
      if (!res.writableEnded) abortController.abort();
    });

    if (method === "tools/list") {
      await this.handleToolsList(session, id, res, abortController.signal);
      return;
    }

    if (method === "tools/call") {
      await this.handleToolsCall(session, id, params, res, abortController.signal);
      return;
    }

    writeJson(
      res,
      200,
      {
        jsonrpc: "2.0",
        id,
        error: { code: -32601, message: `Method not found: ${String(method)}` },
      },
      { "mcp-session-id": session.id },
    );
  }

  private async listTargetTools(
    session: GatewayMcpSession,
    target: McpTargetValue,
    signal: AbortSignal,
  ): Promise<Array<Record<string, unknown>>> {
    const upstream = await ensureUpstreamInitialized(session, target, signal);
    const tools: Array<Record<string, unknown>> = [];
    let cursor: string | undefined;
    const seen = new Set<string>();
    for (let page = 0; page < 100; page++) {
      const reqParams = cursor ? { cursor } : {};
      const reply =
        upstream.kind === "stdio"
          ? await upstream.stdio!.request("tools/list", reqParams, upstream.timeoutMs)
          : await httpRpc(upstream, "tools/list", reqParams, page + 2, signal);
      if (reply.error) {
        throw new Error(`tools/list failed for '${target.name}'`);
      }
      const result = (reply.result as Record<string, unknown> | undefined) ?? {};
      const pageTools = Array.isArray(result.tools) ? (result.tools as Array<Record<string, unknown>>) : [];
      for (const tool of pageTools) {
        if (!tool || typeof tool !== "object" || typeof tool.name !== "string") continue;
        if (session.allowTool && !session.allowTool(target, tool.name)) continue;
        tools.push({
          ...tool,
          name: session.prefixTools ? `${target.name}_${tool.name}` : tool.name,
          // Federated group identity comes from the gateway, not the upstream or the name prefix.
          ...(session.prefixTools ? { server: target.name } : {}),
        });
      }
      const next = result.nextCursor;
      if (typeof next !== "string" || !next) break;
      if (seen.has(next)) break;
      seen.add(next);
      cursor = next;
    }
    return tools;
  }

  private async handleToolsList(
    session: GatewayMcpSession,
    id: string | number | null,
    res: ServerResponse,
    signal: AbortSignal,
  ): Promise<void> {
    if (session.targets.length === 0) {
      writeJson(res, 200, { jsonrpc: "2.0", id, result: { tools: [] } }, { "mcp-session-id": session.id });
      return;
    }

    const settled = await Promise.allSettled(
      session.targets.map((target) => this.listTargetTools(session, target, signal)),
    );

    const allTools: Array<Record<string, unknown>> = [];
    let successes = 0;
    let firstError: unknown;
    for (const outcome of settled) {
      if (outcome.status === "fulfilled") {
        successes++;
        allTools.push(...outcome.value);
      } else if (firstError === undefined) {
        firstError = outcome.reason;
      }
    }

    if (successes === 0 || (!session.failOpen && firstError !== undefined)) {
      const status = (firstError as { status?: number } | undefined)?.status;
      writeJson(
        res,
        status && status >= 400 && status < 600 ? status : 502,
        {
          jsonrpc: "2.0",
          id,
          error: {
            code: -32000,
            message: firstError instanceof Error ? firstError.message : "All MCP targets failed",
          },
        },
        { "mcp-session-id": session.id },
      );
      return;
    }

    writeJson(
      res,
      200,
      { jsonrpc: "2.0", id, result: { tools: allTools } },
      { "mcp-session-id": session.id },
    );
  }

  private resolveToolTarget(
    session: GatewayMcpSession,
    toolName: string,
  ): { target: McpTargetValue; remoteName: string } | undefined {
    if (!session.prefixTools) {
      const target = session.targets[0];
      return target ? { target, remoteName: toolName } : undefined;
    }
    // Longest target prefix wins so target "foo_bar" beats "foo".
    const sorted = [...session.targets].sort((a, b) => b.name.length - a.name.length);
    for (const target of sorted) {
      const prefix = `${target.name}_`;
      if (toolName.startsWith(prefix)) {
        return { target, remoteName: toolName.slice(prefix.length) };
      }
    }
    return undefined;
  }

  private async handleToolsCall(
    session: GatewayMcpSession,
    id: string | number | null,
    params: Record<string, unknown>,
    res: ServerResponse,
    signal: AbortSignal,
  ): Promise<void> {
    const toolName = typeof params.name === "string" ? params.name : "";
    if (!toolName) {
      writeJson(
        res,
        400,
        { jsonrpc: "2.0", id, error: { code: -32602, message: "invalid request parameters" } },
        { "mcp-session-id": session.id },
      );
      return;
    }
    const resolved = this.resolveToolTarget(session, toolName);
    if (!resolved || (session.allowTool && !session.allowTool(resolved.target, resolved.remoteName))) {
      writeJson(
        res,
        200,
        { jsonrpc: "2.0", id, error: { code: -32602, message: `Unknown tool: ${toolName}` } },
        { "mcp-session-id": session.id },
      );
      return;
    }

    try {
      const upstream = await ensureUpstreamInitialized(session, resolved.target, signal);
      // Forward arguments verbatim, preserving hidden capability keys (e.g. __denkzeug_actor) and _meta.
      const callParams: Record<string, unknown> = {
        ...params,
        name: resolved.remoteName,
      };
      const reply =
        upstream.kind === "stdio"
          ? await upstream.stdio!.request("tools/call", callParams, upstream.timeoutMs)
          : await httpRpc(upstream, "tools/call", callParams, id ?? 100, signal);

      if ("error" in reply) {
        writeJson(
          res,
          200,
          { jsonrpc: "2.0", id, error: reply.error },
          { "mcp-session-id": session.id },
        );
        return;
      }
      writeJson(
        res,
        200,
        { jsonrpc: "2.0", id, result: reply.result ?? {} },
        { "mcp-session-id": session.id },
      );
    } catch (error) {
      const status = (error as { status?: number }).status;
      writeJson(
        res,
        status && status >= 400 && status < 600 ? status : 502,
        {
          jsonrpc: "2.0",
          id,
          error: {
            code: -32000,
            message: error instanceof Error ? error.message : "MCP tool call failed",
          },
        },
        { "mcp-session-id": session.id },
      );
    }
  }
}
