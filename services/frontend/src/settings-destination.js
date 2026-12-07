import { computed, inject, provide } from 'vue'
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
