import { onMounted, onUnmounted } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { useQuasar } from 'quasar'

// Subview changes keep mounted forms. Category changes must not silently lose
// permission or permanent-retention drafts (including browser back navigation).
export function guardManagementDrafts (dirty, category, busy) {
  const $q = useQuasar()
  const leave = (to, from) => {
    if (busy?.value && to.path !== from.path) return false
    if (to.path === category || to.path.startsWith(`${category}/`) || !dirty.value) return true
    return new Promise(resolve => {
      $q.dialog({ title: 'Discard unsaved changes?', message: 'Your changes have not been saved. Stay here to save them, or discard this draft.', cancel: { label: 'Keep editing' }, ok: { label: 'Discard changes' } })
        .onOk(() => resolve(true)).onCancel(() => resolve(false)).onDismiss(() => resolve(false))
    })
  }
  onBeforeRouteLeave(leave)
  onBeforeRouteUpdate(leave)
  const beforeUnload = event => { if (dirty.value || busy?.value) { event.preventDefault(); event.returnValue = '' } }
  onMounted(() => window.addEventListener('beforeunload', beforeUnload))
  onUnmounted(() => window.removeEventListener('beforeunload', beforeUnload))
}
