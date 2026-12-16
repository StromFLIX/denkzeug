import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import {
  authenticateAdminToken,
  authenticateDataPlane,
  buildAgentMcpPolicy,
  deriveSubkey,
  isModelAllowed,
  TokenRevocationList,
  type GatewayAuthConfig,
  type ResolvedCaller,
} from "./auth.js";
import { authenticateCliBridge, cliMcpAllowsTool, cliMcpTarget } from "./cli-mcp.js";
import { handleConfigApi } from "./config-api.js";
import { SqliteCredentialStore } from "./credentials.js";
import { handleChatCompletions, handleListModels, handlePiMessages, handleResponses } from "./llm.js";
import { McpFederation } from "./mcp.js";
import { GatewayOAuthManager } from "./oauth.js";
import { createGatewayModels, listBuiltinProviders, listProviderModels } from "./providers.js";
import { handleTrafficRoute } from "./routes.js";
import { GatewayStore } from "./store.js";
import type { McpTargetValue } from "./types.js";
import { createUpstreamTelemetry } from "./upstream-telemetry.js";

const MAX_BODY_BYTES = 256 * 1024 * 1024; // 256 MiB ceiling for large images / tool-heavy chats.

function readBody(req: IncomingMessage, maxBytes: number): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    let total = 0;
    req.on("data", (chunk: Buffer) => {
      total += chunk.length;
      if (total > maxBytes) {
        req.destroy();
        const err = new Error(`Request body exceeded ${maxBytes} bytes`) as Error & { status?: number };
        err.status = 413;
        reject(err);
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks)));
    req.on("error", reject);
  });
}

function writeJsonError(res: ServerResponse, status: number, message: string): void {
  const payload = JSON.stringify({ error: { message } });
  res.writeHead(status, {
    "content-type": "application/json",
    "content-length": Buffer.byteLength(payload).toString(),
  });
  res.end(payload);
}

export interface GatewayServerOptions {
  port: number;
  host?: string;
  /**
   * Optional separate control-plane listener port.
   * - `number` (including `0` for an ephemeral port): starts a dedicated admin listener
   *   and completely removes all admin/config/OAuth/CLI/traffic-route endpoints from the
   *   agent-facing `port` listener.
   * - `null` / `undefined`: single-port mode (used by legacy unit tests that pass no adminPort).
   *   Even in single-port mode, if `auth.adminToken` is configured, admin endpoints require it.
   */
  adminPort?: number | null;
  adminHost?: string;
  healthPort?: number | null;
  dbPath: string;
  legacyDbPath?: string;
  baselineTargets?: McpTargetValue[];
  auth?: GatewayAuthConfig;
}

export interface RunningGateway {
  server: Server;
  adminServer: Server | null;
  healthServer: Server | null;
  store: GatewayStore;
  mcp: McpFederation;
  port: number;
  adminPort: number | null;
  close: () => Promise<void>;
}

export async function startGateway(options: GatewayServerOptions): Promise<RunningGateway> {
  const store = new GatewayStore({
    dbPath: options.dbPath,
    legacyDbPath: options.legacyDbPath,
    baselineTargets: options.baselineTargets,
  });
  const credentialStore = new SqliteCredentialStore(store.getDatabase());
  const modelsRegistry = createGatewayModels(credentialStore);
  const oauth = new GatewayOAuthManager(modelsRegistry, credentialStore, store);
  const mcp = new McpFederation();
  const cliMcp = new McpFederation();
  const upstreamTelemetry = createUpstreamTelemetry();
  const revocations = new TokenRevocationList();
  const authConfig: GatewayAuthConfig = options.auth ?? {};
  const adminAuthRequired = Boolean((authConfig.adminToken ?? "").trim());
  const separateAdminListener = options.adminPort !== null && options.adminPort !== undefined;

  async function handleDataPlaneRequest(
    req: IncomingMessage,
    res: ServerResponse,
    url: URL,
    rawBody: Buffer,
    caller: ResolvedCaller,
  ): Promise<boolean> {
    const isAgent = caller.kind === "agent";
    const allowModel = isAgent ? (modelId: string) => isModelAllowed(caller.claims, modelId) : undefined;

    if (url.pathname === "/mcp") {
      if (isAgent) {
        const policy = buildAgentMcpPolicy(caller.claims);
        await mcp.handleHttp(req, res, rawBody, {
          targets: store.allMcpTargets(),
          prefixTools: true,
          failOpen: true,
          allowedTargets: policy.allowedTargets,
          allowTool: policy.allowTool,
          includeFirstParty: caller.claims.first_party_control !== false,
          ownerId: caller.claims.jti,
        });
      } else {
        await mcp.handleHttp(req, res, rawBody, {
          targets: store.allMcpTargets(),
          prefixTools: true,
          failOpen: true,
          ownerId: caller.kind,
        });
      }
      return true;
    }

    if (url.pathname === "/v1/messages" && req.method === "POST") {
      await handlePiMessages(
        store,
        modelsRegistry,
        credentialStore,
        req,
        res,
        rawBody,
        upstreamTelemetry,
        allowModel,
      );
      return true;
    }
    if (url.pathname === "/v1/chat/completions" && req.method === "POST") {
      await handleChatCompletions(
        store,
        modelsRegistry,
        credentialStore,
        req,
        res,
        rawBody,
        allowModel,
      );
      return true;
    }
    if (url.pathname === "/v1/responses" && req.method === "POST") {
      await handleResponses(
        store,
        modelsRegistry,
        credentialStore,
        req,
        res,
        rawBody,
        allowModel,
      );
      return true;
    }
    if (url.pathname === "/v1/models" && req.method === "GET") {
      handleListModels(store, res, allowModel);
      return true;
    }

    return false;
  }

  async function handleAdminRequest(
    req: IncomingMessage,
    res: ServerResponse,
    url: URL,
    rawBody: Buffer,
  ): Promise<boolean> {
    // Token revocation endpoint for stopped/cancelled agent turns.
    if (url.pathname === "/internal/tokens/revoke" && req.method === "POST") {
      let body: { jti?: unknown; exp?: unknown };
      try {
        body = JSON.parse(rawBody.toString("utf8"));
      } catch {
        writeJsonError(res, 400, "Invalid JSON body");
        return true;
      }
      if (typeof body.jti !== "string" || !body.jti || body.jti.length > 128) {
        writeJsonError(res, 400, "jti is required");
        return true;
      }
      const now = Math.floor(Date.now() / 1000);
      const exp =
        typeof body.exp === "number" && Number.isFinite(body.exp) && body.exp > now
          ? body.exp
          : now + 3600;
      revocations.revoke(body.jti, exp);
      const payload = JSON.stringify({ revoked: true });
      res.writeHead(200, {
        "content-type": "application/json",
        "content-length": Buffer.byteLength(payload).toString(),
      });
      res.end(payload);
      return true;
    }

    // 1. Config & runtime API
    if (handleConfigApi(store, req, res, url, rawBody)) return true;

    // 1b. Built-in pi-ai provider catalog & generic OAuth login flows
    if (url.pathname === "/api/providers" && req.method === "GET") {
      const providers = await listBuiltinProviders(modelsRegistry, credentialStore);
      const payload = JSON.stringify({ providers });
      res.writeHead(200, {
        "content-type": "application/json",
        "content-length": Buffer.byteLength(payload).toString(),
      });
      res.end(payload);
      return true;
    }
    const providerModelsMatch = /^\/api\/providers\/([^/]+)\/models$/u.exec(url.pathname);
    if (providerModelsMatch && req.method === "GET") {
      const providerId = decodeURIComponent(providerModelsMatch[1]);
      const data = listProviderModels(modelsRegistry, providerId);
      if (data === null) {
        writeJsonError(res, 404, `Unknown provider '${providerId}'`);
        return true;
      }
      const payload = JSON.stringify({ object: "list", data });
      res.writeHead(200, {
        "content-type": "application/json",
        "content-length": Buffer.byteLength(payload).toString(),
      });
      res.end(payload);
      return true;
    }
    if (await oauth.handleHttp(req, res, url, rawBody)) return true;

    // 2. Backend-only CLI bridge
    if (url.pathname === "/internal/cli/mcp") {
      const name = req.headers["x-denkzeug-cli-target"];
      const configured = store.allMcpTargets().find((target) => target.name === name);
      const target = configured && cliMcpTarget(configured);
      await cliMcp.handleHttp(req, res, rawBody, {
        targets: target ? [target] : [],
        prefixTools: true,
        failOpen: true,
        allowTool: cliMcpAllowsTool,
      });
      return true;
    }

    // 3. Custom traffic.route resources (discovery proxies & isolated MCP probes)
    if (await handleTrafficRoute(store, mcp, req, res, url, rawBody)) return true;

    return false;
  }

  function isAdminRoutePath(pathname: string): boolean {
    return (
      pathname === "/api/runtime" ||
      pathname === "/api/config/effective" ||
      pathname.startsWith("/api/config/resources/") ||
      pathname === "/api/providers" ||
      pathname.startsWith("/api/providers/") ||
      pathname === "/internal/cli/mcp" ||
      pathname === "/internal/tokens/revoke"
    );
  }

  // Primary (agent-facing data plane) HTTP server.
  // When `separateAdminListener` is true, admin routes are NEVER served on this port.
  const server = createServer(async (req: IncomingMessage, res: ServerResponse) => {
    const hostHeader = req.headers.host || "localhost";
    const url = new URL(req.url || "/", `http://${hostHeader}`);

    if ((url.pathname === "/healthz" || url.pathname === "/healthz/ready") && req.method === "GET") {
      res.writeHead(200, { "content-type": "text/plain" });
      res.end("ok\n");
      return;
    }

    if (separateAdminListener) {
      const caller = authenticateDataPlane(req, authConfig, revocations);
      if (!caller) {
        writeJsonError(res, 401, "Unauthorized");
        return;
      }

      let rawBody: Buffer;
      try {
        rawBody =
          req.method === "GET" || req.method === "HEAD" || req.method === "DELETE"
            ? Buffer.alloc(0)
            : await readBody(req, MAX_BODY_BYTES);
      } catch (error) {
        const status = (error as { status?: number }).status ?? 400;
        if (!res.headersSent) {
          writeJsonError(res, status, error instanceof Error ? error.message : "Bad request");
        }
        return;
      }

      try {
        if (await handleDataPlaneRequest(req, res, url, rawBody, caller)) return;
        writeJsonError(res, 404, `Not found: ${url.pathname}`);
      } catch (error) {
        if (!res.headersSent) {
          writeJsonError(res, 500, error instanceof Error ? error.message : "Internal error");
        } else {
          res.end();
        }
      }
      return;
    }

    // Single-port mode (used by in-process tests that do not specify `adminPort`).
    const cliBridge = url.pathname === "/internal/cli/mcp";
    if (cliBridge) {
      const cliAuthorized =
        authenticateCliBridge(req.headers.authorization, process.env.CLI_OAUTH_TOKEN) ||
        (adminAuthRequired && authenticateAdminToken(req, authConfig.adminToken));
      if (!cliAuthorized) {
        res.writeHead(401);
        res.end();
        return;
      }
    }

    let rawBody: Buffer;
    try {
      rawBody =
        req.method === "GET" || req.method === "HEAD" || req.method === "DELETE"
          ? Buffer.alloc(0)
          : await readBody(req, cliBridge ? 2 * 1024 * 1024 : MAX_BODY_BYTES);
    } catch (error) {
      const status = (error as { status?: number }).status ?? 400;
      if (!res.headersSent) {
        writeJsonError(res, status, error instanceof Error ? error.message : "Bad request");
      }
      return;
    }

    try {
      const isDataPath =
        url.pathname === "/mcp" ||
        url.pathname === "/v1/messages" ||
        url.pathname === "/v1/chat/completions" ||
        url.pathname === "/v1/responses" ||
        url.pathname === "/v1/models";

      if (isDataPath) {
        const caller = authenticateDataPlane(req, authConfig, revocations);
        if (!caller) {
          writeJsonError(res, 401, "Unauthorized");
          return;
        }
        if (await handleDataPlaneRequest(req, res, url, rawBody, caller)) return;
      }

      if (adminAuthRequired && !cliBridge && !authenticateAdminToken(req, authConfig.adminToken)) {
        writeJsonError(res, isAdminRoutePath(url.pathname) ? 401 : 404, isAdminRoutePath(url.pathname) ? "Unauthorized" : `Not found: ${url.pathname}`);
        return;
      }

      if (await handleAdminRequest(req, res, url, rawBody)) return;

      writeJsonError(res, 404, `Not found: ${url.pathname}`);
    } catch (error) {
      if (!res.headersSent) {
        writeJsonError(res, 500, error instanceof Error ? error.message : "Internal error");
      } else {
        res.end();
      }
    }
  });

  // Allow long-running MCP tool calls (up to 615s) and long LLM streams without Node socket timeouts.
  server.requestTimeout = 0;
  server.headersTimeout = 60_000;
  server.keepAliveTimeout = 65_000;

  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(options.port, options.host ?? "0.0.0.0", () => {
      server.off("error", reject);
      resolve();
    });
  });

  const addr = server.address();
  const actualPort = typeof addr === "object" && addr ? addr.port : options.port;

  let adminServer: Server | null = null;
  let actualAdminPort: number | null = null;
  if (separateAdminListener) {
    adminServer = createServer(async (req: IncomingMessage, res: ServerResponse) => {
      const hostHeader = req.headers.host || "localhost";
      const url = new URL(req.url || "/", `http://${hostHeader}`);

      if ((url.pathname === "/healthz" || url.pathname === "/healthz/ready") && req.method === "GET") {
        res.writeHead(200, { "content-type": "text/plain" });
        res.end("ok\n");
        return;
      }

      const cliBridge = url.pathname === "/internal/cli/mcp";
      const authorized = adminAuthRequired
        ? authenticateAdminToken(req, authConfig.adminToken) ||
          (cliBridge && authenticateCliBridge(req.headers.authorization, process.env.CLI_OAUTH_TOKEN))
        : !cliBridge || authenticateCliBridge(req.headers.authorization, process.env.CLI_OAUTH_TOKEN);

      if (!authorized) {
        writeJsonError(res, 401, "Unauthorized");
        return;
      }

      let rawBody: Buffer;
      try {
        rawBody =
          req.method === "GET" || req.method === "HEAD" || req.method === "DELETE"
            ? Buffer.alloc(0)
            : await readBody(req, cliBridge ? 2 * 1024 * 1024 : MAX_BODY_BYTES);
      } catch (error) {
        const status = (error as { status?: number }).status ?? 400;
        if (!res.headersSent) {
          writeJsonError(res, status, error instanceof Error ? error.message : "Bad request");
        }
        return;
      }

      try {
        if (await handleAdminRequest(req, res, url, rawBody)) return;
        if (await handleDataPlaneRequest(req, res, url, rawBody, { kind: "admin" })) return;
        writeJsonError(res, 404, `Not found: ${url.pathname}`);
      } catch (error) {
        if (!res.headersSent) {
          writeJsonError(res, 500, error instanceof Error ? error.message : "Internal error");
        } else {
          res.end();
        }
      }
    });
    adminServer.requestTimeout = 0;
    adminServer.headersTimeout = 60_000;
    adminServer.keepAliveTimeout = 65_000;

    await new Promise<void>((resolve, reject) => {
      adminServer!.once("error", reject);
      adminServer!.listen(options.adminPort!, options.adminHost ?? options.host ?? "0.0.0.0", () => {
        adminServer!.off("error", reject);
        resolve();
      });
    });
    const adminAddr = adminServer.address();
    actualAdminPort = typeof adminAddr === "object" && adminAddr ? adminAddr.port : options.adminPort!;
  }

  let healthServer: Server | null = null;
  if (options.healthPort !== null && options.healthPort !== undefined) {
    healthServer = createServer((req, res) => {
      const path = (req.url || "/").split("?")[0];
      if (path === "/healthz" || path === "/healthz/ready") {
        res.writeHead(200, { "content-type": "text/plain" });
        res.end("ok\n");
        return;
      }
      res.writeHead(404);
      res.end();
    });
    await new Promise<void>((resolve, reject) => {
      healthServer!.once("error", reject);
      healthServer!.listen(options.healthPort!, "127.0.0.1", () => {
        healthServer!.off("error", reject);
        resolve();
      });
    });
  }

  return {
    server,
    adminServer,
    healthServer,
    store,
    mcp,
    port: actualPort,
    adminPort: actualAdminPort,
    close: async () => {
      oauth.close();
      await Promise.all([mcp.closeAll(), cliMcp.closeAll()]);
      await Promise.all([
        new Promise<void>((resolve) => server.close(() => resolve())),
        adminServer ? new Promise<void>((resolve) => adminServer!.close(() => resolve())) : Promise.resolve(),
        healthServer ? new Promise<void>((resolve) => healthServer!.close(() => resolve())) : Promise.resolve(),
      ]);
      await upstreamTelemetry.close();
      store.close();
    },
  };
}

function defaultBaselineTargets(): McpTargetValue[] {
  if (process.env.GATEWAY_NO_BASELINE_TARGETS === "1") return [];
  const workflowUrl = (process.env.WORKFLOW_MCP_URL ?? "http://workflow-mcp:8000/mcp").trim();
  if (!workflowUrl) return [];
  return [{ name: "workflows", mcp: { host: workflowUrl } }];
}

function startCliOauthSupervisor(effectiveAdminToken: string): ChildProcess | null {
  const token = (process.env.CLI_OAUTH_TOKEN ?? "").trim() || effectiveAdminToken;
  if (!token) return null;
  const script = process.env.CLI_OAUTH_SCRIPT || "/app/cli_oauth.py";
  if (!existsSync(script)) return null;
  const child = spawn("python3", [script], {
    stdio: "inherit",
    detached: true,
    env: { ...process.env, CLI_OAUTH_TOKEN: token },
  });
  return child;
}

const isMain =
  process.argv[1] !== undefined &&
  (process.argv[1].endsWith("/index.js") || process.argv[1].endsWith("/index.ts"));

if (isMain) {
  const port = Number(process.env.GATEWAY_PORT || "4000");
  const adminPortRaw = process.env.GATEWAY_ADMIN_PORT;
  const adminPort =
    adminPortRaw === undefined || adminPortRaw === "" || adminPortRaw === "0"
      ? null
      : Number(adminPortRaw);
  const adminToken = (
    process.env.GATEWAY_ADMIN_TOKEN?.trim() ||
    (process.env.INTERNAL_TOKEN?.trim()
      ? deriveSubkey(process.env.INTERNAL_TOKEN.trim(), "admin-token-v1").toString("hex")
      : "")
  );
  const workerToken = (
    process.env.GATEWAY_WORKER_TOKEN?.trim() ||
    (process.env.INTERNAL_TOKEN?.trim()
      ? deriveSubkey(process.env.INTERNAL_TOKEN.trim(), "worker-token-v1").toString("hex")
      : "")
  );
  const signingKey = (process.env.GATEWAY_TOKEN_SIGNING_KEY ?? "").trim();

  if (adminPort !== null && !adminToken) {
    console.error("[gateway] GATEWAY_ADMIN_PORT requires GATEWAY_ADMIN_TOKEN; refusing unauthenticated admin plane");
    process.exit(1);
  }
  if (process.env.AGENTGATEWAY_ENV === "container" && !adminToken) {
    console.error("[gateway] Container mode requires GATEWAY_ADMIN_TOKEN; refusing unauthenticated gateway");
    process.exit(1);
  }

  const healthPortRaw = process.env.GATEWAY_HEALTH_PORT ?? "15021";
  const healthPort = healthPortRaw === "0" || healthPortRaw === "" ? null : Number(healthPortRaw);
  const dbPath = process.env.GATEWAY_DB_PATH || "/data/gateway.db";
  const legacyDbPath = process.env.GATEWAY_LEGACY_DB_PATH || "/data/agentgateway.db";

  const running = await startGateway({
    port,
    adminPort,
    healthPort,
    dbPath,
    legacyDbPath,
    baselineTargets: defaultBaselineTargets(),
    auth: {
      adminToken: adminToken || undefined,
      workerToken: workerToken || undefined,
      signingKey: signingKey || undefined,
    },
  });
  console.error(
    `[gateway] Denkzeug gateway listening on :${running.port}` +
      (running.adminPort !== null ? ` (admin=:${running.adminPort})` : "") +
      ` (db=${dbPath})`,
  );

  let cliOauth = startCliOauthSupervisor(adminToken);
  let stopping = false;

  const stop = async () => {
    if (stopping) return;
    stopping = true;
    if (cliOauth?.pid) {
      try {
        process.kill(-cliOauth.pid, "SIGTERM");
      } catch {
        try {
          cliOauth.kill("SIGTERM");
        } catch {
          /* ignore */
        }
      }
    }
    await running.close();
    process.exit(0);
  };

  if (cliOauth) {
    cliOauth.on("exit", (code, signal) => {
      if (!stopping) {
        console.error(`[gateway] cli_oauth exited unexpectedly (code=${code}, signal=${signal}); restarting`);
        setTimeout(() => {
          if (!stopping) cliOauth = startCliOauthSupervisor(adminToken);
        }, 1000).unref();
      }
    });
  }

  process.on("SIGTERM", () => void stop());
  process.on("SIGINT", () => void stop());
}
