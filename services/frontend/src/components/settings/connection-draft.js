import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'

// Memory-only snapshots. Never persist connection drafts or secrets in storage.
export function useConnectionDraft (snapshot, active, dialog, cancelImmediately, pendingWrite = () => false) {
  const baseline = ref('')
  const dirty = computed(() => active() && snapshot() !== baseline.value)
  function markClean () { baseline.value = snapshot() }
  function discard () {
    if (!dirty.value) return Promise.resolve(true)
    return new Promise(resolve => {
      dialog({ title: 'Discard connection changes?', message: 'Unsaved settings and credentials will be cleared.', cancel: true, ok: 'Discard changes' })
        .onOk(() => resolve(true)).onCancel(() => resolve(false)).onDismiss(() => resolve(false))
    })
  }
  async function leave (to, from) {
    if (to.path === from.path) return true // Keep existing search/hash anchors.
    if (pendingWrite()) return false // A configuration request can still commit.
    if (cancelImmediately()) return true // Only a genuinely cancellable OAuth flow.
    return discard()
  }
  function beforeUnload (event) {
    if (dirty.value || pendingWrite()) { event.preventDefault(); event.returnValue = '' }
  }
  onBeforeRouteLeave(leave)
  onBeforeRouteUpdate(leave)
  onMounted(() => window.addEventListener('beforeunload', beforeUnload))
  onBeforeUnmount(() => { baseline.value = ''; window.removeEventListener('beforeunload', beforeUnload) })
  return { dirty, markClean, discard }
}
