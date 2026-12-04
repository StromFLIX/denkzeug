export type ResourceKind = "llm.model" | "mcp.target" | "traffic.route";

export interface StoredResource<T = Record<string, unknown>> {
  id: string;
  kind: ResourceKind;
  value: T;
  source?: "db" | "file";
}

export interface LlmModelValue {
  id?: string;
  name: string;
  provider: string | Record<string, unknown>;
  params?: {
    apiKey?: string;
    host?: string;
    env?: Record<string, string>;
    [key: string]: unknown;
  };
  transformation?: {
    model?: string;
  };
  requestHeaders?: {
    set?: Record<string, string>;
  };
}

export interface BackendAuthPolicy {
  key?: {
    value: string;
    location?: {
      header?: { name: string };
      query?: { name: string };
    };
  };
  passthrough?: Record<string, unknown>;
  copilot?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface McpTargetPolicies {
  backendAuth?: BackendAuthPolicy;
  backendTLS?: Record<string, unknown>;
  http?: {
    requestTimeout?: string | number;
  };
  requestHeaderModifier?: {
    set?: Record<string, string>;
  };
}

export interface McpTargetValue {
  name: string;
  mcp?: {
    host: string;
  };
  stdio?: {
    cmd: string;
    args?: string[];
    env?: Record<string, string>;
  };
  condition?: string;
  policies?: McpTargetPolicies;
}

export interface TrafficRouteMatch {
  path?: {
    exact?: string;
    prefix?: string;
  };
  method?: string;
}

export interface TrafficRouteBackend {
  host?: string;
  mcp?: {
    targets: McpTargetValue[];
  };
  policies?: {
    backendAuth?: BackendAuthPolicy;
    backendTLS?: Record<string, unknown>;
  };
}

export interface TrafficRouteValue {
  name: string;
  gateways?: string[];
  matches?: TrafficRouteMatch[];
  policies?: {
    urlRewrite?: {
      path?: {
        full?: string;
        prefix?: string;
      };
    };
    backendTLS?: Record<string, unknown>;
    requestHeaderModifier?: {
      set?: Record<string, string>;
    };
  };
  backends?: TrafficRouteBackend[];
}

export function resolveEnvRef(value: string | undefined, env: NodeJS.ProcessEnv = process.env): string {
  if (!value) return "";
  if (value.startsWith("$") && /^[A-Z0-9_]+$/u.test(value.slice(1))) {
    const varName = value.slice(1);
    const resolved = env[varName];
    if (!resolved) {
      throw new EnvVarMissingError(varName);
    }
    return resolved;
  }
  return value;
}

export class EnvVarMissingError extends Error {
  readonly variable: string;
  constructor(variable: string) {
    super(`key '${variable}' up: environment variable not found`);
    this.name = "EnvVarMissingError";
    this.variable = variable;
  }
}

export function parseDurationMs(value: string | number | undefined, fallbackMs: number): number {
  if (typeof value === "number" && Number.isFinite(value) && value > 0) {
    return value * 1000;
  }
  if (typeof value !== "string" || !value.trim()) return fallbackMs;
  const trimmed = value.trim();
  const match = /^(\d+(?:\.\d+)?)(ms|s|m|h)$/iu.exec(trimmed);
  if (!match) return fallbackMs;
  const amount = Number(match[1]);
  const unit = match[2].toLowerCase();
  if (unit === "ms") return Math.max(1, Math.round(amount));
  if (unit === "s") return Math.max(1, Math.round(amount * 1000));
  if (unit === "m") return Math.max(1, Math.round(amount * 60_000));
  if (unit === "h") return Math.max(1, Math.round(amount * 3_600_000));
  return fallbackMs;
}
