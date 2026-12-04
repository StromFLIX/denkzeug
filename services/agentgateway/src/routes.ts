import type { IncomingMessage, ServerResponse } from "node:http";
import type { McpFederation } from "./mcp.js";
import type { GatewayStore } from "./store.js";
import { EnvVarMissingError, resolveEnvRef, type TrafficRouteValue } from "./types.js";

function matchRoute(
  routes: TrafficRouteValue[],
  pathname: string,
  method: string,
): TrafficRouteValue | undefined {
  for (const route of routes) {
    const matches = route.matches ?? [];
    for (const m of matches) {
      if (m.method && m.method.toUpperCase() !== method.toUpperCase()) continue;
      if (m.path?.exact !== undefined && m.path.exact === pathname) return route;
      if (m.path?.prefix !== undefined && pathname.startsWith(m.path.prefix)) return route;
    }
  }
  return undefined;
}

function buildBackendTargetUrl(route: TrafficRouteValue, host: string, incomingUrl: URL): string {
  const useTls = Boolean(route.policies?.backendTLS) || host.endsWith(":443");
  const scheme = host.includes("://") ? "" : useTls ? "https://" : "http://";
  const base = new URL(`${scheme}${host}`);
  const rewrite = route.policies?.urlRewrite?.path;
  if (rewrite?.full) {
    base.pathname = rewrite.full;
  } else if (rewrite?.prefix) {
    base.pathname = rewrite.prefix;
  } else {
    base.pathname = incomingUrl.pathname;
  }
  base.search = incomingUrl.search;
  return base.toString();
}

export async function handleTrafficRoute(
  store: GatewayStore,
  mcp: McpFederation,
  req: IncomingMessage,
  res: ServerResponse,
  incomingUrl: URL,
  rawBody: Buffer,
): Promise<boolean> {
  const routes = store.allTrafficRoutes().map((r) => r.value);
  const route = matchRoute(routes, incomingUrl.pathname, req.method ?? "GET");
  if (!route) return false;

  const backend = route.backends?.[0];
  if (!backend) {
    res.writeHead(502, { "content-type": "application/json" });
    res.end(JSON.stringify({ error: { message: "Traffic route has no backend" } }));
    return true;
  }

  // Isolated MCP probe route (failOpen=false, unprefixed tools).
  if (backend.mcp?.targets) {
    await mcp.handleHttp(req, res, rawBody, {
      targets: backend.mcp.targets,
      prefixTools: false,
      failOpen: false,
    });
    return true;
  }

  // Authenticated HTTP proxy route (e.g. /_nautionette/integrations/<instance>/models).
  if (!backend.host) {
    res.writeHead(502, { "content-type": "application/json" });
    res.end(JSON.stringify({ error: { message: "Traffic route backend has no host" } }));
    return true;
  }

  let targetUrl: string;
  const headers: Record<string, string> = { accept: "application/json" };
  try {
    targetUrl = buildBackendTargetUrl(route, backend.host, incomingUrl);
    const headerMods = route.policies?.requestHeaderModifier?.set;
    if (headerMods) {
      for (const [k, v] of Object.entries(headerMods)) {
        headers[k.toLowerCase()] = v;
      }
    }
    const auth = backend.policies?.backendAuth;
    if (auth?.key?.value) {
      const resolved = resolveEnvRef(auth.key.value);
      const headerName = auth.key.location?.header?.name?.toLowerCase();
      if (headerName) {
        headers[headerName] = resolved;
      } else {
        headers["authorization"] = /^bearer\s+/iu.test(resolved) ? resolved : `Bearer ${resolved}`;
      }
    } else if (auth && "copilot" in auth) {
      const token = process.env.GH_COPILOT_TOKEN ?? "";
      if (token) headers["authorization"] = `Bearer ${token}`;
    }
  } catch (error) {
    const status = error instanceof EnvVarMissingError ? 400 : 502;
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify({ error: { message: error instanceof Error ? error.message : String(error) } }));
    return true;
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 30_000);
  timer.unref();
  try {
    const upstream = await fetch(targetUrl, {
      method: req.method ?? "GET",
      headers,
      body: rawBody.length > 0 && req.method !== "GET" && req.method !== "HEAD" ? new Uint8Array(rawBody) : undefined,
      signal: controller.signal,
    });
    const bodyBuf = Buffer.from(await upstream.arrayBuffer());
    const contentType = upstream.headers.get("content-type") ?? "application/json";
    res.writeHead(upstream.status, {
      "content-type": contentType,
      "content-length": bodyBuf.length.toString(),
    });
    res.end(bodyBuf);
  } catch (error) {
    res.writeHead(502, { "content-type": "application/json" });
    res.end(
      JSON.stringify({
        error: { message: error instanceof Error ? error.message : "Upstream route request failed" },
      }),
    );
  } finally {
    clearTimeout(timer);
  }
  return true;
}
