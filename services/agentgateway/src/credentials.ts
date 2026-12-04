import type { DatabaseSync } from "node:sqlite";
import type {
  AuthOperationOptions,
  Credential,
  CredentialInfo,
  CredentialStore,
} from "@earendil-works/pi-ai";

/**
 * Persistent SQLite-backed CredentialStore for @earendil-works/pi-ai.
 * Writes are serialized per providerId via a promise chain so concurrent
 * token refreshes cannot double-refresh rotated OAuth tokens.
 */
export class SqliteCredentialStore implements CredentialStore {
  private readonly db: DatabaseSync;
  private readonly chains = new Map<string, Promise<unknown>>();

  constructor(db: DatabaseSync) {
    this.db = db;
    this.db.exec(`
      CREATE TABLE IF NOT EXISTS credentials (
        provider_id TEXT PRIMARY KEY,
        credential_json TEXT NOT NULL,
        updated_at INTEGER NOT NULL
      );
    `);
  }

  private enqueue<T>(providerId: string, fn: () => Promise<T>): Promise<T> {
    const prev = this.chains.get(providerId) ?? Promise.resolve();
    const next = prev.catch(() => undefined).then(fn);
    const tracked = next.finally(() => {
      if (this.chains.get(providerId) === tracked) {
        this.chains.delete(providerId);
      }
    });
    this.chains.set(providerId, tracked);
    return next;
  }

  async read(providerId: string, _options?: AuthOperationOptions): Promise<Credential | undefined> {
    const row = this.db
      .prepare("SELECT credential_json FROM credentials WHERE provider_id = ?")
      .get(providerId) as { credential_json: string } | undefined;
    if (!row) return undefined;
    try {
      return JSON.parse(row.credential_json) as Credential;
    } catch {
      return undefined;
    }
  }

  async list(_options?: AuthOperationOptions): Promise<readonly CredentialInfo[]> {
    const rows = this.db
      .prepare("SELECT provider_id, credential_json FROM credentials ORDER BY provider_id ASC")
      .all() as Array<{ provider_id: string; credential_json: string }>;
    const out: CredentialInfo[] = [];
    for (const row of rows) {
      try {
        const parsed = JSON.parse(row.credential_json) as Credential;
        if (parsed && (parsed.type === "api_key" || parsed.type === "oauth")) {
          out.push({ providerId: row.provider_id, type: parsed.type });
        }
      } catch {
        /* ignore malformed entry */
      }
    }
    return out;
  }

  modify(
    providerId: string,
    fn: (current: Credential | undefined) => Promise<Credential | undefined>,
    options?: AuthOperationOptions,
  ): Promise<Credential | undefined> {
    return this.enqueue(providerId, async () => {
      options?.signal?.throwIfAborted();
      const current = await this.read(providerId, options);
      const next = await fn(current);
      if (next === undefined) {
        return current;
      }
      this.db
        .prepare("INSERT OR REPLACE INTO credentials (provider_id, credential_json, updated_at) VALUES (?, ?, ?)")
        .run(providerId, JSON.stringify(next), Date.now());
      return next;
    });
  }

  async delete(providerId: string, options?: AuthOperationOptions): Promise<void> {
    await this.enqueue(providerId, async () => {
      options?.signal?.throwIfAborted();
      this.db.prepare("DELETE FROM credentials WHERE provider_id = ?").run(providerId);
    });
  }
}
