/**
 * Shared agent ordering and top-N selection for navigation and welcome quick-switch.
 * Usage counts come from 7-day server activity; ties fall back to name, then id.
 */
export function sortAgents (agents, { order = 'usage', usage = null } = {}) {
  return [...(agents || [])].sort((a, b) => (
    (order === 'usage' ? (usage?.[b.id] ?? 0) - (usage?.[a.id] ?? 0) : 0)
    || a.name.localeCompare(b.name)
    || a.id.localeCompare(b.id)
  ))
}

/**
 * Return up to `limit` agents in ranked order. If `activeId` is a valid agent
 * outside the top slice, replace the last slot so the selected agent stays visible
 * without reordering the rest of the strip.
 */
export function topAgents (agents, { limit = 5, order = 'usage', usage = null, activeId = null } = {}) {
  const ranked = sortAgents(agents, { order, usage })
  if (ranked.length <= limit) return ranked
  const slice = ranked.slice(0, limit)
  if (activeId && !slice.some(agent => agent.id === activeId)) {
    const active = ranked.find(agent => agent.id === activeId)
    if (active) slice[limit - 1] = active
  }
  return slice
}
