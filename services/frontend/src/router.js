import { createRouter, createWebHistory } from 'vue-router'
import { account } from './auth-session.js'
import { canOpenRoute } from './account.js'
import { canonicalSettingsLocation, settingsPath } from './settings-registry.js'

const routes = [
  // Keep /chats as the mobile list/back destination; launch into the composer.
  { path: '/', redirect: { path: '/chats', query: { welcome: '1' } } },
  { path: '/chats/new', redirect: to => ({ path: '/chats', query: { ...to.query, archive: undefined, welcome: '1' } }) },
  { path: '/chats/:id?', name: 'chats', component: () => import('./views/ChatPane.vue') },
  { path: '/workflows/:name?', name: 'workflows', component: () => import('./views/WorkflowPane.vue') },
  { path: '/workflows/:name/runs/:id', name: 'workflow-run', meta: { section: 'workflows' }, component: () => import('./views/RunPane.vue') },
  { path: '/runs', redirect: '/workflows?view=runs' },
  { path: '/runs/:id', name: 'runs', meta: { section: 'workflows' }, component: () => import('./views/RunPane.vue') },
  { path: '/cli/connect', name: 'cli-pairing', component: () => import('./views/CliPairing.vue') },
  { path: '/settings/:tab?/:destination?', name: 'settings', component: () => import('./views/SettingsPane.vue') },
  { path: '/:catchAll(.*)', redirect: '/chats' }
]

const router = createRouter({
  history: createWebHistory(),
  routes
})

router.beforeEach(to => {
  if (account.user && !canOpenRoute(to)) return '/chats'
  if (to.name === 'settings') return canonicalSettingsLocation(to)
})

// The list a view sits on top of, and so the place its back button belongs.
const UNDER = { chats: '/chats', workflows: '/workflows', runs: '/workflows?view=runs', 'workflow-run': '/workflows?view=runs' }

/**
 * Opening straight onto a detail view (deep link, reload, Android cold start) leaves
 * nothing underneath it, so a back gesture would leave the app. Put its list under it
 * before the first render.
 */
export async function seedHistory () {
  // Resolve redirects first: / launches into the welcome composer, which is
  // also a full-screen detail on mobile and needs the chat list underneath it.
  await router.isReady()
  const entry = router.currentRoute.value
  if (entry.name === 'settings') {
    if (window.history.state?.back) return
    await router.replace('/chats')
    await router.push('/settings')
    if (entry.params.tab) {
      if (entry.params.destination) await router.push(settingsPath(entry.params.tab))
      await router.push(entry.fullPath)
    } else if (entry.fullPath !== '/settings') await router.replace(entry.fullPath)
    return
  }
  const list = UNDER[entry.name]
  const welcome = (entry.name === 'chats' && entry.query.welcome === '1') || (entry.name === 'workflows' && entry.query.view === 'runs')
  // Vue Router persists its back entry across reloads. Keep that real origin
  // (including agent filters and settings callers) instead of inserting a new
  // list/detail pair every time the page or native webview is restored.
  if (window.history.state?.back || !list || (entry.path === list && !welcome)) return
  const parent = router.resolve(list)
  const query = ['chats', 'apps'].includes(entry.name) ? { ...parent.query, ...entry.query } : { ...parent.query }
  delete query.welcome
  await router.replace({ path: parent.path, query })
  await router.push(entry.fullPath)
}

export const archivedChatsLocation = () => ({ path: '/chats', query: { archive: '1' } })

/** Chat links retain the list they were opened from, including on mobile. An explicit agent selection leaves the archive. */
export function chatLocation (id = '', agent = undefined) {
  const current = router.currentRoute.value.query
  if (agent === undefined && current.archive === '1') {
    return { ...archivedChatsLocation(), path: id ? `/chats/${id}` : '/chats' }
  }
  const selected = agent === undefined ? current.agent : agent
  return { path: id ? `/chats/${id}` : '/chats', query: typeof selected === 'string' && selected ? { agent: selected } : {} }
}

export function newChatTargetLocation () {
  return { path: '/chats', query: { ...chatLocation('', router.currentRoute.value.query.agent ?? null).query, welcome: '1' } }
}

/** Back out of a detail view without stacking history when that is where we came from. */
export function backTo (path) {
  const target = router.resolve(path).fullPath
  if (window.history.state?.back === target) router.back()
  else router.push(path)
}

export default router
