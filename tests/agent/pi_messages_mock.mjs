const EMPTY_USAGE = {
  input: 0,
  output: 0,
  cacheRead: 0,
  cacheWrite: 0,
  totalTokens: 0,
  cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 },
};

export function piTools(body) {
  if (Array.isArray(body?.context?.tools) && body.context.tools.length) return body.context.tools;
  const map = new Map();
  for (const msg of body?.context?.messages || []) {
    if (msg?.role !== "system") continue;
    for (const removed of msg.toolsRemoved || []) {
      const name = typeof removed === "string" ? removed : removed?.name;
      if (name) map.delete(name);
    }
    for (const added of msg.toolsAdded || []) if (added?.name) map.set(added.name, added);
  }
  return [...map.values()];
}

export function piMessages(body) {
  return Array.isArray(body?.context?.messages) ? body.context.messages : [];
}

export function writePiText(res, text, { usage = EMPTY_USAGE, responseModel = "test/model" } = {}) {
  res.writeHead(200, { "content-type": "text/event-stream" });
  const emit = (ev) => res.write(`data: ${JSON.stringify(ev)}\n\n`);
  emit({ type: "start" });
  emit({ type: "text_start", contentIndex: 0 });
  emit({ type: "text_delta", contentIndex: 0, delta: text });
  emit({ type: "text_end", contentIndex: 0, content: text });
  emit({ type: "done", reason: "stop", usage, responseModel });
  res.end();
}

export function writePiToolCall(res, id, name, args, { usage = EMPTY_USAGE, responseModel = "test/model" } = {}) {
  res.writeHead(200, { "content-type": "text/event-stream" });
  const emit = (ev) => res.write(`data: ${JSON.stringify(ev)}\n\n`);
  emit({ type: "start" });
  emit({ type: "toolcall_start", contentIndex: 0, id, toolName: name });
  emit({ type: "toolcall_delta", contentIndex: 0, delta: JSON.stringify(args) });
  emit({ type: "toolcall_end", contentIndex: 0, toolCall: { type: "toolCall", id, name, arguments: args } });
  emit({ type: "done", reason: "toolUse", usage, responseModel });
  res.end();
}
