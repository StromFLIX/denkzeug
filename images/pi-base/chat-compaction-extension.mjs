// Loaded for chats regardless of agent set.
// 1. Abort inside Pi's boundary hook when required compaction fails: an RPC
//    supervisor alone can race the next model request after compaction_end.
// 2. Enforce cache-preserving image budgets across both durable and cold chats,
//    plus reactive batch-eviction recovery on provider "too many images" 400s,
//    without rewriting raw session history or invalidating unchanged prefixes.
import { createImageContextProjector } from './image-context.mjs';

export default function (pi) {
  let afterAnswer = false;
  let lastFailedAssistant = null;
  const imageProjector = createImageContextProjector();
  const retriedModels = new Set();

  pi.on('agent_start', () => { afterAnswer = false; });
  pi.on('message_end', event => {
    if (event.message?.role !== 'assistant') return;
    afterAnswer = event.message.stopReason === 'stop';
    lastFailedAssistant = event.message.stopReason === 'error' ? event.message : null;
  });
  pi.on('session_compact_failed', (event, ctx) => {
    // Native retries are exhausted. Do not retry the same broken checkpoint
    // after each tool batch. Leave optional post-answer maintenance non-fatal.
    const optional = event.reason === 'threshold' && afterAnswer;
    if (event.errorMessage && !event.aborted && !optional) ctx.abort();
  });
  pi.on('context', (event, ctx) => {
    const projected = imageProjector.project(event.messages, ctx?.model);
    if (!projected) return;
    return { messages: projected };
  });
  pi.on('agent_before_settle', (event, ctx) => {
    if (event.outcome !== 'error' || !lastFailedAssistant?.errorMessage) return;
    const model = ctx?.model;
    const modelKey = model?.id || process.env.AGENT_MODEL || '';
    if (retriedModels.has(modelKey)) return;
    const adjusted = imageProjector.recordTooManyImagesError(
      lastFailedAssistant.errorMessage,
      event.context.contextMessages,
      model,
    );
    if (!adjusted?.recoverable) return;
    retriedModels.add(modelKey);
    const failedEntry = event.context.contextEntries.findLast(
      entry => entry.sourceEntry.type === 'message' && entry.messages.some(m => m.role === 'assistant'),
    );
    lastFailedAssistant = null;
    if (!failedEntry) return;
    return {
      entries: [
        ...event.entries,
        { type: 'context_edit', targetId: failedEntry.sourceEntry.id, replacement: null },
      ],
      continue: true,
    };
  });
}
