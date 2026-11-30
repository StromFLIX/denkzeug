// Cache-preserving image budget projection for native Pi sessions.
//
// 1. Models without a hard wire image cap (or while total images <= maxImages)
//    return undefined so Pi keeps the exact prefix and mid-conversation system
//    messages untouched (zero KV-cache churn).
// 2. When total images exceed maxImages, we evict a batch down to lowWaterMark
//    (default ceil(maxImages / 2), while always retaining up to maxImages from
//    the latest active turn) and pin those omitted image positions for the
//    active model so subsequent steps hit the frozen prefix instead of sliding
//    one image per step.
// 3. Raw session history and original workspace/attachment files are never modified.

export const TEXT_ONLY_IMAGE_NOTICE =
  '[Historical image input omitted for this text-only route; original attachment files remain available.]';

export const OMITTED_IMAGE_NOTICE =
  '[Older image omitted from active visual context to stay within this model\'s image limit; re-read the file or restore the attachment/output if visual inspection is needed again.]';

export function knownModelMaxImages(modelId, { supportsImages = true } = {}) {
  if (supportsImages === false) return 0;
  if (typeof modelId !== 'string' || !modelId) return Infinity;
  // Copilot's /chat/completions Gemini routes enforce a hard 10-image ceiling
  // (whereas Copilot's max_prompt_images=1/5 on GPT/Claude are non-enforced UI hints).
  if (/^copilot\/gemini-/i.test(modelId)) return 10;
  return Infinity;
}

export function parseTooManyImagesLimit(error) {
  const text = String(error || '');
  const patterns = [
    /too\s+many\s+images\b[^.\n]{0,120}?\b(?:maximum(?:\s+allowed)?(?:\s+for\s+model\s+\S+)?\s+is|max(?:imum)?|at\s+most|limit(?:\s+is)?)\s+(\d+)\b/i,
    /\b(?:maximum(?:\s+allowed)?(?:\s+number\s+of\s+images)?|at\s+most)\s+(\d+)\s+images?\b/i,
    /\bimages?\s+(?:limit|maximum|cap)\b[^.\n]{0,60}?\b(\d+)\b/i,
    /\baccepts?\s+at\s+most\s+(\d+)\s+images?\b/i,
  ];
  for (const pattern of patterns) {
    const match = pattern.exec(text);
    if (match) {
      const limit = Number(match[1]);
      if (Number.isSafeInteger(limit) && limit >= 0) return limit;
    }
  }
  if (/\btoo\s+many\s+images\b/i.test(text)) return -1;
  return null;
}

function messageAnchor(message, index) {
  if (message.role === 'toolResult' && typeof message.toolCallId === 'string' && message.toolCallId) {
    return `tool:${message.toolCallId}`;
  }
  if (typeof message.timestamp === 'number' && Number.isFinite(message.timestamp) && message.timestamp > 0) {
    return `${message.role}:ts:${message.timestamp}:${index}`;
  }
  return `${message.role}:idx:${index}`;
}

function collectImages(messages) {
  const slots = [];
  let lastBatchStartIndex = messages.length;
  // Protect only the newest pending step (either the trailing batch of toolResult
  // messages or, if no tools have run yet since the prompt, the trailing user
  // message), so batch eviction drops down to ceil(maxImages / 2) and freezes
  // the historical prefix.
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i]?.role === 'toolResult') {
      lastBatchStartIndex = i;
      continue;
    }
    if (lastBatchStartIndex === messages.length && messages[i]?.role === 'user') {
      lastBatchStartIndex = i;
    }
    break;
  }
  for (let msgIndex = 0; msgIndex < messages.length; msgIndex++) {
    const message = messages[msgIndex];
    if (!Array.isArray(message?.content)) continue;
    const anchor = messageAnchor(message, msgIndex);
    let imageOrdinal = 0;
    for (let partIndex = 0; partIndex < message.content.length; partIndex++) {
      if (message.content[partIndex]?.type === 'image') {
        slots.push({
          key: `${anchor}#${imageOrdinal++}`,
          msgIndex,
          partIndex,
          inLatestStep: msgIndex >= lastBatchStartIndex,
        });
      }
    }
  }
  return slots;
}

function omitImagesFromMessages(messages, omittedKeys, slots, notice) {
  const byMessage = new Map();
  for (const slot of slots) {
    if (!omittedKeys.has(slot.key)) continue;
    let partSet = byMessage.get(slot.msgIndex);
    if (!partSet) {
      partSet = new Set();
      byMessage.set(slot.msgIndex, partSet);
    }
    partSet.add(slot.partIndex);
  }
  if (!byMessage.size) return undefined;
  return messages.map((message, msgIndex) => {
    const omittedParts = byMessage.get(msgIndex);
    if (!omittedParts) return message;
    const kept = message.content.filter((_part, partIndex) => !omittedParts.has(partIndex));
    return {
      ...message,
      content: [...kept, { type: 'text', text: notice }],
    };
  });
}

export function createImageContextProjector({ env = process.env } = {}) {
  const learnedLimits = new Map();
  // Per-model pinned omission set so prefix eviction happens in batches, not 1-by-1.
  const pinnedOmissions = new Map();

  function effectiveMaxImages(model) {
    const modelId = model?.id || env.AGENT_MODEL || '';
    const modelSupportsImages = Array.isArray(model?.input)
      ? model.input.includes('image')
      : env.NAUTIONETTE_MODEL_IMAGES !== 'false';
    if (!modelSupportsImages) return 0;
    const known = knownModelMaxImages(modelId, { supportsImages: true });
    const learned = learnedLimits.has(modelId) ? learnedLimits.get(modelId) : Infinity;
    return Math.min(known, learned);
  }

  function omittedSetFor(modelId) {
    let set = pinnedOmissions.get(modelId);
    if (!set) {
      set = new Set();
      pinnedOmissions.set(modelId, set);
    }
    return set;
  }

  function project(messages, model) {
    if (!Array.isArray(messages) || !messages.length) return undefined;
    const slots = collectImages(messages);
    if (!slots.length) return undefined;

    const modelId = model?.id || env.AGENT_MODEL || '';
    const maxImages = effectiveMaxImages(model);

    if (maxImages <= 0) {
      const allKeys = new Set(slots.map((slot) => slot.key));
      return omitImagesFromMessages(messages, allKeys, slots, TEXT_ONLY_IMAGE_NOTICE);
    }

    const omitted = omittedSetFor(modelId);
    // Prune stale keys that vanished (e.g. after native token compaction).
    const presentKeys = new Set(slots.map((slot) => slot.key));
    for (const key of omitted) {
      if (!presentKeys.has(key)) omitted.delete(key);
    }

    const activeSlots = slots.filter((slot) => !omitted.has(slot.key));
    if (activeSlots.length > maxImages) {
      // Batch-evict down to ceil(maxImages / 2) for cache stability, while
      // preserving the newest user/tool-batch images up to maxImages when they fit.
      const latestStepCount = activeSlots.filter((slot) => slot.inLatestStep).length;
      const lowWaterMark = Math.min(maxImages, Math.max(Math.ceil(maxImages / 2), latestStepCount));
      const dropCount = activeSlots.length - lowWaterMark;
      for (let i = 0; i < dropCount; i++) {
        omitted.add(activeSlots[i].key);
      }
    }

    if (!omitted.size) return undefined;
    return omitImagesFromMessages(messages, omitted, slots, OMITTED_IMAGE_NOTICE);
  }

  function recordTooManyImagesError(error, messages, model) {
    const parsed = parseTooManyImagesLimit(error);
    if (parsed === null) return null;
    const modelId = model?.id || env.AGENT_MODEL || '';
    const slots = collectImages(messages || []);
    const omitted = omittedSetFor(modelId);
    const activeCount = slots.filter((slot) => !omitted.has(slot.key)).length;
    const currentLimit = effectiveMaxImages(model);
    const nextLimit = parsed >= 0
      ? parsed
      : activeCount > 1
        ? Math.floor(activeCount / 2)
        : 0;
    // Never retry identically if we could not reduce the active image count.
    if (activeCount <= nextLimit && currentLimit <= nextLimit) return null;
    // Check whether the user's latest prompt itself carries more images than allowed
    // (with no tool results after it yet). Silently dropping a brand-new user
    // attachment would answer about an image the model never saw.
    const lastMessage = Array.isArray(messages) ? messages.at(-1) : null;
    const latestUserImages = lastMessage?.role === 'user' && Array.isArray(lastMessage.content)
      ? lastMessage.content.filter((part) => part?.type === 'image').length
      : 0;
    if (latestUserImages > nextLimit) {
      learnedLimits.set(modelId, nextLimit);
      return { recoverable: false, limit: nextLimit, latestUserImages };
    }
    learnedLimits.set(modelId, nextLimit);
    return { recoverable: true, limit: nextLimit, previousActive: activeCount };
  }

  return { project, recordTooManyImagesError, effectiveMaxImages };
}
