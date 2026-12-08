import { randomUUID } from "node:crypto";
import type { ServerResponse } from "node:http";
import type { AssistantMessage } from "@earendil-works/pi-ai";
import type { StructuredFormat } from "./openai-format.js";

export function isContentFiltered(message: AssistantMessage): boolean {
  return message.rawStopReason === "content_filter" || message.rawStopReason === "incomplete.content_filter";
}

function outputPart(kind: "output_text" | "refusal", value: string) {
  return kind === "refusal" ? { type: kind, refusal: value } : { type: kind, text: value, annotations: [] };
}

export function responsesPresentation(model: string, format?: StructuredFormat, id = `resp_${randomUUID()}`) {
  const itemId = `msg_${randomUUID()}`;
  const base = {
    id,
    object: "response",
    created_at: Math.floor(Date.now() / 1000),
    model,
    text: { format: format ?? { type: "text" } },
    error: null,
    incomplete_details: null,
  };
  const item = (status: string, content: ReturnType<typeof outputPart>[]) => ({
    id: itemId, type: "message", role: "assistant", status, content,
  });
  return {
    itemId,
    item,
    inProgress: { ...base, status: "in_progress", output: [], usage: null },
    final(message: AssistantMessage, text: string, refusal: string) {
      const reason = isContentFiltered(message) ? "content_filter" : message.stopReason === "length" ? "max_output_tokens" : null;
      const status = reason ? "incomplete" : "completed";
      return {
        ...base,
        status,
        incomplete_details: reason ? { reason } : null,
        output: [item(status, [refusal ? outputPart("refusal", refusal) : outputPart("output_text", text)])],
        usage: {
          input_tokens: message.usage.input + message.usage.cacheRead + message.usage.cacheWrite,
          input_tokens_details: { cached_tokens: message.usage.cacheRead },
          output_tokens: message.usage.output,
          output_tokens_details: { reasoning_tokens: message.usage.reasoning ?? 0 },
          total_tokens: message.usage.totalTokens,
        },
      };
    },
  };
}

/** SSE for the tool-free, single-message subset exposed by the Responses endpoint. */
export function responsesSse(res: ServerResponse, model: string, format?: StructuredFormat) {
  const presentation = responsesPresentation(model, format);
  let sequence = 0;
  let kind: "output_text" | "refusal" | undefined;
  let emitted = "";
  const indices = { item_id: presentation.itemId, output_index: 0, content_index: 0 };
  const send = (type: string, data: object) => {
    if (!res.destroyed) res.write(`event: ${type}\ndata: ${JSON.stringify({ type, sequence_number: sequence++, ...data })}\n\n`);
  };
  const append = (partKind: NonNullable<typeof kind>, delta: string) => {
    if (kind && kind !== partKind) throw new Error("Upstream mixed text and refusal in a single response");
    if (!kind) {
      kind = partKind;
      send("response.output_item.added", { output_index: 0, item: presentation.item("in_progress", []) });
      send("response.content_part.added", { ...indices, part: outputPart(kind, "") });
    }
    if (delta) {
      emitted += delta;
      send(`response.${kind}.delta`, { ...indices, delta, ...(kind === "output_text" ? { logprobs: [] } : {}) });
    }
  };
  res.writeHead(200, {
    "content-type": "text/event-stream; charset=utf-8",
    "cache-control": "no-cache, no-transform",
    connection: "keep-alive",
  });
  send("response.created", { response: presentation.inProgress });
  send("response.in_progress", { response: presentation.inProgress });
  // Reasoning may run for a long time without a text delta. Comments keep the
  // connection alive without adding events to the OpenAI wire protocol.
  const keepAlive = setInterval(() => {
    if (!res.destroyed && !res.writableNeedDrain) res.write(": keep-alive\n\n");
  }, 15_000);
  keepAlive.unref();
  const stopKeepAlive = () => clearInterval(keepAlive);
  res.once("close", stopKeepAlive);
  return {
    append,
    close() {
      stopKeepAlive();
      res.end();
    },
    finish(message: AssistantMessage, text: string, refusal: string) {
      const value = refusal || text;
      if (!value.startsWith(emitted)) throw new Error("Upstream final text did not match streamed text");
      append(refusal ? "refusal" : "output_text", value.slice(emitted.length));
      send(`response.${kind}.done`, { ...indices, ...(refusal ? { refusal } : { text, logprobs: [] }) });
      const response = presentation.final(message, text, refusal);
      const item = response.output[0];
      send("response.content_part.done", { ...indices, part: item.content[0] });
      send("response.output_item.done", { output_index: 0, item });
      send(`response.${response.status}`, { response });
    },
    fail(code: string, message: string) {
      send("response.failed", { response: {
        ...presentation.inProgress, status: "failed", error: { code, message },
        output: kind ? [presentation.item("incomplete", [outputPart(kind, emitted)])] : [],
      } });
    },
  };
}
