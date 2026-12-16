import { createHmac, timingSafeEqual } from "node:crypto";
import type { IncomingMessage } from "node:http";
import type { McpTargetValue } from "./types.js";

/**
 * First-party backend control tools that the Pi extension calls behind the scenes
 * (outputs, subagent wrappers, and demand-driven MCP OAuth gates) even when an
 * agent's selectable tool list is restricted or empty.
 */
export const FIRST_PARTY_CONTROL_TOOLS = new Set<string>([
  "backend_prepare_chat_output",
  "backend_publish_chat_output",
  "backend_read_chat_output",
  "backend_mcp_oauth_gate",
  "backend_mcp_oauth_tools",
]);

export const SUBAGENT_TRANSPORT_BY_LOCAL: Readonly<Record<string, string>> = {
  list_subagents: "backend_list_callable_agents",
  call_subagent: "backend_call_subagent",
  wait_for_subagent: "backend_wait_for_subagent",
};

export interface GatewayAuthConfig {
  /** Bearer secret protecting the admin/control plane listener. */
  adminToken?: string;
  /** Bearer secret protecting worker data-plane MCP/LLM calls (optional; adminToken also works). */
  workerToken?: string;
  /** HMAC-SHA256 signing key for per-turn agent tokens (defaults to derived from adminToken). */
  signingKey?: string;
}

export interface AgentTokenClaims {
  /** Token version; must be 1. */
  v: 1;
  /** Unique token ID for explicit revocation on turn cancellation. */
  jti: string;
  /** Subject label (e.g. turn:<id> or run:<id>). */
  sub: string;
  /** Expiration Unix timestamp in seconds. */
  exp: number;
  /**
   * Allowed federated MCP tool names (e.g. ["github_list_issues", "backend_system_status"]).
   * `null` means all federated MCP tools are allowed.
   * An array (including `[]`) is an exact allowlist.
   */
  mcp_tools: string[] | null;
  /**
   * Allowed MCP target names (optional upper bound on discovery/startup).
   * `null` means all targets needed by `mcp_tools` (or all targets when `mcp_tools === null`).
   */
  mcp_targets: string[] | null;
  /**
   * Whether the Pi extension's narrow first-party control tools (outputs + OAuth gate)
   * are permitted on target `backend` even when not listed in `mcp_tools`.
   */
  first_party_control?: boolean;
  /**
   * Allowed model IDs (e.g. ["openrouter/anthropic/claude-3.5-sonnet"]).
   * `null` means any configured model is allowed.
   */
  models: string[] | null;
}

export type ResolvedCaller =
  | { kind: "admin" }
  | { kind: "worker" }
  | { kind: "agent"; claims: AgentTokenClaims }
  | { kind: "open" };

const AGENT_TOKEN_PREFIX = "dzgw1.";

export function deriveSubkey(secret: string, purpose: string): Buffer {
  return createHmac("sha256", secret).update(`denkzeug-gateway:${purpose}`).digest();
}

export function extractBearer(header: string | string[] | undefined): string | null {
  if (typeof header !== "string") return null;
  const match = /^Bearer\s+(\S+)$/iu.exec(header.trim());
  return match ? match[1] : null;
}

export function constantTimeEquals(actual: string, expected: string): boolean {
  const a = Buffer.from(actual, "utf8");
  const b = Buffer.from(expected, "utf8");
  return a.length === b.length && timingSafeEqual(a, b);
}

export function authenticateAdminToken(
  req: IncomingMessage,
  adminToken: string | undefined,
): boolean {
  const expected = (adminToken ?? "").trim();
  if (!expected) return false;
  const bearer = extractBearer(req.headers.authorization);
  return bearer !== null && constantTimeEquals(bearer, expected);
}

export function resolveSigningKey(config: GatewayAuthConfig): Buffer | null {
  const explicit = (config.signingKey ?? "").trim();
  if (explicit) return Buffer.from(explicit, "utf8");
  const admin = (config.adminToken ?? "").trim();
  if (admin) return deriveSubkey(admin, "agent-token-v1");
  return null;
}

export function signAgentToken(claims: AgentTokenClaims, key: Buffer | string): string {
  const keyBuf = typeof key === "string" ? Buffer.from(key, "utf8") : key;
  const payload = Buffer.from(JSON.stringify(claims), "utf8").toString("base64url");
  const sig = createHmac("sha256", keyBuf).update(`${AGENT_TOKEN_PREFIX}${payload}`).digest("base64url");
  return `${AGENT_TOKEN_PREFIX}${payload}.${sig}`;
}

export function verifyAgentToken(
  token: string,
  key: Buffer | string,
  nowSeconds: number = Math.floor(Date.now() / 1000),
): AgentTokenClaims | null {
  if (!token.startsWith(AGENT_TOKEN_PREFIX)) return null;
  const rest = token.slice(AGENT_TOKEN_PREFIX.length);
  const dot = rest.indexOf(".");
  if (dot <= 0 || dot === rest.length - 1 || rest.indexOf(".", dot + 1) !== -1) return null;
  const payloadB64 = rest.slice(0, dot);
  const sigB64 = rest.slice(dot + 1);

  const keyBuf = typeof key === "string" ? Buffer.from(key, "utf8") : key;
  const expectedSig = createHmac("sha256", keyBuf)
    .update(`${AGENT_TOKEN_PREFIX}${payloadB64}`)
    .digest("base64url");
  if (!constantTimeEquals(sigB64, expectedSig)) return null;

  let parsed: unknown;
  try {
    parsed = JSON.parse(Buffer.from(payloadB64, "base64url").toString("utf8"));
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
  const obj = parsed as Record<string, unknown>;
  if (obj.v !== 1) return null;
  if (typeof obj.jti !== "string" || !obj.jti || obj.jti.length > 128) return null;
  if (typeof obj.sub !== "string" || !obj.sub || obj.sub.length > 256) return null;
  if (typeof obj.exp !== "number" || !Number.isFinite(obj.exp) || obj.exp <= nowSeconds) return null;

  const validStringListOrNull = (val: unknown): val is string[] | null =>
    val === null || (Array.isArray(val) && val.every((item) => typeof item === "string" && item.length > 0));

  if (!validStringListOrNull(obj.mcp_tools)) return null;
  if (!validStringListOrNull(obj.mcp_targets)) return null;
  if (!validStringListOrNull(obj.models)) return null;
  if (obj.first_party_control !== undefined && typeof obj.first_party_control !== "boolean") return null;

  return {
    v: 1,
    jti: obj.jti,
    sub: obj.sub,
    exp: obj.exp,
    mcp_tools: obj.mcp_tools,
    mcp_targets: obj.mcp_targets,
    first_party_control: obj.first_party_control,
    models: obj.models,
  };
}

export class TokenRevocationList {
  private readonly revoked = new Map<string, number>();

  revoke(jti: string, expiresAtSeconds: number): void {
    this.prune();
    this.revoked.set(jti, expiresAtSeconds);
  }

  isRevoked(jti: string, nowSeconds: number = Math.floor(Date.now() / 1000)): boolean {
    const exp = this.revoked.get(jti);
    if (exp === undefined) return false;
    if (exp <= nowSeconds) {
      this.revoked.delete(jti);
      return false;
    }
    return true;
  }

  prune(nowSeconds: number = Math.floor(Date.now() / 1000)): void {
    for (const [jti, exp] of this.revoked.entries()) {
      if (exp <= nowSeconds) this.revoked.delete(jti);
    }
  }
}

export function authenticateDataPlane(
  req: IncomingMessage,
  config: GatewayAuthConfig,
  revocations: TokenRevocationList,
): ResolvedCaller | null {
  const adminToken = (config.adminToken ?? "").trim();
  const workerToken = (config.workerToken ?? "").trim();
  const signingKey = resolveSigningKey(config);

  // If no auth is configured (in-process unit tests that opt out), allow open access.
  if (!adminToken && !workerToken && !signingKey) {
    return { kind: "open" };
  }

  const bearer = extractBearer(req.headers.authorization);
  if (!bearer) return null;

  if (adminToken && constantTimeEquals(bearer, adminToken)) {
    return { kind: "admin" };
  }
  if (workerToken && constantTimeEquals(bearer, workerToken)) {
    return { kind: "worker" };
  }
  if (signingKey) {
    const claims = verifyAgentToken(bearer, signingKey);
    if (claims && !revocations.isRevoked(claims.jti)) {
      return { kind: "agent", claims };
    }
  }
  return null;
}

/**
 * Build the server-side MCP tool policy for an authenticated agent token.
 * Enforces both `mcp_tools` and `mcp_targets` on `tools/list` and `tools/call`,
 * preventing an agent from escaping its grant by omitting or spoofing headers.
 */
export function buildAgentMcpPolicy(claims: AgentTokenClaims): {
  allowedTargets: Set<string> | null;
  allowTool: (target: McpTargetValue, remoteName: string) => boolean;
} {
  const controlAllowed = claims.first_party_control !== false;
  if (claims.mcp_tools === null) {
    // Unrestricted tool list (still respects explicit mcp_targets upper bound if set).
    const allowedTargets = claims.mcp_targets === null ? null : new Set(claims.mcp_targets);
    if (allowedTargets && controlAllowed) {
      allowedTargets.add("backend");
    }
    return {
      allowedTargets,
      allowTool: (target) => {
        if (allowedTargets && !allowedTargets.has(target.name)) return false;
        return true;
      },
    };
  }

  const allowedFederated = new Set<string>(claims.mcp_tools);
  // Map local wrapper names (list_subagents, etc.) to their underlying backend transport tools.
  for (const [localName, transportName] of Object.entries(SUBAGENT_TRANSPORT_BY_LOCAL)) {
    if (allowedFederated.has(localName)) {
      allowedFederated.add(transportName);
    }
  }
  if (controlAllowed) {
    for (const tool of FIRST_PARTY_CONTROL_TOOLS) {
      allowedFederated.add(tool);
    }
  }

  const allowedTargets = claims.mcp_targets === null ? null : new Set<string>(claims.mcp_targets);
  if (allowedTargets) {
    // Ensure backend is reachable if any backend_* tool or control tool is allowed.
    if (controlAllowed || [...allowedFederated].some((name) => name.startsWith("backend_"))) {
      allowedTargets.add("backend");
    }
    if ([...allowedFederated].some((name) => name.startsWith("workflows_"))) {
      allowedTargets.add("workflows");
    }
  }

  return {
    allowedTargets,
    allowTool: (target, remoteName) => {
      if (allowedTargets && !allowedTargets.has(target.name)) return false;
      const federatedName = `${target.name}_${remoteName}`;
      return allowedFederated.has(federatedName);
    },
  };
}

export function isModelAllowed(claims: AgentTokenClaims, modelId: string): boolean {
  if (claims.models === null) return true;
  return claims.models.includes(modelId);
}
