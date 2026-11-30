import { onBeforeUnmount } from 'vue'

// Ignore late UI results, not requests: writes are never retried or represented
// as cancelled after the server may have committed them. A subsequent load is
// authoritative. Also prevents old-account data being shown in a new session.
export function useConnectionRequests (scope) {
  let alive = true
  const generations = new Map()
  function capture (key) {
    const generation = (generations.get(key) || 0) + 1
    generations.set(key, generation)
    const initial = scope()
    return () => alive && initial === scope() && generation === generations.get(key)
  }
  onBeforeUnmount(() => { alive = false; generations.clear() })
  return { capture }
}
