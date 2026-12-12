#!/usr/bin/env node
/**
 * The whole contract of a Pi container.
 *
 * In:  AGENT_JOB (base64 JSON) or AGENT_JOB_FILE (large jobs with images/history).
 * Out: NDJSON events on stdout, one JSON object per line, ending in `result`.
 *
 * Containers are disposable; interactive chats resume their durable native Pi session.
 */
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { preparePackages } from "./package-runtime.mjs";
import { cpSync, existsSync, mkdirSync, readFileSync, unlinkSync, writeFileSync } from "node:fs";
import { prepareProjects, projectEnvironment } from "./project-git.mjs";
import { contextUsage } from "./context-usage.mjs";
import { createTelemetry, recordPiStartupLine } from "./telemetry.mjs";
import { createChatControl, listenForChatControl } from "./chat-control.mjs";
import { createChatRecovery } from "./chat-recovery.mjs";
import { prepareFiles, fileReferences } from "./chat-files.mjs";
import { prepareSession } from "./chat-session.mjs";
import { appEventFields } from "./mcp-app-events.mjs";

import brand from "./brand.json" with { type: "json" };

const OUT = process.stdout;
let telemetry;

function emit(event) {
  OUT.write(JSON.stringify(event) + "\n");
}

function log(...args) {
  // stdout is the protocol; anything human goes to stderr.
  console.error("[agent-run]", ...args);
}

function readJob() {
  if (process.env.AGENT_JOB_FILE) {
    const job = JSON.parse(readFileSync(process.env.AGENT_JOB_FILE, "utf8"));
    unlinkSync(process.env.AGENT_JOB_FILE);
    return job;
  }
  const raw = process.env.AGENT_JOB;
  if (!raw) throw new Error("AGENT_JOB is not set");
  return JSON.parse(Buffer.from(raw, "base64").toString("utf8"));
}

function renderPrompt(job) {
  const parts = [];
  let imageNumber = 0;
  const references = (images = []) => images.map(() => `[Attached image ${++imageNumber}]`).join("\n");
  parts.push(job.prompt || (job.images?.length ? "Please examine the attached image(s)." : ""));
  if (job.images?.length) parts.push(references(job.images));
  if (job.files?.length) parts.push(fileReferences(job.files));
  if (job.output_schema) {
    parts.push(
      "",
      "Reply with a single JSON object and nothing else. No prose, no code fence.",
      "It must satisfy this JSON Schema:",
      JSON.stringify(job.output_schema, null, 2),
    );
  }
  return parts.join("\n");
}

function seedHistory(job, workspace, model) {
  if (!job.history?.length) return null;
  // A private, per-call session, not persistent extension state. Historical
  // messages retain their roles; the current /command stays at input offset 0.
  const timestamp = new Date().toISOString();
  const entries = [{ type: "session", version: 3, id: randomUUID(), timestamp, cwd: workspace }];
  let parentId = null;
  for (const message of job.history) {
    const id = randomUUID().replaceAll("-", "").slice(0, 8);
    const content = [{ type: "text", text: (message.content || "") + fileReferences(message.files) }, ...(message.images || [])];
    const usage = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } };
    entries.push({ type: "message", id, parentId, timestamp, message: {
      role: message.role, content, timestamp: Date.now(),
      ...(message.role === "assistant" ? { provider: "nautionette", model,
        api: "pi-messages", stopReason: "stop", usage } : {})
    } });
    parentId = id;
  }
  const file = "/tmp/nautionette-history.jsonl";
  writeFileSync(file, entries.map(entry => JSON.stringify(entry)).join("\n") + "\n", { mode: 0o600 });
  return file;
}

function extractJson(text) {
  if (!text) return null;
  // Only accept an object at the END of the answer (optionally fenced).
  // An earlier example/placeholder must never outrank a later final answer.
  // If that final answer is malformed, fail rather than use stale draft JSON.
  const trimmed = text.trim().replace(/\s*```$/, "").trim();
  for (let start = trimmed.indexOf("{"); start !== -1; start = trimmed.indexOf("{", start + 1)) {
    try {
      return JSON.parse(trimmed.slice(start));
    } catch {
      /* This opening brace is not the start of a complete final object. */
    }
  }
  return null;
}

function checkSchema(value, schema) {
  const problems = [];
  if (schema?.type === "object" && (typeof value !== "object" || value === null || Array.isArray(value))) {
    problems.push("expected a JSON object");
    return problems;
  }
  for (const key of schema?.required ?? []) {
    if (!(key in value)) problems.push(`missing required key '${key}'`);
  }
  return problems;
}

// A tool result is a Pi ToolResult ({ content: [{type:'text'}], details }); the UI
// only ever shows it, so flatten it to text here and cap what crosses the wire.
const MAX_TOOL_RESULT_CHARS = 4000;

function toolResultText(result) {
  if (result == null) return "";
  const text = typeof result === "string"
    ? result
    : (Array.isArray(result.content) ? result.content : [])
        .filter((part) => part?.type === "text" && typeof part.text === "string")
        .map((part) => part.text)
        .join("\n") || JSON.stringify(result);
  return text.length > MAX_TOOL_RESULT_CHARS
    ? `${text.slice(0, MAX_TOOL_RESULT_CHARS)}\n… ${text.length - MAX_TOOL_RESULT_CHARS} more characters`
    : text;
}

function explain(error) {
  // The one failure everybody hits first deserves a sentence, not a status code.
  if (/401/.test(error) && /auth/i.test(error)) {
    return (
      "Model authentication failed. Check the configured model integration in Settings."
    );
  }
  return error;
}

function oomKills() {
  // Docker can OOM-kill Pi while leaving this small supervisor alive. In that
  // case the container itself may exit 0 and Docker's OOMKilled flag is missed.
  try {
    const counters = readFileSync("/sys/fs/cgroup/memory.events", "utf8");
    const count = counters.match(/^oom_kill\s+(\d+)$/m);
    return count ? Number(count[1]) : null;
  } catch {
    return null; // No cgroup v2 evidence: never assume SIGKILL means OOM.
  }
}

async function main() {
  const job = readJob();
  telemetry = createTelemetry(job);
  const toolSpans = new Map();
  const toolUpdateAt = new Map();
  let modelSpan;
  const mode = job.mode ?? "interactive";
  const model = job.model || process.env.AGENT_MODEL;
  if (!model) throw new Error('Choose a model before starting an agent.');
  const workspace = "/workspace";
  // One supervisor per disposable container; no state survives the call.
  const mcpCatalogFile = "/tmp/nautionette-mcp-tools.json";
  let mcpTools;
  const toolSource = (name) => {
    if (!mcpTools && existsSync(mcpCatalogFile)) {
      try { mcpTools = new Set(JSON.parse(readFileSync(mcpCatalogFile, "utf8"))); } catch { /* No provenance yet. */ }
    }
    if (mcpTools?.has(name)) return "mcp";
    return ["read", "write", "edit", "bash", "grep", "find", "ls"].includes(name) ? "local" : "extension";
  };

  const bootstrap = telemetry.start("agent.bootstrap");
  const files = telemetry.start("agent.bootstrap.files", {}, undefined, bootstrap);
  mkdirSync(workspace, { recursive: true });
  if ((job.chat_id || job.project_ids?.length || job.member_mode) && existsSync("/root/.pi/agent")) {
    cpSync("/root/.pi/agent", `${workspace}/.pi-agent`, { recursive: true });
  }
  // Whatever the agent set ships (AGENTS.md and friends) becomes the context for
  // this call. The container is new every time, so this is the only way in.
  if (existsSync("/workspace-defaults")) {
    cpSync("/workspace-defaults", workspace, { recursive: true });
  }
  const durable = Boolean(job.chat_id && job.turn_id);
  prepareFiles(job, workspace, durable ? "/chat-session/attachments" : undefined);
  writeFileSync(`${workspace}/JOB.json`, JSON.stringify({ ...job, history: undefined, images: undefined, project_credentials: undefined, package_runtime: undefined }, null, 2));
  telemetry.end(files);
  if (job.project_ids?.length) {
    emit({ type: "status", state: "projects", message: "Preparing this chat's project worktrees" });
    const worktrees = telemetry.start("agent.bootstrap.worktrees", {}, undefined, bootstrap);
    prepareProjects(job);
    telemetry.end(worktrees);
  }

  const packages = telemetry.start("agent.bootstrap.packages", {}, undefined, bootstrap);
  const packageEnvironment = preparePackages({ compaction: job.compaction });
  telemetry.end(packages);
  const nativeSession = telemetry.start("agent.bootstrap.session", {}, undefined, bootstrap);
  const continuity = durable ? prepareSession(job, workspace) : null;
  telemetry.end(nativeSession);
  telemetry.end(bootstrap);
  if (continuity) emit({ type: "session_ready", id: continuity.id, context_message_ids: continuity.contextMessageIds });
  const historyFile = continuity?.file || seedHistory(job, workspace, model);
  const prompt = renderPrompt(job);
  if (continuity && !/^\/compact(?:\s|$)/.test(prompt)) continuity.beginInput(job.turn_id);
  const interactive = Boolean(job.chat_id);
  const args = ["--mode", interactive ? "rpc" : "json", ...(historyFile ? ["--session", historyFile] : ["--no-session"]),
                "--provider", "nautionette", "--model", model, "--approve"];
  const toolExposure = job.member_mode ? null : job.tool_exposure;
  if (job.member_mode) args.push("--no-builtin-tools", "--exclude-tools", "read,write,edit,bash,grep,find,ls,codemode,tool_search");
  else if (toolExposure && [toolExposure.default, ...Object.values(toolExposure.groups ?? {}), ...Object.values(toolExposure.tools ?? {})].includes("searchable")) {
    // Native tool_search can promote codemode tools into direct declarations.
    args.push("--exclude-tools", "tool_search");
  }
  if (interactive) args.push("--extension", "/usr/local/lib/nautionette/chat-compaction-extension.mjs");
  if (continuity) args.push("--extension", "/usr/local/lib/nautionette/chat-session-extension.mjs");
  const systemInstructions = [job.system_prompt];
  if (job.member_mode) systemInstructions.push("This is a member conversation. Local code execution, filesystem tools, native applications and infrastructure administration are disabled. Use only explicitly shared tools. Ask an administrator for additional access; never attempt to bypass account permissions through a gateway or internal service.");
  if (continuity) systemInstructions.push(
    "This chat resumes its native Pi session, including tools and compaction. Use chat_history to retrieve older exact evidence before repeating an uncertain action. " +
    "Original attachments persist under /chat-session/attachments. Other /workspace files and background processes do not survive. " +
    "Current instructions, tool permissions and credentials govern this turn, not historical permissions."
  );
  if (job.packages?.length) systemInstructions.push(
    "This container is destroyed when your response ends. Background extension work cannot survive across turns. " +
    "Wait for every child you launch and consume its result before giving your final response. " +
    "For pi-subagents async runs, use bg_wait with the returned run ID before finishing, even if the extension suggests returning control for a later notification. " +
    `Use ${brand.name} durable workflows, not extension background jobs, for work that must continue after this turn.`
  );
  const systemPrompt = systemInstructions.filter(Boolean).join("\n\n");
  if (systemPrompt) args.push("--append-system-prompt", systemPrompt);
  if (!interactive) args.push("--", prompt);

  const initialOomKills = oomKills();
  const piStarted = telemetry.enabled ? performance.timeOrigin + performance.now() : undefined;
  const piSpan = telemetry.start("agent.pi.startup", {}, undefined, undefined, piStarted);
  const child = spawn("pi", args, {
    cwd: workspace,
    env: {
      ...process.env,
      // Clear any inherited parent when this agent has telemetry disabled.
      TRACEPARENT: telemetry.traceparent,
      ...projectEnvironment(job),
      ...packageEnvironment,
      AGENT_MODEL: model,
      NAUTIONETTE_MODEL_IMAGES: job.supports_images === false ? "false" : "true",
      NAUTIONETTE_MODEL_API: job.model_api || "",
      NAUTIONETTE_MODEL_LIMITS: JSON.stringify(job.model_limits || {}),
      NAUTIONETTE_MODEL_REASONING: JSON.stringify(job.model_reasoning || {}),
      NAUTIONETTE_MODEL_FALLBACKS: JSON.stringify(job.model_fallbacks || []),
      NAUTIONETTE_REASONING_EFFORT: job.reasoning_effort ?? "",
      NAUTIONETTE_MODE: mode,
      NAUTIONETTE_PI_STARTUP_TIMING: telemetry.enabled ? "1" : "0",
      NAUTIONETTE_MEMBER_MODE: job.member_mode ? "true" : "false",
      // Resolve only the project aliases installed by prepareProjects, without
      // following user-controlled links when reading local workflow sources.
      NAUTIONETTE_WORKFLOW_PROJECT_ALIASES: JSON.stringify(Object.fromEntries(
        (job.project_ids || []).map(id => [`/projects/${id}`, `/projects/.sessions/${id}/${job.chat_id}`]),
      )),
      NAUTIONETTE_MCP_CATALOG_FILE: mcpCatalogFile,
      NAUTIONETTE_TURN_ID: job.turn_id || '',
      NAUTIONETTE_ARTCRAFT_JSON: job.artcraft === undefined ? "" : JSON.stringify(job.artcraft),
      // JSON preserves null (all) versus [] (none) and tool names containing commas.
      NAUTIONETTE_TOOLS_JSON: JSON.stringify(job.tools ?? null),
      NAUTIONETTE_TOOL_EXPOSURE_JSON: JSON.stringify(toolExposure ?? null),
      NAUTIONETTE_MCP_TARGETS_JSON: JSON.stringify(job.mcp_targets ?? null),
      // Compatibility for older/custom agent sets. New bridges use the lossless value above.
      NAUTIONETTE_TOOLS: Array.isArray(job.tools) ? job.tools.join(",") : "",
    },
    stdio: [interactive ? "pipe" : "ignore", "pipe", "pipe"],
  });

  const send = (command) => child.stdin.write(JSON.stringify(command) + "\n");
  const control = interactive ? createChatControl({ send, emit,
    beforeInput: (id) => continuity?.beginInput(id),
    onConsumed: (id, timestamp) => continuity?.consumed(id || job.turn_id, timestamp),
    onRejected: (id) => continuity?.release(id),
  }) : null;
  const fallbackModels = Array.isArray(job.model_fallbacks)
    ? job.model_fallbacks.map((item) => item?.id).filter((id) => typeof id === "string" && id)
    : [];
  const fastFailModels = Array.isArray(job.fast_fail_models)
    ? job.fast_fail_models.filter((id) => typeof id === "string" && id)
    : [];
  let activeModel = model;
  const controlServer = control ? listenForChatControl(control) : null;
  const recovery = createChatRecovery({
    control,
    emit,
    finish: () => child.kill(),
    model,
    fallbackModels,
    fastFailModels,
    setAutoRetry: interactive
      ? (enabled) => send({ type: "set_auto_retry", enabled })
      : null,
    switchModel: fallbackModels.length
      ? (id, nextModel) => {
          activeModel = nextModel;
          send({ id, type: "set_model", provider: "nautionette", modelId: nextModel });
          return true;
        }
      : null,
  });
  child.stdin?.on("error", (error) => log("pi input closed:", error.message));

  let finalText = "";
  let streamed = "";
  let stderr = "";
  let buffer = "";
  let commandCompleted = false;
  let initialIsExtension = false;
  let context = null;
  let usage = null;
  const result = (event) => {
    telemetry.finish(!event.ok);
    emit({ type: "result", ...event, context, usage });
  };

  child.stdout.setEncoding("utf8");
  child.stdout.on("data", (chunk) => {
    buffer += chunk;
    let index;
    while ((index = buffer.indexOf("\n")) !== -1) {
      const line = buffer.slice(0, index).trim();
      buffer = buffer.slice(index + 1);
      if (!line) continue;
      let event;
      try {
        event = JSON.parse(line);
      } catch {
        continue;
      }
      translate(event);
    }
  });

  child.stderr.setEncoding("utf8");
  let stderrLine = "";
  child.stderr.on("data", (chunk) => {
    stderr += chunk;
    if (stderr.length > 8000) stderr = stderr.slice(-8000);
    if (!telemetry.enabled) return;
    const lines = (stderrLine + chunk).split("\n");
    stderrLine = lines.pop().slice(-256);
    for (const line of lines) recordPiStartupLine(telemetry, line.trim(), piStarted, piSpan);
  });

  let assistantSequence = 0;
  let commandNotice = '';
  function translate(event) {
    control?.receive(event);
    recovery.observe(event);
    switch (event.type) {
      case "extension_ui_request":
        if (["select", "confirm", "input", "editor"].includes(event.method)) {
          send({ type: "extension_ui_response", id: event.id, cancelled: true });
          recovery.fail("This package requested an unsupported dialog. Configure it in Settings → Extension library.");
          emit({ type: "error", message: recovery.error });
          child.kill();
        } else if (event.method === "notify") {
          const message = String(event.message || '').slice(0, 500);
          // Pi can emit the notification before the get_commands response;
          // only the handled-command completion path uses this as reply text.
          if (prompt.startsWith('/')) commandNotice = message || commandNotice;
          emit({ type: "status", state: "package", message });
        }
        break;
      case "extension_error":
        recovery.fail("A Pi extension failed. Review its configuration and RPC compatibility in Settings.");
        emit({ type: "error", message: recovery.error });
        child.kill();
        break;
      case "response":
        if (event.id === "compact-initial") {
          commandCompleted = true;
          if (event.success) finalText = "Chat context compacted. Original native history is retained.";
          else recovery.fail(event.error || "Pi compaction failed");
          child.kill();
        }
        if (event.id === "commands" && event.success) {
          telemetry.end(piSpan);
          const commands = event.data?.commands || [];
          initialIsExtension = commands.some(command => command.source === "extension" && `/${command.name}` === prompt.split(/\s/)[0]);
          emit({ type: "commands", commands });
        }
        if (event.id === "initial") {
          if (!event.success) {
            recovery.fail(event.error || "Pi rejected the initial prompt");
            emit({ type: "error", message: recovery.error });
            child.kill();
          } else if (initialIsExtension || event.data?.disposition === 'handled') {
            // Commands that only notify or change state never emit agent_settled.
            send({ id: "command-completion", type: "get_state" });
          }
        }
        if (event.id === "command-completion" && event.success && !event.data?.isStreaming && !event.data?.isCompacting && !event.data?.pendingMessageCount) {
          if (!finalText && !recovery.error) finalText = commandNotice || "Extension command completed.";
          commandCompleted = true;
          child.kill();
        }
        break;
      case "session":
        emit({ type: "session", id: event.id });
        break;
      case "turn_start":
        // One-shot JSON agents have no commands RPC.
        telemetry.end(piSpan);
        telemetry.end(modelSpan, true);
        modelSpan = telemetry.start("gen_ai.chat", { "gen_ai.request.model": activeModel, "gen_ai.operation.name": "chat" });
        // This precedes the provider stream (and its first byte). Waiting for a
        // thinking/text block would charge prefill and hidden reasoning to Other.
        emit({ type: "phase", phase: "model" });
        break;
      case "message_start":
        // Also restore the phase after control.receive consumes a steered input
        // and the backend starts a fresh response timeline.
        if (event.message?.role === "assistant") assistantSequence++;
        if (["assistant", "user"].includes(event.message?.role)) {
          emit({ type: "phase", phase: "model" });
        }
        break;
      case "message_update": {
        const inner = event.assistantMessageEvent;
        // Only observable reasoning is Thinking. Model wait and generating tool
        // arguments are separate elapsed phases, not tool execution or overhead.
        const phase = { thinking_start: "thinking", thinking_end: "model",
          text_start: "reply", text_end: "model", toolcall_start: "tool_input",
          toolcall_end: "model" }[inner?.type];
        if (phase) emit({ type: "phase", phase });
        if (inner?.type === "text_delta" && inner.delta) {
          streamed += inner.delta;
          emit({ type: "delta", text: inner.delta });
        } else if (inner?.type === "thinking_delta" && inner.delta) {
          // Timing and diagnostics are separate from notes shown in the chat.
          emit({ type: "thinking" });
        }
        if (durable && ["thinking_delta", "thinking_end"].includes(inner?.type) && Array.isArray(inner.modelNotes)) {
          for (const note of inner.modelNotes) {
            if (typeof note?.id !== "string" || typeof note.text !== "string" || !note.text) continue;
            emit({ type: "model_note", id: `${assistantSequence}:${note.id}`, text: note.text.slice(0, 4000), replace: note.replace === true });
          }
        }
        break;
      }
      case "tool_execution_start":
        toolSpans.set(event.toolCallId, telemetry.start("tool.call", { "gen_ai.tool.name": event.toolName, "gen_ai.operation.name": "execute_tool" }));
        emit({ type: "tool", id: event.toolCallId, name: event.toolName, source: toolSource(event.toolName), args: event.args });
        break;
      case "tool_execution_update": {
        if (!durable || !toolSpans.has(event.toolCallId) || !Array.isArray(event.partialResult?.content)) break;
        const now = performance.now();
        // Snapshots are sampled every 250ms. Don't persist every shell chunk.
        if (now - (toolUpdateAt.get(event.toolCallId) ?? -Infinity) < 250) break;
        const text = event.partialResult.content.filter(part => part?.type === "text" && typeof part.text === "string")
          .map(part => part.text).join("\n");
        if (text.trim()) {
          toolUpdateAt.set(event.toolCallId, now);
          emit({ type: "tool_update", id: event.toolCallId, text: text.slice(-MAX_TOOL_RESULT_CHARS) });
        }
        break;
      }
      case "tool_execution_end":
        telemetry.end(toolSpans.get(event.toolCallId), Boolean(event.isError));
        toolSpans.delete(event.toolCallId);
        toolUpdateAt.delete(event.toolCallId);
        emit({
          type: "tool_done",
          id: event.toolCallId,
          name: event.toolName,
          source: toolSource(event.toolName),
          error: Boolean(event.isError),
          result: toolResultText(event.result),
          ...appEventFields(event.result),
        });
        break;
      case "message_end": {
        const message = event.message;
        if (message?.role === "assistant") {
          telemetry.end(modelSpan, ["error", "aborted"].includes(message.stopReason), {
            "gen_ai.usage.input_tokens": message.usage?.input || 0,
            "gen_ai.usage.output_tokens": message.usage?.output || 0,
          });
          modelSpan = null;
          context = contextUsage(message, message.model || activeModel);
          usage = context ? message.usage : null;
          // Context remains the latest response; accounting needs every response
          // separately, including tool-loop turns and partially failed requests.
          emit({ type: "usage", context, usage: message.usage ?? null });
          const text = (message.content ?? [])
            .filter((part) => part.type === "text")
            .map((part) => part.text)
            .join("");
          if (text.trim()) finalText = text;
        }
        break;
      }
      case "turn_end":
        continuity?.sync();
        emit({ type: "phase", phase: "other" });
        break;
      case "compaction_start":
      case "compaction_end":
        emit({ type: "compaction", state: event.type === "compaction_start" ? "started" : "completed",
          tokens_before: event.result?.tokensBefore, tokens_after: event.result?.estimatedTokensAfter,
          reason: event.reason, aborted: event.aborted, error: event.errorMessage });
        emit({ type: "phase", phase: "other" });
        break;
      case "auto_retry_start":
        emit({ type: "phase", phase: "other" });
        break;
      case "agent_end":
        emit({ type: "agent_end" });
        break;
      case "agent_settled":
        recovery.settle();
        break;
      default:
        break;
    }
  }

  const completion = new Promise((resolve) => {
    child.on("error", (error) => {
      log("failed to start pi:", error.message);
      stderr += `\n${error.message}`;
      resolve({ code: 127, signal: null });
    });
    child.on("close", (code, signal) => resolve({ code, signal: signal || null }));
  });
  if (interactive) {
    send({ type: "set_steering_mode", mode: "one-at-a-time" });
    send({ id: "commands", type: "get_commands" });
    recovery.configureInitialRetry();
    const images = job.images || [];
    if (continuity && /^\/compact(?:\s|$)/.test(prompt)) {
      send({ id: "compact-initial", type: "compact", customInstructions: prompt.slice(8).trim() });
    } else {
      send({ id: "initial", type: "prompt", message: prompt, ...(images.length ? { images } : {}) });
    }
  }
  const { code, signal } = await completion;
  recovery.close();
  // Only orderly settlement proves these steering inputs were not consumed.
  // A crash leaves them fenced as uncertain; never silently replay them.
  if (recovery.settled || commandCompleted) {
    for (const id of control?.pendingInputs() || []) continuity?.release(id);
  }
  control?.close();
  controlServer?.close();
  continuity?.sync();

  const text = (finalText || streamed).trim();
  const unexpectedExit = interactive ? !recovery.settled && !commandCompleted : code !== 0;
  if (recovery.error || unexpectedExit) {
    const finalOomKills = oomKills();
    const oomKilled = signal === "SIGKILL" && initialOomKills !== null &&
      finalOomKills !== null && finalOomKills > initialOomKills;
    const termination = signal ? `signal ${signal}` : `exit ${code ?? "unknown"}`;
    const hint = oomKilled
      ? " The container's memory controller recorded an OOM kill. Reduce memory use or increase AGENT_MEMORY_LIMIT."
      : signal === "SIGKILL"
        ? " No container OOM kill was confirmed; check host memory and deployment logs."
        : signal === "SIGTERM"
          ? " The Pi process was terminated; check stop requests and service/deployment logs."
          : "";
    const error = explain(recovery.error) ||
      `Pi exited before completing the response (${termination}).${hint} Partial output was retained; verify unfinished tool outcomes before continuing. Diagnostics: ${stderr.trim().slice(-1200) || "no final result"}`;
    result({
      ok: false,
      text,
      output: null,
      reason: recovery.error ? "pi_error" : oomKilled ? "oom_killed" : signal ? "pi_signal" : "pi_incomplete",
      exit_code: code,
      signal,
      error: error + (recovery.totalAttempts ? ` Automatic recovery stopped after ${recovery.totalAttempts} attempt(s); completed work was retained.` : ""),
    });
    return;
  }

  if (job.output_schema) {
    const parsed = extractJson(text);
    if (!parsed) {
      result({
        ok: false,
        text,
        output: null,
        error: "the model returned text where a structured object was declared",
      });
      return;
    }
    const problems = checkSchema(parsed, job.output_schema);
    if (problems.length) {
      result({ ok: false, text, output: parsed, error: problems.join("; ") });
      return;
    }
    result({ ok: true, text, output: parsed });
    return;
  }

  result({ ok: true, text, output: null });
}

main().catch((error) => {
  telemetry?.finish(true);
  emit({ type: "result", ok: false, text: "", output: null, error: String(error?.message ?? error) });
  process.exitCode = 1;
}).finally(async () => {
  telemetry?.finish(true);
  await telemetry?.flush();
});
