import { computed, inject, onBeforeUnmount, provide, watch } from 'vue'
import { useRoute } from 'vue-router'
import { findSettingsSection, settingsScope } from './settings-registry.js'

const contextKey = Symbol('settings context')

export function provideSettingsContext (context) {
  provide(contextKey, context)
}

/** Read-only routed child key; an empty key denotes the category itself. */
export function useSettingsDestination () {
  const context = inject(contextKey, null)
  const route = useRoute()
  return context?.destination || computed(() => route.params.destination || '')
}

/** Full-page editors use the Settings header’s parent control on compact screens. */
export function useSettingsEditor (active, label, close) {
  const back = inject(contextKey, null)?.editorBack
  if (!back) return
  const entry = { label, close }
  const clear = () => { if (back.value === entry) back.value = null }
  watch(active, value => { if (value) back.value = entry; else clear() }, { immediate: true, flush: 'sync' })
  onBeforeUnmount(clear)
}

export function useSettingsScope () {
  const context = inject(contextKey, null)
  return computed(() => settingsScope(context?.section.value?.scope))
}

/** Keep one mounted category while navigating between its destinations or hub. */
export function useSettingsCategory () {
  const context = inject(contextKey, null)
  const route = useRoute()
  return context?.section || computed(() => findSettingsSection(route.params.tab))
}
