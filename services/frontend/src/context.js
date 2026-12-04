// The context window is a model limit, not the transcript's character budget.
export function modelContextWindow (catalog, modelId) {
  const id = modelId || catalog?.default_model
  if (!id) return null
  const entry = catalog?.models?.find((model) => model.id === id) ||
    catalog?.model_tiers?.find((tier) => tier.id === id)
  const window = entry?.context_length ??
    (entry?.primary_model ? catalog?.models?.find((model) => model.id === entry.primary_model)?.context_length : null)
  return Number.isSafeInteger(window) && window > 0 ? window : null
}

function modelMatches (context, modelId, catalog, selection) {
  if (!context?.model || !modelId) return false
  if (context.model === modelId) return true
  if (selection) return selection === modelId
  if (!modelId.startsWith('tier:')) return false
  const tier = catalog?.model_tiers?.find((item) => item.id === modelId)
  if (!tier) return false
  return context.model === tier.primary_model || (tier.fallback_models || []).includes(context.model)
}

export function latestContext (messages, activeTurn, modelId, catalog = null) {
  // A new container gets a fresh prompt. Don't show the previous turn's usage while waiting.
  const lastAssistant = activeTurn ? null : messages.findLast((message) => message.role === 'assistant')
  const context = activeTurn ? activeTurn.context : lastAssistant?.meta?.context
  const selection = activeTurn ? activeTurn.model_tier?.selection : lastAssistant?.meta?.model_tier?.selection
  if (context?.source !== 'provider' || !modelMatches(context, modelId, catalog, selection) ||
      !Number.isSafeInteger(context.tokens) || context.tokens <= 0) return null
  return context
}

export function contextMeter (context, window) {
  const tokens = context?.tokens ?? null
  const percent = tokens !== null && window ? Math.round(tokens / window * 100) : null
  const count = (value) => value.toLocaleString()
  const label = percent !== null ? `${percent}% context` : tokens !== null ? `${count(tokens)} tokens` : 'Context unknown'
  const detail = tokens !== null
    ? `${count(tokens)}${window ? ` of ${count(window)}` : ''} tokens — last model response. ` +
      'Includes system instructions, tools, cached input and output; excludes unsent text. ' +
      'Chats resume native Pi sessions. Compaction retains a summary and recent context; original history stays retrievable.'
    : 'Token usage is unavailable until the model reports it. No character-based estimate is used.'
  return {
    label,
    title: detail + (window ? ` Model window: ${count(window)} tokens.` : ' Model context window is unknown.'),
    percent,
    width: Math.min(100, percent ?? 0)
  }
}
