// Recovery stays inside the live Pi session: never replay a cold job or a tool.
// Native retries and supervisor continuations share a budget for the whole
// container call (including steered inputs), not for each fallback model.
import { randomUUID } from "node:crypto";
import brand from "./brand.json" with { type: "json" };

export const RECOVERY_DELAYS_MS = Object.freeze([2000, 5000]);
const MAX_RECOVERY_ATTEMPTS = 4;
const MAX_RECOVERY_DETAIL_CHARS = 500;

export function sanitizeRecoveryDetail(error) {
  let text = String(error || "").replace(/\s+/g, " ").trim();
  if (!text) return "";
  text = text
    .replace(/\bBearer\s+[A-Za-z0-9._~+/=-]{8,}/gi, "Bearer [redacted]")
    .replace(/\b(?:sk|gh[pous]|github_pat)_[A-Za-z0-9_-]{8,}\b/g, "[redacted]")
    .replace(/\b(api[_-]?key|token|secret|password|authorization)\s*([=:])\s*([^\s,;"']+)/gi, "$1$2[redacted]");
  if (text.length > MAX_RECOVERY_DETAIL_CHARS) {
    text = `${text.slice(0, MAX_RECOVERY_DETAIL_CHARS - 1).trimEnd()}…`;
  }
  return text;
}

export function recoveryReason(error, { allowModelFallback = false } = {}) {
  const text = String(error || "");
  // An unrecovered per-model image cap (e.g. a brand-new multi-image prompt on a
  // stricter tier primary) can switch to a same-tier fallback, never retry in-place.
  if (allowModelFallback && /\btoo\s+many\s+images\b/i.test(text)) {
    return "model image limit";
  }
  // Permanent account/policy/request failures outrank transient-looking words/statuses in their details.
  if (/\b(?:400|401|402|403|405|413|422|501)\b|auth(?:entication|orization)?|unauthori[sz]ed|forbidden|permission|access.denied|api.key|credentials?|billing|credits?|quota|payment|spend.limit|budget|context.{0,30}(?:length|window|limit|overflow)|too.many.tokens|prompt.{0,20}too.long|invalid.(?:request|argument|parameter)|unsupported|content.filter|safety|policy|(?<!pending\s+stream\s+has\s+been\s+)\bcancell?ed\b|\baborted\b/i.test(text)) return null;
  if (/\b404\b|invalid.model|not.found/i.test(text)) {
    return allowModelFallback ? "model unavailable" : null;
  }
  if (/\b429\b|rate.limit|too.many.requests/i.test(text)) return "model rate limit";
  if (/\b(?:500|502|503|504|52[0-9])\b|overload|temporar(?:y|ily)|server.error|internal.error|service.unavailable|provider\s+(?:finish_reason|stopped\s+with):\s*error\b|(?:provider|openrouter)\s+returned\s+an\s+empty\s+response\b|stopped\s+before\s+completing\s+the\s+response|reported\s+a\s+failure\s+while\s+generating\s+the\s+response|repeat\s+the\s+request\s+later|admission\s+ceiling|"type"\s*:\s*"api_error"/i.test(text)) return "temporary model service failure";
  if (/\b(?:408|499)\b|ECONNRESET|ECONNABORTED|ECONNREFUSED|EPIPE|ETIMEDOUT|EAI_AGAIN|ENOTFOUND|UND_ERR_|fetch failed|network.error|provider\s+finish_reason:\s*network_error\b|connection.{0,30}(?:closed|reset|lost|failed|terminated)|stream.{0,30}(?:closed|disconnected|interrupted|terminated)|pending\s+stream\s+has\s+been\s+cancell?ed|ended\s+the\s+response\s+before\s+it\s+was\s+complete|ended\s+without\s+finish_reason|cut\s+short\s+after\s+the\s+reply\s+had\s+begun|socket.hang.up|timed?.out|timeout|unexpected.(?:end|eof)|^terminated$/i.test(text)) return "interrupted model connection";
  if (/^(?:error:\s*)?(?:an?\s+)?unknown (?:model )?(?:error|failure)(?: occurred)?[.!]?$/i.test(text.trim())) return "unknown model error";
  return null;
}

export function modelFailureReason(error) {
  const reason = recoveryReason(error, { allowModelFallback: true });
  // Per-model image caps depend on the chat's prompt, not on provider health.
  if (!reason || reason === "model image limit") return null;
  return reason;
}

function continuationPrompt() {
  // Never interpolate the provider's raw error or fallback model metadata:
  // raw errors are untrusted diagnostic data, and the agent should simply
  // continue the user's task without announcing recovery or failover in chat.
  return `${brand.name} automatic continuation (not a new user request).
The previous model request was interrupted. This is the SAME live session and workspace; completed tool calls and their results are still in context.
Review the user's latest instructions, work already completed, and tool results. Then continue only the unfinished work from the point of failure; do not restart the task or repeat completed actions.
Preserve existing edits and commits. Before retrying any failed or uncertain external action, inspect its current state with a read-only check. If you cannot establish whether it already succeeded, stop and report that concrete blocker instead of risking a duplicate action.
Do not change permissions, credentials, model, configuration, or the scope of the user's request to get past an error. Follow all existing instructions and stop requests. Continue directly without mentioning the interruption or recovery; if the task is already complete, give the final answer.`;
}

export function createChatRecovery({
  control,
  emit,
  finish,
  schedule = setTimeout,
  cancel = clearTimeout,
  model = "",
  fallbackModels = [],
  fastFailModels = [],
  switchModel = null,
  setAutoRetry = null,
}) {
  let modelError = "";
  let compactionError = "";
  let compactionStopped = false;
  let fatalError = "";
  let promptId = null;
  let switchId = null;
  let pendingFallback = null;
  let lastStopReason = null;
  let continuationPending = false;
  let cancelled = false;
  let settled = false;
  let attempts = 0;
  let nativeAttempts = 0;
  let fallbackIndex = 0;
  let timer = null;
  let closed = false;
  let currentModel = typeof model === "string" ? model : "";
  const degradedModels = new Set(
    Array.isArray(fastFailModels)
      ? fastFailModels.filter((id) => typeof id === "string" && id)
      : [],
  );
  let autoRetryEnabled = true;
  const tools = new Set();
  const totalAttempts = () => attempts + nativeAttempts;
  const maxContinuations = Math.max(RECOVERY_DELAYS_MS.length, fallbackModels.length);

  function syncAutoRetry(targetModel, hasNextFallback) {
    if (typeof setAutoRetry !== "function") return;
    // Once the supervisor takes over, one continuation costs one attempt, not
    // a new stack of Pi retries. The RPC toggle precedes the next prompt.
    const desired = attempts === 0 && totalAttempts() < MAX_RECOVERY_ATTEMPTS &&
      !(hasNextFallback && targetModel && degradedModels.has(targetModel));
    if (desired !== autoRetryEnabled) {
      autoRetryEnabled = desired;
      setAutoRetry(desired);
    }
  }

  function observe(event) {
    if (event.type === "agent_start") lastStopReason = null;
    if (event.type === "agent_start" && continuationPending) {
      continuationPending = false;
      if (timer !== null) {
        // Late native/extension work won the race. Do not inject another prompt.
        cancel(timer);
        timer = null;
        control.cancelRecovery();
      }
    }
    if (event.type === "response" && switchId && event.id === switchId) {
      switchId = null;
      const target = pendingFallback;
      pendingFallback = null;
      if (!event.success) {
        fatalError = event.error || `Could not switch to fallback model ${target}.`;
        finish();
        return;
      }
      promptId = `nautionette-recovery-${randomUUID()}`;
      if (cancelled || fatalError || !control.continueRecovery(promptId, continuationPrompt())) {
        settled = true;
        finish();
        return;
      }
      emit({ type: "status", state: "recovering", message: `Switched to ${target}; continuing in the same session` });
      return;
    }
    if (event.type === "response" && promptId && event.id === promptId) {
      promptId = null;
      if (!event.success || event.data?.disposition === "handled") {
        fatalError = event.error || "The automatic continuation was not accepted by Pi.";
        finish();
      }
    }
    if (event.type === "tool_execution_start") tools.add(event.toolCallId);
    if (event.type === "tool_execution_end") tools.delete(event.toolCallId);
    if (event.type === "message_end" && event.message?.role === "assistant") {
      const message = event.message;
      const outcomeModel = currentModel || message.model || "";
      lastStopReason = message.stopReason || "stop";
      if (message.stopReason === "error") {
        modelError = message.errorMessage || "Unknown model error";
        const failureReason = modelFailureReason(modelError);
        if (outcomeModel && failureReason) {
          emit({ type: "model_outcome", model: outcomeModel, ok: false, reason: failureReason });
        }
      } else if (message.stopReason === "aborted") {
        cancelled = true;
        modelError = message.errorMessage || "The model response was aborted.";
      } else {
        // Also clears errors recovered by compaction/steering, not just auto_retry.
        modelError = compactionError = "";
        if (outcomeModel) {
          if (degradedModels.delete(outcomeModel)) {
            syncAutoRetry(outcomeModel, fallbackIndex < fallbackModels.length);
          }
          emit({ type: "model_outcome", model: outcomeModel, ok: true });
        }
      }
    }
    if (event.type === "auto_retry_end") {
      if (event.success && !cancelled) modelError = "";
      else if (event.finalError) {
        modelError = event.finalError;
        if (/cancelled|canceled|aborted/i.test(event.finalError)) cancelled = true;
      }
    }
    if (event.type === "compaction_end") {
      // Post-answer threshold maintenance does not invalidate a completed reply;
      // the container will be discarded anyway. Pre-answer/overflow failures do.
      const afterAnswer = event.reason === "threshold" && lastStopReason === "stop";
      if (event.aborted && !afterAnswer) cancelled = true;
      // Pi's between-tool threshold check may continue after a failed summary.
      // Waiting for agent_settled would then retry the same deterministic failure
      // after every tool batch, and a successful model message would erase it.
      // Native summarization retries have already finished by compaction_end.
      // Stop at this tool-free boundary; never persist a partial checkpoint or
      // inject a replay/continuation into a context that was not repaired.
      if (event.errorMessage && !afterAnswer) {
        compactionError = event.errorMessage;
        if (control && !fatalError) {
          fatalError = `${compactionError}. Completed work and original history were retained; resume in a new message after checking the model's token limits.`;
          emit({ type: "error", message: fatalError });
          compactionStopped = true;
          finish();
        }
      }
    }
    if (control && event.type === "auto_retry_start") {
      nativeAttempts++;
      // The scheduled retry already owns its slot. Prevent Pi scheduling any
      // more, even if it succeeds and the agent later runs another model step.
      syncAutoRetry(currentModel, fallbackIndex < fallbackModels.length);
      emit({ type: "status", state: "retrying",
        message: `Retrying the model request (${totalAttempts()}/${MAX_RECOVERY_ATTEMPTS})`,
      });
    }
    if (control && event.type === "compaction_start") emit({
      type: "status", state: "compacting", message: "Recovering space in the model context",
    });
  }

  function settle() {
    if (!control || closed || settled || continuationPending || compactionStopped) return;
    if (tools.size) fatalError ||= "A tool did not report its result. Automatic continuation is unsafe; verify its outcome before retrying.";
    if (!modelError && !compactionError && !cancelled && lastStopReason !== "stop") {
      fatalError ||= "The model stopped before completing its response. Partial work was retained.";
    }
    const hasFallback = fallbackIndex < fallbackModels.length && typeof switchModel === "function";
    const reason = !fatalError && !compactionError && !cancelled && recoveryReason(modelError, { allowModelFallback: hasFallback });
    if (reason && totalAttempts() < MAX_RECOVERY_ATTEMPTS && attempts < maxContinuations && control.beginRecovery()) {
      const delay = RECOVERY_DELAYS_MS[Math.min(attempts, RECOVERY_DELAYS_MS.length - 1)];
      attempts++;
      const nextFallback = hasFallback ? fallbackModels[fallbackIndex++] : null;
      syncAutoRetry(currentModel, hasFallback);
      const attempt = totalAttempts();
      const detail = sanitizeRecoveryDetail(modelError);
      continuationPending = true;
      emit({
        type: "recovery",
        attempt,
        max_attempts: MAX_RECOVERY_ATTEMPTS,
        reason,
        ...(detail ? { detail } : {}),
        ...(nextFallback ? { fallback_model: nextFallback } : {}),
        message: nextFallback
          ? `Automatic fallback ${attempt}/${MAX_RECOVERY_ATTEMPTS} to ${nextFallback}: ${reason}`
          : `Automatic recovery ${attempt}/${MAX_RECOVERY_ATTEMPTS}: ${reason}`,
      });
      emit({
        type: "status",
        state: "recovering",
        message: nextFallback
          ? `Switching to ${nextFallback} in ${delay / 1000}s (${attempt}/${MAX_RECOVERY_ATTEMPTS}); keeping completed work`
          : `Recovering automatically in ${delay / 1000}s (${attempt}/${MAX_RECOVERY_ATTEMPTS}); keeping completed work`,
      });
      timer = schedule(() => {
        timer = null;
        if (closed) return;
        if (nextFallback) {
          switchId = `nautionette-fallback-${randomUUID()}`;
          pendingFallback = nextFallback;
          currentModel = nextFallback;
          if (cancelled || fatalError || !switchModel(switchId, nextFallback)) {
            settled = true;
            finish();
          }
          return;
        }
        promptId = `nautionette-recovery-${randomUUID()}`;
        if (cancelled || fatalError || !control.continueRecovery(promptId, continuationPrompt())) {
          settled = true;
          finish();
          return;
        }
        emit({ type: "status", state: "recovering", message: "Reviewing completed work and continuing in the same session" });
      }, delay);
      return;
    }
    settled = true;
    finish();
  }

  return {
    observe, settle,
    configureInitialRetry() {
      syncAutoRetry(currentModel, fallbackIndex < fallbackModels.length);
    },
    fail(error) { fatalError = String(error); if (timer !== null) cancel(timer); timer = null; },
    close() { closed = true; if (timer !== null) cancel(timer); timer = null; },
    get error() { return fatalError || compactionError || modelError || (cancelled ? "The agent operation was aborted." : ""); },
    get settled() { return settled; },
    get attempts() { return attempts; },
    get totalAttempts() { return totalAttempts(); },
  };
}
