import { spawn, type ChildProcessByStdio } from "node:child_process";
import type { Readable, Writable } from "node:stream";
import { existsSync } from "node:fs";
import type { McpTargetValue } from "./types.js";

const BRAVE_ENTRY = "/opt/brave/node_modules/@brave/brave-search-mcp-server/dist/index.js";
const BRAVE_PACKAGE = "@brave/brave-search-mcp-server";
const BRAVE_PINNED = `${BRAVE_PACKAGE}@2.2.0`;
const DEFAULT_STARTUP_TIMEOUT_MS = Number(process.env.GATEWAY_STDIO_STARTUP_TIMEOUT_MS || "20000");

const SAFE_INHERITED_ENV_KEYS = [
  "PATH",
  "HOME",
  "LANG",
  "LC_ALL",
  "TZ",
  "TMPDIR",
  "SSL_CERT_FILE",
  "NODE_EXTRA_CA_CERTS",
  "HTTP_PROXY",
  "HTTPS_PROXY",
  "NO_PROXY",
  "http_proxy",
  "https_proxy",
  "no_proxy",
] as const;

export function resolveStdioLaunch(cmd: string, args: string[]): { cmd: string; args: string[] } {
  const isNpx = cmd === "npx" || cmd === "/usr/local/bin/npx";
  if (
    isNpx &&
    args.length === 4 &&
    args[0] === "-y" &&
    (args[1] === BRAVE_PINNED || args[1] === BRAVE_PACKAGE) &&
    args[2] === "--transport" &&
    args[3] === "stdio" &&
    existsSync(BRAVE_ENTRY)
  ) {
    return { cmd: process.execPath, args: [BRAVE_ENTRY, "--transport", "stdio"] };
  }
  return { cmd, args };
}

function buildStdioEnv(configured: Record<string, string> | undefined): NodeJS.ProcessEnv {
  const env: NodeJS.ProcessEnv = {};
  for (const key of SAFE_INHERITED_ENV_KEYS) {
    if (process.env[key] !== undefined) {
      env[key] = process.env[key];
    }
  }
  if (configured) {
    for (const [key, value] of Object.entries(configured)) {
      env[key] = value;
    }
  }
  return env;
}

interface PendingRequest {
  resolve: (value: Record<string, unknown>) => void;
  reject: (error: Error) => void;
  timer: NodeJS.Timeout;
}

export class StdioMcpClient {
  private readonly child: ChildProcessByStdio<Writable, Readable, null>;
  private readonly pending = new Map<string | number, PendingRequest>();
  private nextId = 1;
  private buffer = "";
  private closed = false;
  private firstReplyReceived = false;

  constructor(target: McpTargetValue) {
    const stdio = target.stdio;
    if (!stdio?.cmd) {
      throw new Error(`Target '${target.name}' is missing stdio.cmd`);
    }
    const { cmd, args } = resolveStdioLaunch(stdio.cmd, stdio.args ?? []);
    this.child = spawn(cmd, args, {
      stdio: ["pipe", "pipe", "ignore"],
      env: buildStdioEnv(stdio.env),
      detached: true,
    });

    this.child.stdout.setEncoding("utf8");
    this.child.stdout.on("data", (chunk: string) => this.onData(chunk));
    this.child.on("error", (err) => this.failAll(new Error(`stdio process error: ${err.message}`)));
    this.child.on("exit", (code, signal) => {
      this.closed = true;
      this.failAll(new Error(`stdio process exited (code=${code ?? "null"}, signal=${signal ?? "null"})`));
    });
  }

  private onData(chunk: string): void {
    this.buffer += chunk;
    let newlineIndex: number;
    while ((newlineIndex = this.buffer.indexOf("\n")) !== -1) {
      const line = this.buffer.slice(0, newlineIndex).trim();
      this.buffer = this.buffer.slice(newlineIndex + 1);
      if (!line) continue;
      let parsed: Record<string, unknown>;
      try {
        parsed = JSON.parse(line) as Record<string, unknown>;
      } catch {
        continue;
      }
      if (parsed.jsonrpc !== "2.0") continue;
      const id = parsed.id;
      if (typeof id !== "number" && typeof id !== "string") continue;
      const waiter = this.pending.get(id);
      if (!waiter) continue;
      this.pending.delete(id);
      clearTimeout(waiter.timer);
      this.firstReplyReceived = true;
      waiter.resolve(parsed);
    }
  }

  private failAll(error: Error): void {
    for (const [id, waiter] of this.pending.entries()) {
      this.pending.delete(id);
      clearTimeout(waiter.timer);
      waiter.reject(error);
    }
  }

  request(
    method: string,
    params: Record<string, unknown> = {},
    timeoutMs?: number,
  ): Promise<Record<string, unknown>> {
    if (this.closed) {
      return Promise.reject(new Error("stdio MCP process is closed"));
    }
    const id = this.nextId++;
    const effectiveTimeout = timeoutMs ?? (this.firstReplyReceived ? 615_000 : DEFAULT_STARTUP_TIMEOUT_MS);
    return new Promise<Record<string, unknown>>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        if (!this.firstReplyReceived) {
          void this.close();
        }
        reject(new Error(`stdio MCP request '${method}' timed out after ${effectiveTimeout}ms`));
      }, effectiveTimeout);
      timer.unref();
      this.pending.set(id, { resolve, reject, timer });
      const payload = JSON.stringify({ jsonrpc: "2.0", id, method, params }) + "\n";
      this.child.stdin.write(payload, (err) => {
        if (err) {
          this.pending.delete(id);
          clearTimeout(timer);
          reject(err);
        }
      });
    });
  }

  notify(method: string, params: Record<string, unknown> = {}): void {
    if (this.closed) return;
    const payload = JSON.stringify({ jsonrpc: "2.0", method, params }) + "\n";
    this.child.stdin.write(payload, () => {});
  }

  async close(): Promise<void> {
    if (this.closed) return;
    this.closed = true;
    this.failAll(new Error("stdio MCP session closed"));
    try {
      this.child.stdin.end();
    } catch {
      /* ignore */
    }
    const pid = this.child.pid;
    if (!pid) return;
    try {
      process.kill(-pid, "SIGTERM");
    } catch {
      try {
        this.child.kill("SIGTERM");
      } catch {
        /* already exited */
      }
    }
    await new Promise<void>((resolve) => {
      const killTimer = setTimeout(() => {
        try {
          process.kill(-pid, "SIGKILL");
        } catch {
          try {
            this.child.kill("SIGKILL");
          } catch {
            /* already exited */
          }
        }
        resolve();
      }, 1500);
      killTimer.unref();
      this.child.once("exit", () => {
        clearTimeout(killTimer);
        resolve();
      });
    });
  }
}
