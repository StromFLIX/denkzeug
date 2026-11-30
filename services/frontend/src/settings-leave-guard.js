import { onMounted, onUnmounted, unref } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import { account } from './auth-session.js'
import { leavingSettingsPane } from './settings-edit.js'

/** Component-local, memory-only drafts; query/hash navigation within a pane is safe. */
export function useSettingsLeaveGuard (dirty, message = 'Discard unsaved settings changes and leave this page?', busy = false) {
  const needsGuard = () => Boolean(account.user && unref(dirty))
  const saving = () => Boolean(account.user && unref(busy))
  const confirmLeave = () => !saving() && (!needsGuard() || window.confirm(message))
  onBeforeRouteLeave(confirmLeave)
  onBeforeRouteUpdate((to, from) => !leavingSettingsPane(to, from) || confirmLeave())
  function beforeUnload (event) {
    if (!needsGuard() && !saving()) return
    event.preventDefault()
    event.returnValue = ''
  }
  onMounted(() => window.addEventListener('beforeunload', beforeUnload))
  onUnmounted(() => window.removeEventListener('beforeunload', beforeUnload))
  return confirmLeave
}
