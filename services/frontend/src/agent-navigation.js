import { reactive } from 'vue'

export const AGENT_NAVIGATION_KEY = 'nautionette.agent-navigation.v1'

// Only navigation metadata is cached, never portraits, prompts or configuration.
function entries (agents, hiddenIds = new Set()) {
  if (!Array.isArray(agents)) return []
  return agents.filter(agent => agent && !agent.system && typeof agent.id === 'string' && agent.id && typeof agent.name === 'string' && agent.name)
    .map(({ id, name, hidden }) => ({ id, name, ...(hidden || hiddenIds.has(id) ? { hidden: true } : {}) }))
}

/** Navigation must not wait for remote model/tool discovery or image decoding. */
export function createAgentNavigation ({ scope, fetchAgents, storage = () => sessionStorage }) {
  const key = () => `${AGENT_NAVIGATION_KEY}:${encodeURIComponent(scope())}`
  function restore () {
    try { return entries(JSON.parse(storage().getItem(key()) || '[]')) } catch { return [] }
  }
  const state = reactive({ agents: [], hiddenIds: new Set(), visibilityLoaded: false, loaded: false, error: '' })
  let request = 0

  function restoreState (cached) {
    state.hiddenIds = new Set(cached.filter(agent => agent.hidden).map(agent => agent.id))
    state.agents = cached.map(({ id, name }) => ({ id, name }))
  }
  restoreState(restore())

  function saveCache () {
    try { storage().setItem(key(), JSON.stringify(entries(state.agents, state.hiddenIds))) } catch { /* Optional, tab-local cache. */ }
  }

  function sync (agents, hiddenIds = state.hiddenIds) {
    request++ // A delayed read must not undo an authoritative profile edit.
    state.agents = agents.filter(agent => !agent.system)
    state.hiddenIds = new Set(hiddenIds)
    state.loaded = true
    state.error = ''
    saveCache()
  }

  return {
    state, sync,
    setHidden (id, hidden) {
      request++ // Ignore older reads that might undo a committed visibility change.
      if (hidden) state.hiddenIds.add(id)
      else state.hiddenIds.delete(id)
      saveCache()
    },
    async load () {
      const target = scope(), current = ++request
      try {
        const data = await fetchAgents()
        if (target !== scope() || current !== request) return
        if (!Array.isArray(data?.agents)) throw new Error('Could not load agents.')
        sync(data.agents, data.hidden_agent_ids || [])
        state.visibilityLoaded = true
      } catch (error) {
        if (target === scope() && current === request) state.error = error.message || 'Could not load agents.'
      }
    },
    reset ({ restoreCached = false } = {}) {
      request++
      restoreState(restoreCached ? restore() : [])
      state.loaded = state.visibilityLoaded = false
      state.error = ''
    },
    clear () {
      request++
      restoreState([])
      state.loaded = state.visibilityLoaded = false
      state.error = ''
      try { storage().removeItem(key()) } catch { /* Storage may be disabled. */ }
    }
  }
}
