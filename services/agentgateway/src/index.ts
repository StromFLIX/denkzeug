import { spawn, type ChildProcess } from "node:child_process";
import { existsSync } from "node:fs";
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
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

export interface GatewayServerOptions {
  port: number;
  host?: string;
  healthPort?: number | null;
  dbPath: string;
  legacyDbPath?: string;
  baselineTargets?: McpTargetValue[];
}

export interface RunningGateway {
  server: Server;
  healthServer: Server | null;
  store: GatewayStore;
  mcp: McpFederation;
  port: number;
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

  const server = createServer(async (req: IncomingMessage, res: ServerResponse) => {
    const hostHeader = req.headers.host || "localhost";
    const url = new URL(req.url || "/", `http://${hostHeader}`);

    if ((url.pathname === "/healthz" || url.pathname === "/healthz/ready") && req.method === "GET") {
      res.writeHead(200, { "content-type": "text/plain" });
      res.end("ok\n");
      return;
    }

    const cliBridge = url.pathname === "/internal/cli/mcp";
    if (cliBridge && !authenticateCliBridge(req.headers.authorization, process.env.CLI_OAUTH_TOKEN)) {
      res.writeHead(401);
      res.end();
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
        res.writeHead(status, { "content-type": "application/json" });
        res.end(JSON.stringify({ error: { message: error instanceof Error ? error.message : "Bad request" } }));
      }
      return;
    }

    try {
      // 1. Config & runtime API
      if (handleConfigApi(store, req, res, url, rawBody)) return;

      // 1b. Built-in pi-ai provider catalog & generic OAuth login flows
      if (url.pathname === "/api/providers" && req.method === "GET") {
        const providers = await listBuiltinProviders(modelsRegistry, credentialStore);
        const payload = JSON.stringify({ providers });
        res.writeHead(200, {
          "content-type": "application/json",
          "content-length": Buffer.byteLength(payload).toString(),
        });
        res.end(payload);
        return;
      }
      const providerModelsMatch = /^\/api\/providers\/([^/]+)\/models$/u.exec(url.pathname);
      if (providerModelsMatch && req.method === "GET") {
        const providerId = decodeURIComponent(providerModelsMatch[1]);
        const data = listProviderModels(modelsRegistry, providerId);
        if (data === null) {
          res.writeHead(404, { "content-type": "application/json" });
          res.end(JSON.stringify({ error: { message: `Unknown provider '${providerId}'` } }));
          return;
        }
        const payload = JSON.stringify({ object: "list", data });
        res.writeHead(200, {
          "content-type": "application/json",
          "content-length": Buffer.byteLength(payload).toString(),
        });
        res.end(payload);
        return;
      }
      if (await oauth.handleHttp(req, res, url, rawBody)) return;

      // 2. Federated MCP endpoint
      if (url.pathname === "/mcp") {
        await mcp.handleHttp(req, res, rawBody, {
          targets: store.allMcpTargets(),
          prefixTools: true,
          failOpen: true,
        });
        return;
      }

      // Backend-only. Never forward the service credential or run a command
      // selected by the device; reviewed adapters supply fixed executables.
      if (cliBridge) {
        const name = req.headers["x-denkzeug-cli-target"];
        const configured = store.allMcpTargets().find((target) => target.name === name);
        const target = configured && cliMcpTarget(configured);
        await cliMcp.handleHttp(req, res, rawBody, {
          targets: target ? [target] : [],
          prefixTools: true,
          failOpen: true,
          allowTool: cliMcpAllowsTool,
        });
        return;
      }

      // 3. LLM endpoints: native pi-messages + OpenAI compatibility
      if (url.pathname === "/v1/messages" && req.method === "POST") {
        await handlePiMessages(store, modelsRegistry, credentialStore, req, res, rawBody, upstreamTelemetry);
        return;
      }
      if (url.pathname === "/v1/chat/completions" && req.method === "POST") {
        await handleChatCompletions(store, modelsRegistry, credentialStore, req, res, rawBody);
        return;
      }
      if (url.pathname === "/v1/responses" && req.method === "POST") {
        await handleResponses(store, modelsRegistry, credentialStore, req, res, rawBody);
        return;
      }
      if (url.pathname === "/v1/models" && req.method === "GET") {
        handleListModels(store, res);
        return;
      }

      // 4. Custom traffic.route resources (discovery proxies & isolated MCP probes)
      if (await handleTrafficRoute(store, mcp, req, res, url, rawBody)) return;

      res.writeHead(404, { "content-type": "application/json" });
      res.end(JSON.stringify({ error: { message: `Not found: ${url.pathname}` } }));
    } catch (error) {
      if (!res.headersSent) {
        res.writeHead(500, { "content-type": "application/json" });
        res.end(JSON.stringify({ error: { message: error instanceof Error ? error.message : "Internal error" } }));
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
    healthServer,
    store,
    mcp,
    port: actualPort,
    close: async () => {
      oauth.close();
      await Promise.all([mcp.closeAll(), cliMcp.closeAll()]);
      await Promise.all([
        new Promise<void>((resolve) => server.close(() => resolve())),
        healthServer ? new Promise<void>((resolve) => healthServer.close(() => resolve())) : Promise.resolve(),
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

function startCliOauthSupervisor(): ChildProcess | null {
  if (!(process.env.CLI_OAUTH_TOKEN ?? "").trim()) return null;
  const script = process.env.CLI_OAUTH_SCRIPT || "/app/cli_oauth.py";
  if (!existsSync(script)) return null;
  const child = spawn("python3", [script], {
    stdio: "inherit",
    detached: true,
  });
  return child;
}

const isMain =
  process.argv[1] !== undefined &&
  (process.argv[1].endsWith("/index.js") || process.argv[1].endsWith("/index.ts"));

if (isMain) {
  const port = Number(process.env.GATEWAY_PORT || "4000");
  const healthPortRaw = process.env.GATEWAY_HEALTH_PORT ?? "15021";
  const healthPort = healthPortRaw === "0" || healthPortRaw === "" ? null : Number(healthPortRaw);
  const dbPath = process.env.GATEWAY_DB_PATH || "/data/gateway.db";
  const legacyDbPath = process.env.GATEWAY_LEGACY_DB_PATH || "/data/agentgateway.db";

  const running = await startGateway({
    port,
    healthPort,
    dbPath,
    legacyDbPath,
    baselineTargets: defaultBaselineTargets(),
  });
  console.error(`[gateway] Denkzeug gateway listening on :${running.port} (db=${dbPath})`);

  let cliOauth = startCliOauthSupervisor();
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
          if (!stopping) cliOauth = startCliOauthSupervisor();
        }, 1000).unref();
      }
    });
  }

  process.on("SIGTERM", () => void stop());
  process.on("SIGINT", () => void stop());
}
