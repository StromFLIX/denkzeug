import { randomUUID } from "node:crypto";
import type { IncomingMessage, ServerResponse } from "node:http";
import type { AuthEvent, AuthPrompt, CredentialStore, MutableModels } from "@earendil-works/pi-ai";
import type { GatewayStore } from "./store.js";

const SESSION_TTL_MS = 15 * 60_000;

interface PendingPrompt {
  id: string;
  type: AuthPrompt["type"];
  message: string;
  placeholder?: string;
  options?: readonly { id: string; label: string; description?: string }[];
  resolve: (value: string) => void;
  reject: (error: Error) => void;
}

interface OAuthSession {
  id: string;
  providerId: string;
  status: "pending" | "prompt" | "complete" | "failed";
  controller: AbortController;
  createdAt: number;
  device?: {
    user_code: string;
    verification_uri: string;
    interval?: number;
    expires_in?: number;
  };
  auth?: {
    url: string;
    instructions?: string;
  };
  progress: string;
  info: string[];
  prompt: PendingPrompt | null;
  error?: string;
}

function writeJson(res: ServerResponse, status: number, body: unknown): void {
  const payload = JSON.stringify(body);
  res.writeHead(status, {
    "content-type": "application/json",
    "content-length": Buffer.byteLength(payload).toString(),
  });
  res.end(payload);
}

function publicSessionState(session: OAuthSession): Record<string, unknown> {
  return {
    id: session.id,
    provider: session.providerId,
    status: session.status,
    ...(session.device ? { device: session.device } : {}),
    ...(session.auth ? { auth: session.auth } : {}),
    ...(session.progress ? { progress: session.progress } : {}),
    ...(session.info.length > 0 ? { info: session.info } : {}),
    ...(session.prompt
      ? {
          prompt: {
            id: session.prompt.id,
            type: session.prompt.type,
            message: session.prompt.message,
            ...(session.prompt.placeholder ? { placeholder: session.prompt.placeholder } : {}),
            ...(session.prompt.options ? { options: session.prompt.options } : {}),
          },
        }
      : {}),
    ...(session.error ? { error: session.error } : {}),
  };
}

export class GatewayOAuthManager {
  private readonly sessions = new Map<string, OAuthSession>();
  private readonly models: MutableModels;
  private readonly credentialStore: CredentialStore;
  private readonly store: GatewayStore;
  private readonly reaper: NodeJS.Timeout;

  constructor(models: MutableModels, credentialStore: CredentialStore, store: GatewayStore) {
    this.models = models;
    this.credentialStore = credentialStore;
    this.store = store;
    this.reaper = setInterval(() => {
      const cutoff = Date.now() - SESSION_TTL_MS;
      for (const [id, session] of this.sessions.entries()) {
        if (session.createdAt < cutoff) {
          session.controller.abort(new Error("OAuth login expired"));
          this.sessions.delete(id);
        }
      }
    }, 60_000);
    this.reaper.unref();
  }

  close(): void {
    clearInterval(this.reaper);
    for (const session of this.sessions.values()) {
      session.controller.abort(new Error("Gateway shutting down"));
    }
    this.sessions.clear();
  }

  private resolvePiProviderId(rawId: string): string {
    if (rawId === "copilot") return "github-copilot";
    if (rawId === "openAI") return "openai";
    return rawId;
  }

  async handleHttp(
    req: IncomingMessage,
    res: ServerResponse,
    incomingUrl: URL,
    rawBody: Buffer,
  ): Promise<boolean> {
    const path = incomingUrl.pathname;
    const method = req.method ?? "GET";

    // Match:
    //   POST   /api/providers/:provider/oauth/start
    //   GET    /api/providers/:provider/oauth/login/:id
    //   POST   /api/providers/:provider/oauth/login/:id/input
    //   DELETE /api/providers/:provider/oauth/login/:id
    const startMatch = /^\/api\/providers\/([^/]+)\/oauth\/start$/u.exec(path);
    if (startMatch && method === "POST") {
      const providerParam = decodeURIComponent(startMatch[1]);
      const piProviderId = this.resolvePiProviderId(providerParam);
      const provider = this.models.getProvider(piProviderId);
      if (!provider || !provider.auth?.oauth) {
        writeJson(res, 404, { error: { message: `Provider '${providerParam}' does not support OAuth login` } });
        return true;
      }

      let body: { prefer_device_code?: boolean; instance?: string; prefix?: string } = {};
      if (rawBody.length > 0) {
        try {
          body = JSON.parse(rawBody.toString("utf8"));
        } catch {
          writeJson(res, 400, { error: { message: "Invalid JSON body" } });
          return true;
        }
      }
      const preferDeviceCode = body.prefer_device_code !== false;
      const instanceName = (body.instance || providerParam).trim();
      const prefix = (body.prefix ?? (providerParam === "openrouter" ? "" : instanceName)).trim();

      const controller = new AbortController();
      const session: OAuthSession = {
        id: randomUUID(),
        providerId: piProviderId,
        status: "pending",
        controller,
        createdAt: Date.now(),
        progress: "",
        info: [],
        prompt: null,
      };
      this.sessions.set(session.id, session);

      // Wait briefly for the first UI-visible event (device_code, auth_url, prompt, or terminal error)
      // so the start response immediately carries the code/URL to the frontend.
      let notifyFirstEvent: (() => void) | null = null;
      const firstEvent = new Promise<void>((resolve) => {
        notifyFirstEvent = resolve;
        const timer = setTimeout(resolve, 4000);
        timer.unref();
      });
      const signalReady = () => {
        notifyFirstEvent?.();
        notifyFirstEvent = null;
      };

      const interaction = {
        signal: controller.signal,
        notify: (event: AuthEvent) => {
          if (event.type === "device_code") {
            session.device = {
              user_code: event.userCode,
              verification_uri: event.verificationUri,
              ...(event.intervalSeconds ? { interval: event.intervalSeconds } : {}),
              ...(event.expiresInSeconds ? { expires_in: event.expiresInSeconds } : {}),
            };
            signalReady();
          } else if (event.type === "auth_url") {
            session.auth = {
              url: event.url,
              ...(event.instructions ? { instructions: event.instructions } : {}),
            };
            signalReady();
          } else if (event.type === "progress") {
            session.progress = event.message;
          } else if (event.type === "info") {
            session.info.push(event.message);
          }
        },
        prompt: (prompt: AuthPrompt): Promise<string> => {
          // Auto-choose device_code in headless web/self-hosted deployments when available.
          if (
            preferDeviceCode &&
            prompt.type === "select" &&
            prompt.options.some((opt) => opt.id === "device_code")
          ) {
            return Promise.resolve("device_code");
          }
          return new Promise<string>((resolve, reject) => {
            const pending: PendingPrompt = {
              id: randomUUID(),
              type: prompt.type,
              message: prompt.message,
              ...("placeholder" in prompt && prompt.placeholder ? { placeholder: prompt.placeholder } : {}),
              ...("options" in prompt && prompt.options ? { options: prompt.options } : {}),
              resolve: (value: string) => {
                if (session.prompt?.id === pending.id) {
                  session.prompt = null;
                  if (session.status === "prompt") session.status = "pending";
                }
                resolve(value);
              },
              reject: (err: Error) => {
                if (session.prompt?.id === pending.id) {
                  session.prompt = null;
                }
                reject(err);
              },
            };
            const onAbort = () => pending.reject(new Error("Prompt cancelled"));
            prompt.signal?.addEventListener("abort", onAbort, { once: true });
            controller.signal.addEventListener("abort", onAbort, { once: true });
            session.prompt = pending;
            session.status = "prompt";
            signalReady();
          });
        },
      };

      void (async () => {
        try {
          await this.models.login(piProviderId, "oauth", interaction, { agentName: "Denkzeug" });
          // Ensure an llm.model route exists for this provider so models immediately route through the gateway.
          const resourceId = `nautionette-${instanceName}`;
          const existing = this.store.get("llm.model", resourceId);
          if (!existing) {
            this.store.put("llm.model", [
              {
                id: resourceId,
                name: prefix ? `${prefix}/*` : "*",
                provider: providerParam === "copilot" ? "copilot" : piProviderId,
                ...(prefix ? { transformation: { model: `llmRequest.model.stripPrefix("${prefix}/")` } } : {}),
              },
            ]);
          }
          session.status = "complete";
          session.prompt = null;
        } catch (error) {
          session.status = "failed";
          session.prompt = null;
          session.error = error instanceof Error ? error.message : String(error);
        } finally {
          signalReady();
        }
      })();

      await firstEvent;
      writeJson(res, 200, publicSessionState(session));
      return true;
    }

    const inputMatch = /^\/api\/providers\/([^/]+)\/oauth\/login\/([^/]+)\/input$/u.exec(path);
    if (inputMatch && method === "POST") {
      const loginId = decodeURIComponent(inputMatch[2]);
      const session = this.sessions.get(loginId);
      if (!session) {
        writeJson(res, 410, { error: { message: "OAuth login session expired or not found" } });
        return true;
      }
      if (!session.prompt) {
        writeJson(res, 409, { error: { message: "OAuth login is not waiting for input" } });
        return true;
      }
      let body: { value?: string };
      try {
        body = JSON.parse(rawBody.toString("utf8"));
      } catch {
        writeJson(res, 400, { error: { message: "Invalid JSON body" } });
        return true;
      }
      if (typeof body?.value !== "string" || !body.value.trim()) {
        writeJson(res, 400, { error: { message: "Non-empty 'value' is required" } });
        return true;
      }
      session.prompt.resolve(body.value.trim());
      writeJson(res, 200, publicSessionState(session));
      return true;
    }

    const loginMatch = /^\/api\/providers\/([^/]+)\/oauth\/login\/([^/]+)$/u.exec(path);
    if (loginMatch) {
      const loginId = decodeURIComponent(loginMatch[2]);
      const session = this.sessions.get(loginId);
      if (method === "GET") {
        if (!session) {
          writeJson(res, 410, { error: { message: "OAuth login session expired or not found" } });
          return true;
        }
        writeJson(res, 200, publicSessionState(session));
        return true;
      }
      if (method === "DELETE") {
        if (session) {
          session.controller.abort(new Error("OAuth login cancelled"));
          this.sessions.delete(loginId);
        }
        res.writeHead(204);
        res.end();
        return true;
      }
    }

    const credDeleteMatch = /^\/api\/providers\/([^/]+)\/oauth\/credential$/u.exec(path);
    if (credDeleteMatch && method === "DELETE") {
      const piProviderId = this.resolvePiProviderId(decodeURIComponent(credDeleteMatch[1]));
      await this.credentialStore.delete(piProviderId);
      res.writeHead(204);
      res.end();
      return true;
    }

    return false;
  }
}
