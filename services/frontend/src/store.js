/**
 * One shared reactive store. Every view reads the same lists, and the live
 * event stream is what keeps them fresh, so nothing polls.
 */
import { computed, reactive } from 'vue'
import { api, liveEvents, server } from './api'
import { account, clearAccount } from './auth-session.js'
import { delivery } from './delivery'
import { chatCache, chatCacheScope, warmChatCache } from './chat-cache'
import { agentConfig, globalChatConfig, resolveAgentConfig } from './agent-config'
import { createChatSettings } from './new-chat-settings'
import { createAgentNavigation } from './agent-navigation'
import { preferenceError } from './preferences'
import router from './router'
import { createMcpAuthState } from './mcp-auth-state.js'

export const chatSettings = createChatSettings({ scope: chatCacheScope, onError: message => { preferenceError.value = message } })

const agentNavigation = createAgentNavigation({ scope: () => `${chatCacheScope()}:${account.user?.role || 'signed-out'}`, fetchAgents: () => guard(() => api.agents()) })
export const ARCHIVE_PAGE_SIZE = 50
const emptyArchive = () => ({ items: [], offset: 0, loading: false, error: '' })
const emptyCatalog = () => ({ agent_sets: [], agents: [], models: [], tools: [], default_model: '', default_agent_set: 'default', default_agent_id: null })
const state = reactive({
  ready: false,
  catalogLoaded: false,
  catalogLoading: false,
  catalogError: '',
  refreshError: '',
  liveStatus: 'connecting',
  system: { components: [], agent_sets: [] },
  catalog: emptyCatalog(),
  agentNavigation: agentNavigation.state,
  chats: [],
  archivedChats: emptyArchive(),
  archivedChatCount: null,
  chatActivity: null,
  agentUsage7d: null,
  projects: [],
  projectsLoaded: false,
  projectsLoading: false,
  projectsError: '',
  workflows: [],
  workflowsLoaded: false,
  workflowsLoading: false,
  workflowsError: '',
  draftsError: '',
  workflowInputDraft: null,
  drafts: [],
  runs: [],
  events: [],
  mcpAuth: { connections: [], prompt: null, busyName: '', error: '', snoozedUntil: 0 }
})
function mcpDeviceScope () {
  try {
    const url = new URL(server.url || globalThis.location.origin)
    url.username = url.password = url.search = url.hash = ''
    return url.href.replace(/\/$/, '')
  } catch { return 'local' }
}
const mcpAuth = createMcpAuthState({ state: state.mcpAuth, scope: chatCacheScope,
  deviceScope: mcpDeviceScope, storage: () => globalThis.localStorage, events: globalThis,
  onError: error => { state.mcpAuth.error = error.message },
  fetchStatus: () => guard(() => api.mcpAuthStatus()),
  rejectRequests: ids => api.dismissMcpOAuth(ids) })

const listeners = new Set()
let source = null
let catalogRequest = 0
let chatsRequest = 0
let archiveRequest = 0
const archiveOpen = () => router.currentRoute.value.name === 'chats' && router.currentRoute.value.query.archive === '1'
let workflowsRequest = 0
let runsRequest = 0
let projectsRequest = 0
let refreshInFlight = null

function emit (event) {
  listeners.forEach((fn) => fn(event))
}

export function onLiveEvent (fn) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

async function guard (loader) {
  try {
    return await loader()
  } catch (error) {
    if (error.status === 401) clearAccount()
    else if (!error.status) return null
    else throw error
    return null
  }
}

export const actions = {
  async loadSystem () {
    const data = await guard(() => api.system())
    if (data) state.system = data
  },

  loadAgents: () => agentNavigation.load(),

  async setAgentVisibility (id, hidden) {
    const scope = chatCacheScope()
    const saved = await api.setAgentVisibility(id, hidden)
    if (scope === chatCacheScope()) {
      agentNavigation.setHidden(id, saved.hidden)
      actions.loadAgents()
      actions.loadChats().catch(() => {})
    }
  },

  async loadCatalog (refresh = false) {
    const scope = chatCacheScope()
    const request = ++catalogRequest
    state.catalogLoading = true
    state.catalogError = ''
    try {
      const data = await guard(() => api.catalog(refresh))
      if (scope !== chatCacheScope() || request !== catalogRequest) return false
      if (data) { state.catalog = data; state.catalogLoaded = true; state.catalogError = ''; return true }
      state.catalogError = 'Could not load chat defaults.'
    } catch (error) { if (scope === chatCacheScope() && request === catalogRequest) state.catalogError = error.message }
    finally { if (scope === chatCacheScope() && request === catalogRequest) state.catalogLoading = false }
    return false
  },

  // Successful writes are authoritative even if subsequent discovery is offline.
  syncAgentCatalog (patch) {
    catalogRequest++ // An older discovery response must not undo this saved edit.
    state.catalogLoading = false
    const catalog = { ...state.catalog, ...patch }
    const defaults = globalChatConfig(catalog)
    catalog.agents = (catalog.agents || []).map(agent => ({ ...agent, resolved: resolveAgentConfig(agent.config || {}, agent.model_source ? { ...defaults, model: null, reasoning_effort: null } : defaults) }))
    catalog.chat_defaults = agentConfig(catalog, catalog.default_agent_id ?? null)
    state.catalog = catalog
    if (patch.agents) {
      agentNavigation.sync(patch.agents)
      if (!state.agentNavigation.visibilityLoaded) actions.loadAgents()
    }
  },

  applyAgentSettings (settings) {
    const defaults = globalChatConfig(settings)
    actions.syncAgentCatalog({ global_chat_defaults: defaults, default_model: defaults.model,
      default_agent_set: defaults.agent_set, default_agent_id: settings.default_agent_id ?? null })
  },

  // Creation already returned the authoritative chat. Opening it must not wait
  // for another list request or for the offline cache to finish writing.
  addChat (chat, scope = chatCacheScope()) {
    if (scope !== chatCacheScope()) return
    state.chats = [chat, ...state.chats.filter(item => item.id !== chat.id)]
    chatCache.saveList(state.chats, scope)
    chatCache.put({ chat, messages: [], active_turn: null }, scope)
  },

  async loadArchivedChats (offset = state.archivedChats.offset) {
    const scope = chatCacheScope(), request = ++archiveRequest
    const archive = state.archivedChats
    archive.loading = true
    archive.error = ''
    if (archive.offset !== offset) archive.items = []
    archive.offset = offset
    const current = () => request === archiveRequest && scope === chatCacheScope()
    try {
      const data = await guard(() => api.archivedChats(offset, ARCHIVE_PAGE_SIZE))
      if (!current()) return
      if (!Array.isArray(data?.chats) || !Number.isInteger(data.archived_count)) throw new Error('Could not load archived chats.')
      if (offset > 0 && offset >= data.archived_count) {
        return await actions.loadArchivedChats(Math.max(0, Math.floor((data.archived_count - 1) / ARCHIVE_PAGE_SIZE) * ARCHIVE_PAGE_SIZE))
      }
      archive.items = data.chats
      state.archivedChatCount = data.archived_count
    } catch (error) {
      if (current()) archive.error = error.message
    } finally {
      if (current()) archive.loading = false
    }
  },

  async loadChats () {
    if (archiveOpen()) actions.loadArchivedChats()
    const scope = chatCacheScope()
    const request = ++chatsRequest
    const data = await guard(() => api.chats())
    if (data && scope === chatCacheScope() && request === chatsRequest) {
      state.chats = data.chats
      state.archivedChatCount = data.archived_count ?? null
      // Activity is server-wide and never restored from the offline list cache.
      state.chatActivity = data.activity || null
      state.agentUsage7d = data.agent_usage_7d || null
      await chatCache.saveList(data.chats, scope)
      warmChatCache(data.chats, scope)
    }
  },

  async loadProjects () {
    const scope = chatCacheScope(), request = ++projectsRequest
    state.projectsLoading = true; state.projectsError = ''
    try {
      const data = await guard(() => api.projects())
      if (scope !== chatCacheScope() || request !== projectsRequest) return false
      if (!data) { state.projectsError = 'Could not load projects.'; return false }
      state.projects = data.projects; state.projectsLoaded = true
      return true
    } catch (error) { if (scope === chatCacheScope() && request === projectsRequest) state.projectsError = error.message; return false }
    finally { if (scope === chatCacheScope() && request === projectsRequest) state.projectsLoading = false }
  },

  async loadWorkflows () {
    const scope = chatCacheScope(), request = ++workflowsRequest
    state.workflowsLoading = true; state.workflowsError = ''; state.draftsError = ''
    const [workflows, drafts] = await Promise.allSettled([
      guard(() => api.workflows()),
      account.user?.role === 'admin' ? guard(() => api.drafts()) : Promise.resolve({ drafts: [] })
    ])
    if (scope !== chatCacheScope() || request !== workflowsRequest) return false
    state.workflowsLoading = false
    if (workflows.status === 'fulfilled' && workflows.value) { state.workflows = workflows.value.workflows; state.workflowsLoaded = true }
    else state.workflowsError = workflows.reason?.message || 'Could not load workflows.'
    if (drafts.status === 'fulfilled' && drafts.value) state.drafts = drafts.value.drafts
    else state.draftsError = drafts.reason?.message || 'Could not load workflow drafts.'
    return !state.workflowsError
  },

  async loadRuns () {
    const scope = chatCacheScope(), request = ++runsRequest
    const data = await guard(() => api.runs())
    if (data && scope === chatCacheScope() && request === runsRequest) state.runs = data.runs
  },

  async loadMcpAuth () {
    if (!account.user || account.user.role !== 'admin') return
    try { await mcpAuth.refresh(); state.mcpAuth.error = '' } catch (error) { state.mcpAuth.error = error.message }
  },
  openMcpLogin: item => mcpAuth.open(item),
  dismissMcpLogin: (failed = true) => mcpAuth.dismiss(failed),
  beginMcpLogin: name => mcpAuth.begin(name),
  finishMcpLogin: name => mcpAuth.finish(name),
  snoozeMcpLogin: duration => mcpAuth.snooze(duration),
  async resumeMcpLoginReminders () {
    try { await mcpAuth.resume(); state.mcpAuth.error = '' } catch (error) { state.mcpAuth.error = error.message }
  },

  async loadEvents () {
    const data = await guard(() => api.events())
    if (data) state.events = data.events.slice().reverse()
  },

  async refreshAll () {
    if (!account.user) return
    const scope = chatCacheScope()
    if (refreshInFlight?.scope === scope) return refreshInFlight.promise
    const pending = { scope, promise: null }
    refreshInFlight = pending
    pending.promise = (async () => {
      const loaders = [actions.loadCatalog(), actions.loadChats(), actions.loadAgents(), actions.loadProjects(), actions.loadWorkflows(), actions.loadRuns()]
      if (account.user?.role === 'admin') loaders.push(actions.loadSystem(), actions.loadMcpAuth())
      const results = await Promise.allSettled(loaders)
      if (scope !== chatCacheScope()) return
      state.ready = true
      state.refreshError = results.some(result => result.status === 'rejected') ? 'Some workspace data could not be refreshed. Loaded sections remain available.' : ''
    })().finally(() => { if (refreshInFlight === pending) refreshInFlight = null })
    return pending.promise
  },

  openSettings (tab = 'account') {
    return router.push(`/settings/${tab}`)
  },

  resetAccount () {
    actions.disconnect()
    catalogRequest++
    chatsRequest++
    archiveRequest++
    workflowsRequest++
    runsRequest++
    projectsRequest++
    refreshInFlight = null
    state.ready = state.catalogLoaded = state.catalogLoading = false
    state.projectsLoaded = state.projectsLoading = state.workflowsLoaded = state.workflowsLoading = false
    state.catalogError = state.projectsError = state.workflowsError = state.draftsError = state.refreshError = ''
    state.catalog = emptyCatalog()
    state.system = { components: [], agent_sets: [] }
    state.chats = []; state.chatActivity = null; state.agentUsage7d = null
    state.archivedChats = emptyArchive(); state.archivedChatCount = null; state.projects = []
    state.workflows = []; state.workflowInputDraft = null; state.drafts = []; state.runs = []; state.events = []
    agentNavigation.reset({ restoreCached: Boolean(account.user) })
    mcpAuth.clear()
  },

  connect () {
    source?.close()
    source = null
    if (!account.user) return
    state.liveStatus = 'connecting'
    const scope = chatCacheScope()
    chatsRequest++
    // resetAccount owns clearing account data. Retrying the same connection
    // must keep the current list and activity intact until fresh data arrives.
    chatCache.list(scope).then((chats) => {
      if (scope === chatCacheScope() && !state.chats.length) state.chats = chats || []
    })
    delivery.connect()
    emit({ kind: 'client.reconnect' })
    source = liveEvents((event) => {
      if (event.account_id && event.account_id !== account.user?.id) { clearAccount(); return }
      state.events.unshift(event)
      state.events = state.events.slice(0, 200)
      const kind = event.kind || ''
      if (kind === 'connected') actions.refreshAll().catch(() => {})
      if (kind === 'agent.visibility.changed') {
        actions.loadAgents()
        actions.loadChats().catch(() => {})
      }
      if (account.user?.role !== 'admin' && !/^(chat|run|workflow)\./.test(kind)) return
      if (kind.startsWith('run.')) actions.loadRuns().catch(() => {})
      if (kind.startsWith('workflow.') || kind.startsWith('promote.')) actions.loadWorkflows().catch(() => {})
      if (kind.startsWith('chat.')) actions.loadChats().catch(() => {})
      if (kind.startsWith('project.')) actions.loadProjects().catch(() => {})
      if (kind === 'agent.profile.changed') actions.loadAgents()
      if (['model.integration.changed', 'model_tiers.changed', 'mcp.server.changed', 'settings.changed', 'agent.profile.changed'].includes(kind)) actions.loadCatalog(true).catch(() => {})
      if (kind === 'settings.changed') { actions.loadWorkflows().catch(() => {}); actions.loadRuns().catch(() => {}) }
      if (kind.startsWith('mcp.oauth.') || kind === 'mcp.server.changed') actions.loadMcpAuth().catch(() => {})
      emit(event)
    }, error => {
      state.liveStatus = error.permanent ? 'failed' : 'reconnecting'
      if (error.status === 401) clearAccount()
    }, () => { state.liveStatus = 'connected' })
  },

  disconnect () {
    source?.close()
    source = null
    state.liveStatus = 'disconnected'
    delivery.disconnect()
  }
}

export const store = state

export const health = computed(() => {
  const components = state.system.components || []
  if (!components.length) return 'unknown'
  return components.every((component) => component.status === 'ok') ? 'ok' : 'degraded'
})

export const draftCount = computed(() => state.drafts.length)

/** What this model can actually be handed, using the backend's own arithmetic. */
export function historyBudget (modelId) {
  const context = state.catalog.context || {}
  if (context.override) return context.override
  const id = modelId || state.catalog.default_model
  const model = (state.catalog.models || []).find((item) => item.id === id)
  if (model?.context_length) {
    return Math.round(model.context_length * context.chars_per_token * context.history_share)
  }
  return context.fallback || 200000
}
