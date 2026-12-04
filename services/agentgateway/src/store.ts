import { existsSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import type {
  LlmModelValue,
  McpTargetValue,
  ResourceKind,
  StoredResource,
  TrafficRouteValue,
} from "./types.js";

const LEGACY_STDIO_SUPERVISOR = "/app/stdio_supervisor.py";
const LEGACY_SCOPE_HEADER = "x-nautionette-mcp-targets";
const LEGACY_SCOPE_CONDITION =
  `mcp.target.name == "backend" || !("${LEGACY_SCOPE_HEADER}" in request.headers) || ` +
  `mcp.target.name in request.headers["${LEGACY_SCOPE_HEADER}"].split(",")`;
const LEGACY_SCOPE_SUFFIX = `) && (${LEGACY_SCOPE_CONDITION})`;

function resourceIdOf(kind: ResourceKind, value: Record<string, unknown>): string {
  if (kind === "llm.model") {
    if (typeof value.id === "string" && value.id.trim()) return value.id.trim();
    if (typeof value.name === "string" && value.name.trim()) return value.name.trim();
  }
  if (typeof value.name === "string" && value.name.trim()) return value.name.trim();
  if (typeof value.id === "string" && value.id.trim()) return value.id.trim();
  throw new Error(`Resource of kind '${kind}' requires a non-empty 'name' or 'id'`);
}

/** Clean up legacy agentgateway workarounds when migrating or reading records. */
export function normalizeMcpTarget(raw: McpTargetValue): McpTargetValue {
  const target: McpTargetValue = structuredClone(raw);
  if (target.stdio?.cmd === LEGACY_STDIO_SUPERVISOR) {
    const args = target.stdio.args ?? [];
    if (args.length >= 3 && args[0] === target.name && args[1] === "--") {
      target.stdio.cmd = args[2];
      target.stdio.args = args.slice(3);
    }
  }
  if (target.condition === LEGACY_SCOPE_CONDITION) {
    delete target.condition;
  } else if (
    typeof target.condition === "string" &&
    target.condition.startsWith("(") &&
    target.condition.endsWith(LEGACY_SCOPE_SUFFIX)
  ) {
    target.condition = target.condition.slice(1, -LEGACY_SCOPE_SUFFIX.length);
  }
  return target;
}

export interface GatewayStoreOptions {
  dbPath: string;
  legacyDbPath?: string;
  baselineTargets?: McpTargetValue[];
}

export class GatewayStore {
  private readonly db: DatabaseSync;
  readonly baselineTargets: McpTargetValue[];

  constructor(options: GatewayStoreOptions) {
    const dir = dirname(options.dbPath);
    if (dir && dir !== "." && !existsSync(dir)) {
      mkdirSync(dir, { recursive: true, mode: 0o700 });
    }
    this.db = new DatabaseSync(options.dbPath);
    this.db.exec("PRAGMA journal_mode = WAL;");
    this.db.exec("PRAGMA busy_timeout = 5000;");
    this.db.exec(`
      CREATE TABLE IF NOT EXISTS resources (
        kind TEXT NOT NULL,
        id TEXT NOT NULL,
        value_json TEXT NOT NULL,
        updated_at INTEGER NOT NULL,
        PRIMARY KEY (kind, id)
      );
      CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
      );
    `);
    this.baselineTargets = (options.baselineTargets ?? []).map(normalizeMcpTarget);
    const legacyPath = options.legacyDbPath ?? join(dir, "agentgateway.db");
    this.migrateLegacyIfNeeded(legacyPath);
  }

  private migrateLegacyIfNeeded(legacyDbPath: string): void {
    const done = this.db.prepare("SELECT value FROM meta WHERE key = 'legacy_migrated'").get();
    if (done) return;
    if (!legacyDbPath || !existsSync(legacyDbPath)) return;

    let legacy: DatabaseSync | undefined;
    try {
      legacy = new DatabaseSync(legacyDbPath, { readOnly: true });
      const table = legacy
        .prepare("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'agw_config_resources'")
        .get();
      if (!table) return;

      const columns = (legacy.prepare("PRAGMA table_info(agw_config_resources)").all() as Array<{ name: string }>).map(
        (c) => c.name,
      );
      const kindCol = columns.find((c) => ["kind", "resource_kind", "type"].includes(c));
      const idCol = columns.find((c) => ["id", "resource_id", "name"].includes(c));
      const valCol = columns.find((c) => ["value", "value_json", "data", "payload", "config"].includes(c));
      if (!kindCol || !valCol) return;

      const selectCols = idCol ? `${kindCol} AS kind, ${idCol} AS id, ${valCol} AS raw_value` : `${kindCol} AS kind, ${valCol} AS raw_value`;
      const rows = legacy.prepare(`SELECT ${selectCols} FROM agw_config_resources`).all() as Array<{
        kind: string;
        id?: string;
        raw_value: string;
      }>;

      let migrated = 0;
      const now = Date.now();
      const upsert = this.db.prepare(
        "INSERT OR IGNORE INTO resources (kind, id, value_json, updated_at) VALUES (?, ?, ?, ?)",
      );
      for (const row of rows) {
        if (row.kind !== "llm.model" && row.kind !== "mcp.target" && row.kind !== "traffic.route") {
          continue;
        }
        let parsed: Record<string, unknown>;
        try {
          parsed = JSON.parse(row.raw_value);
        } catch {
          continue;
        }
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) continue;
        const value = row.kind === "mcp.target" ? normalizeMcpTarget(parsed as unknown as McpTargetValue) : parsed;
        const id = row.id?.trim() || resourceIdOf(row.kind, value as Record<string, unknown>);
        upsert.run(row.kind, id, JSON.stringify(value), now);
        migrated++;
      }
      this.db.prepare("INSERT OR REPLACE INTO meta (key, value) VALUES ('legacy_migrated', ?)").run(
        JSON.stringify({ migrated, at: now }),
      );
      if (migrated > 0) {
        console.error(`[gateway] migrated ${migrated} resource(s) from legacy agentgateway.db`);
      }
    } catch (error) {
      console.error("[gateway] legacy agentgateway.db migration skipped:", error instanceof Error ? error.message : String(error));
    } finally {
      legacy?.close();
    }
  }

  list<T = Record<string, unknown>>(kind: ResourceKind): StoredResource<T>[] {
    const rows = this.db
      .prepare("SELECT id, value_json FROM resources WHERE kind = ? ORDER BY id ASC")
      .all(kind) as Array<{ id: string; value_json: string }>;
    return rows.map((row) => ({
      id: row.id,
      kind,
      value: JSON.parse(row.value_json) as T,
      source: "db",
    }));
  }

  get<T = Record<string, unknown>>(kind: ResourceKind, id: string): StoredResource<T> | undefined {
    const row = this.db
      .prepare("SELECT id, value_json FROM resources WHERE kind = ? AND id = ?")
      .get(kind, id) as { id: string; value_json: string } | undefined;
    if (!row) return undefined;
    return {
      id: row.id,
      kind,
      value: JSON.parse(row.value_json) as T,
      source: "db",
    };
  }

  put<T extends Record<string, unknown>>(kind: ResourceKind, values: T[]): StoredResource<T>[] {
    const now = Date.now();
    const stmt = this.db.prepare(
      "INSERT OR REPLACE INTO resources (kind, id, value_json, updated_at) VALUES (?, ?, ?, ?)",
    );
    const saved: StoredResource<T>[] = [];
    this.db.exec("BEGIN");
    try {
      for (const raw of values) {
        const value = (kind === "mcp.target" ? normalizeMcpTarget(raw as unknown as McpTargetValue) : raw) as T;
        const id = resourceIdOf(kind, value);
        stmt.run(kind, id, JSON.stringify(value), now);
        saved.push({ id, kind, value, source: "db" });
      }
      this.db.exec("COMMIT");
    } catch (error) {
      this.db.exec("ROLLBACK");
      throw error;
    }
    return saved;
  }

  delete(kind: ResourceKind, id: string): boolean {
    const result = this.db.prepare("DELETE FROM resources WHERE kind = ? AND id = ?").run(kind, id);
    return Number(result.changes) > 0;
  }

  allMcpTargets(): McpTargetValue[] {
    const byName = new Map<string, McpTargetValue>();
    for (const target of this.baselineTargets) {
      byName.set(target.name, target);
    }
    for (const item of this.list<McpTargetValue>("mcp.target")) {
      byName.set(item.value.name, item.value);
    }
    return [...byName.values()];
  }

  allLlmModels(): StoredResource<LlmModelValue>[] {
    return this.list<LlmModelValue>("llm.model");
  }

  allTrafficRoutes(): StoredResource<TrafficRouteValue>[] {
    return this.list<TrafficRouteValue>("traffic.route");
  }

  getDatabase(): DatabaseSync {
    return this.db;
  }

  close(): void {
    this.db.close();
  }
}
