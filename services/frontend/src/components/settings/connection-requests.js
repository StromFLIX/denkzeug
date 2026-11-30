import { onBeforeUnmount } from 'vue'

// UI-result guards, not authorization or request cancellation. Invalidate reads
// after an authoritative write so pre-write responses cannot undo saved state.
export function createConnectionRequests (scope) {
  let alive = true
  const generations = new Map()
  function invalidate (key) { generations.set(key, (generations.get(key) || 0) + 1) }
  function capture (key) {
    invalidate(key)
    const generation = generations.get(key), initial = scope()
    return () => alive && initial === scope() && generation === generations.get(key)
  }
  function dispose () { alive = false; generations.clear() }
  return { capture, invalidate, dispose }
}

export function useConnectionRequests (scope) {
  const requests = createConnectionRequests(scope)
  onBeforeUnmount(requests.dispose)
  return requests
}
