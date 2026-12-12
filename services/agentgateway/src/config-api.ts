import type { IncomingMessage, ServerResponse } from "node:http";
import { CLI_BRAVE_TOOLS, cliMcpTarget } from "./cli-mcp.js";
import type { GatewayStore } from "./store.js";
import { EnvVarMissingError, resolveEnvRef, type LlmModelValue, type McpTargetValue, type ResourceKind } from "./types.js";

const VALID_KINDS = new Set<ResourceKind>(["llm.model", "mcp.target", "traffic.route"]);

function writeJson(res: ServerResponse, status: number, body: unknown): void {
  const payload = JSON.stringify(body);
  res.writeHead(status, {
    "content-type": "application/json",
    "content-length": Buffer.byteLength(payload).toString(),
  });
  res.end(payload);
}

/** Validate $ENV_VAR references on write so missing gateway env vars fail fast with a clear 400. */
function validateResourceEnvRefs(kind: ResourceKind, value: Record<string, unknown>): void {
  if (kind === "llm.model") {
    const params = value.params as Record<string, unknown> | undefined;
    if (typeof params?.apiKey === "string" && params.apiKey.startsWith("$")) {
      resolveEnvRef(params.apiKey);
    }
  } else if (kind === "mcp.target") {
    const policies = value.policies as Record<string, unknown> | undefined;
    const auth = policies?.backendAuth as { key?: { value?: string } } | undefined;
    if (typeof auth?.key?.value === "string" && auth.key.value.startsWith("$")) {
      resolveEnvRef(auth.key.value);
    }
  } else if (kind === "traffic.route") {
    const backends = Array.isArray(value.backends) ? value.backends : [];
    for (const backend of backends) {
      const auth = (backend as { policies?: { backendAuth?: { key?: { value?: string } } } })?.policies?.backendAuth;
      if (typeof auth?.key?.value === "string" && auth.key.value.startsWith("$")) {
        resolveEnvRef(auth.key.value);
      }
    }
  }
}

function redactEffectiveLlmModel(model: LlmModelValue): Record<string, unknown> {
  const clone: Record<string, unknown> = { ...model };
  if (clone.params && typeof clone.params === "object") {
    const params = { ...(clone.params as Record<string, unknown>) };
    delete params.apiKey;
    clone.params = params;
  }
  return clone;
}

function redactEffectiveMcpTarget(target: McpTargetValue): Record<string, unknown> {
  const clone: Record<string, unknown> = { name: target.name };
  if (target.mcp) clone.mcp = { host: target.mcp.host };
  if (target.stdio) {
    if (cliMcpTarget(target)) clone.cliStdioTools = [...CLI_BRAVE_TOOLS];
    clone.stdio = {
      cmd: target.stdio.cmd,
      args: target.stdio.args ?? [],
      env: Object.fromEntries(Object.keys(target.stdio.env ?? {}).map((k) => [k, ""])),
    };
  }
  if (target.condition) clone.condition = target.condition;
  return clone;
}

export function handleConfigApi(
  store: GatewayStore,
  req: IncomingMessage,
  res: ServerResponse,
  incomingUrl: URL,
  rawBody: Buffer,
): boolean {
  const path = incomingUrl.pathname;
  const method = req.method ?? "GET";

  if (path === "/api/runtime" && method === "GET") {
    writeJson(res, 200, {
      gateway: "denkzeug-gateway",
      version: "1.0.0",
      ui: {
        gatewayMode: "standalone",
        configStoreMode: "hybrid",
      },
    });
    return true;
  }

  if (path === "/api/config/effective" && method === "GET") {
    writeJson(res, 200, {
      llm: {
        models: store.allLlmModels().map((r) => redactEffectiveLlmModel(r.value)),
      },
      mcp: {
        prefixMode: "always",
        failureMode: "failOpen",
        targets: store.allMcpTargets().map(redactEffectiveMcpTarget),
      },
    });
    return true;
  }

  const resourcePrefix = "/api/config/resources/";
  if (!path.startsWith(resourcePrefix)) return false;

  const rest = path.slice(resourcePrefix.length);
  const slashIndex = rest.indexOf("/");
  const kindRaw = slashIndex === -1 ? rest : rest.slice(0, slashIndex);
  const resourceId = slashIndex === -1 ? "" : decodeURIComponent(rest.slice(slashIndex + 1));

  if (!VALID_KINDS.has(kindRaw as ResourceKind)) {
    writeJson(res, 404, { error: { message: `Unknown resource kind '${kindRaw}'` } });
    return true;
  }
  const kind = kindRaw as ResourceKind;

  if (method === "GET" && !resourceId) {
    writeJson(res, 200, { resources: store.list(kind) });
    return true;
  }

  if (method === "PUT" && !resourceId) {
    let parsed: { resources?: Array<{ value?: Record<string, unknown> }> };
    try {
      parsed = JSON.parse(rawBody.toString("utf8"));
    } catch {
      writeJson(res, 400, { error: { message: "Invalid JSON body" } });
      return true;
    }
    const items = Array.isArray(parsed?.resources) ? parsed.resources : [];
    const values: Record<string, unknown>[] = [];
    try {
      for (const item of items) {
        if (!item?.value || typeof item.value !== "object" || Array.isArray(item.value)) {
          writeJson(res, 400, { error: { message: "Each resource entry requires an object 'value'" } });
          return true;
        }
        validateResourceEnvRefs(kind, item.value);
        values.push(item.value);
      }
      const saved = store.put(kind, values);
      writeJson(res, 200, { resources: saved });
    } catch (error) {
      if (error instanceof EnvVarMissingError) {
        writeJson(res, 400, { error: { message: error.message } });
        return true;
      }
      writeJson(res, 400, { error: { message: error instanceof Error ? error.message : String(error) } });
    }
    return true;
  }

  if (method === "DELETE" && resourceId) {
    store.delete(kind, resourceId);
    writeJson(res, 200, { deleted: resourceId });
    return true;
  }

  writeJson(res, 405, { error: { message: "Method not allowed" } });
  return true;
}
