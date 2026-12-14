import { randomBytes } from "node:crypto";
import type { IncomingMessage } from "node:http";

// Only recognize provider image blocks, not arbitrary URLs in text, tool calls
// or tool schemas. Count the encoded data on the wire, not decoded pixels.
function imageStats(payload: unknown): { count: number; bytes: number } {
  let count = 0;
  let bytes = 0;
  function visit(value: unknown): void {
    if (Array.isArray(value)) {
      for (const item of value) visit(item);
      return;
    }
    if (!value || typeof value !== "object") return;
    const block = value as Record<string, unknown>;
    const image = block.type === "input_image" || block.type === "image_url" || block.type === "image";
    if (image || block.inlineData) {
      count++;
      const url = block.image_url;
      const data = typeof url === "string" ? url : (url as { url?: unknown } | undefined)?.url;
      const source = block.source as { type?: unknown; data?: unknown } | undefined;
      const inline = block.inlineData as { data?: unknown } | undefined;
      if (typeof data === "string" && data.startsWith("data:image/")) bytes += Buffer.byteLength(data);
      else if (source?.type === "base64" && typeof source.data === "string") bytes += Buffer.byteLength(source.data);
      else if (typeof inline?.data === "string") bytes += Buffer.byteLength(inline.data);
      return;
    }
    for (const field of ["input", "messages", "contents", "content", "parts", "output"]) visit(block[field]);
  }
  visit(payload);
  return { count, bytes };
}

// pi-ai's public stream currently exposes the provider error as display text.
// Project only machine fields from its JSON suffix, never the message/body.
// Field paths are restricted to protocol keys, not user-defined schema properties.
const providerField = /^(?:reasoning_effort|reasoning(?:\.effort)?|thinking(?:\.type|\.budget_tokens)?|generationConfig(?:\.thinkingConfig(?:\.(?:thinkingLevel|thinkingBudget))?)?|(?:messages|input|contents|tools)(?:\[\d{1,6}\]|\.\d{1,6})?(?:\.(?:content|role|parts|function|parameters|type|name|strict|tool_calls|tool_call_id|functionCall|functionResponse|input_schema|functionDeclarations)(?:\[\d{1,6}\]|\.\d{1,6})?)*|model|temperature|max_tokens|max_completion_tokens|max_output_tokens|tool_choice|response_format)$/;

export function providerErrorFields(message: string | undefined): { code?: string; field?: string } {
  if (!message || message.length > 8192) return {};
  const start = message.indexOf("{");
  const end = message.lastIndexOf("}");
  if (start < 0 || end <= start) return {};
  try {
    const data = JSON.parse(message.slice(start, end + 1));
    const error = data?.error ?? data;
    const code: unknown = error?.code;
    // Bound paths before parsing them; do not capture messages or arbitrary names.
    const field: unknown = error?.param ?? error?.field;
    return {
      ...(typeof code === "string" && code.length <= 64 && /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/.test(code) ? { code } : {}),
      ...(typeof field === "string" && field.length <= 128 && providerField.test(field) ? { field } : {}),
    };
  } catch { return {}; }
}

type Attributes = Record<string, string | number>;
const attribute = ([key, value]: [string, string | number]) => ({ key, value: typeof value === "number"
  ? { intValue: String(value) } : { stringValue: value.slice(0, 256) } });
const epochNs = () => String(BigInt(Math.round((performance.timeOrigin + performance.now()) * 1000)) * 1000n);

export function createUpstreamTelemetry(env = process.env, send = globalThis.fetch) {
  const endpoint = env.OTEL_EXPORTER_OTLP_ENDPOINT;
  const enabled = Boolean(endpoint) && (env.OTEL_SDK_DISABLED ?? "true").toLowerCase() !== "true";
  type Span = {
    traceId: string; spanId: string; parentSpanId: string; flags: number;
    startTimeUnixNano: string; endTimeUnixNano: string; name: string; kind: number;
    attributes: ReturnType<typeof attribute>[]; status: { code: number };
  };
  const queue: Span[] = [];
  let inFlight: Promise<void> | undefined;
  async function exportBatch() {
    const spans = queue.splice(0);
    try {
      const headers = new Headers({ "content-type": "application/json" });
      for (const item of (env.OTEL_EXPORTER_OTLP_HEADERS ?? "").split(",").filter(Boolean)) {
        const at = item.indexOf("=");
        if (at > 0) headers.set(item.slice(0, at).trim(), decodeURIComponent(item.slice(at + 1).trim()));
      }
      const resource = { attributes: Object.entries({
        "service.name": env.OTEL_SERVICE_NAME || "nautionette-agentgateway",
        "service.namespace": "nautionette",
        "service.version": env.APP_VERSION || "dev",
        "deployment.environment.name": env.APP_ENVIRONMENT || "production",
        "deployment.environment": env.APP_ENVIRONMENT || "production",
      }).map(attribute) };
      await send(`${endpoint!.replace(/\/$/, "")}/v1/traces`, {
        method: "POST", headers, signal: AbortSignal.timeout(2000),
        body: JSON.stringify({ resourceSpans: [{ resource, scopeSpans: [{ scope: { name: "denkzeug.gateway" }, spans }] }] }),
      });
    } catch { /* observability must never interrupt inference */ }
  }
  function flush() {
    if (!inFlight && queue.length) inFlight = exportBatch().finally(() => { inFlight = undefined; });
    return inFlight;
  }
  const timer = enabled ? setInterval(() => void flush(), 5000).unref() : undefined;

  return {
    begin(req: IncomingMessage, route: { provider: string; model: string; api: string }) {
      if (!enabled) return;
      const header = req.headers.traceparent;
      if (typeof header !== "string") return;
      const parent = /^00-([a-f0-9]{32})-([a-f0-9]{16})-([a-f0-9]{2})$/.exec(header);
      if (!parent || /^0+$/.test(parent[1]) || /^0+$/.test(parent[2])) return;
      const flags = parseInt(parent[3], 16);
      if (!(flags & 1)) return;
      const attrs: Attributes = {
        "denkzeug.upstream.provider": route.provider,
        "gen_ai.request.model": route.model,
        "denkzeug.upstream.api": route.api,
      };
      let startTimeUnixNano = epochNs();
      let payloadAt = performance.now();
      let usedFetch = false;
      return {
        payload(value: unknown) {
          const stats = imageStats(value);
          attrs["denkzeug.upstream.request.image_count"] = stats.count;
          attrs["denkzeug.upstream.request.image_bytes"] = stats.bytes;
          payloadAt = performance.now();
        },
        fetch: (async (input, init) => {
          usedFetch = true;
          startTimeUnixNano = epochNs();
          const start = performance.now();
          const body = init?.body;
          if (typeof body === "string") attrs["http.request.body.size"] = Buffer.byteLength(body);
          else if (ArrayBuffer.isView(body) || body instanceof ArrayBuffer) attrs["http.request.body.size"] = body.byteLength;
          else if (body instanceof Blob) attrs["http.request.body.size"] = body.size;
          const response = await globalThis.fetch(input, init);
          attrs["http.response.status_code"] = response.status;
          attrs["denkzeug.upstream.response_headers_ms"] = Math.round(performance.now() - start);
          return response;
        }) satisfies typeof globalThis.fetch,
        response(response: { status: number }) {
          // Some SDKs do not expose their fetch. Status still helps, but don't
          // claim precise time to headers (SDKs can decode errors first).
          if (!usedFetch) {
            attrs["http.response.status_code"] = response.status;
            attrs["denkzeug.upstream.provider_response_ms"] = Math.round(performance.now() - payloadAt);
          }
        },
        end(failed: boolean, message?: string) {
          const { code, field } = failed ? providerErrorFields(message) : {};
          if (code) attrs["denkzeug.upstream.error_code"] = code;
          if (field) attrs["denkzeug.upstream.error_field"] = field;
          if (queue.length >= 256) queue.shift();
          queue.push({
            traceId: parent[1], parentSpanId: parent[2], spanId: randomBytes(8).toString("hex"), flags,
            name: "gateway.llm.upstream", kind: 3, startTimeUnixNano, endTimeUnixNano: epochNs(),
            attributes: Object.entries(attrs).map(attribute), status: { code: failed ? 2 : 1 },
          });
        },
      };
    },
    async close() {
      clearInterval(timer);
      await inFlight;
      await flush();
    },
  };
}

export type UpstreamTelemetry = ReturnType<typeof createUpstreamTelemetry>;
