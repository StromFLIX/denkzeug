<template>
  <section id="model-integrations" class="setting connection-pane" aria-label="Model integrations">
    <div class="row integration-head">
      <div class="provider-heading grow">
        <h2>Model providers</h2>
        <p class="caption dim">Connect providers to make their models available in chat.</p>
      </div>
      <button
        class="btn btn--sm btn--primary"
        :disabled="!state.writable || !state.available.length || loginBusy || Boolean(busy)" @click="toggleAdd"
      >
        Add provider
      </button>
    </div>
    <p v-if="loading" class="caption dim" role="status">Loading model integrations…</p>
    <div v-if="loadError" class="connection-error" role="alert">
      <p>{{ loadError }}</p>
      <p v-if="loadedAt" class="caption dim">Showing cached integrations. Last check: {{ checkedAt(loadedAt) }}.</p>
      <button class="btn btn--outline" :disabled="loading || Boolean(busy) || loginBusy" @click="load">Retry loading integrations</button>
    </div>
    <p v-if="loadedAt && !loadError" class="caption dim">Last discovery check: {{ checkedAt(loadedAt) }}</p>
    <p v-if="loadedAt && !state.writable" class="caption dim">Integrations are managed by gateway configuration and cannot be changed here.</p>

    <div v-if="adding" class="integration-add">
      <template v-if="!selected">
        <div class="section-label">Available integrations</div>
        <input
          v-if="state.available.length > 8"
          v-model="providerSearch"
          type="search"
          class="input provider-search"
          placeholder="Search providers (e.g. OpenAI Codex, Google, Bedrock, Vertex)…"
          aria-label="Search available providers"
        />
        <button
          v-for="integration in filteredAvailable" :key="integration.type"
          class="integration-option" @click="choose(integration)"
        >
          <span class="material-icons">add_circle_outline</span>
          <span class="grow">
            <strong>{{ integration.name }}</strong>
            <span v-if="integration.oauth?.supported" class="chip chip--sm">OAuth</span>
            <span class="caption dim">{{ integration.description }}</span>
          </span>
        </button>
        <p v-if="!filteredAvailable.length" class="caption dim">No providers match "{{ providerSearch }}".</p>
      </template>
      <template v-else>
        <div class="row">
          <button class="btn btn--icon btn--sm" aria-label="Back to integrations" :disabled="Boolean(busy)" @click="back">
            <span class="material-icons">arrow_back</span>
          </button>
          <strong class="grow">
            {{ selected.configured ? 'Configure' : 'Add' }} {{ selected.name }}
          </strong>
        </div>
        <p class="caption dim">{{ selected.description }}</p>
        <CopilotLogin
          v-if="selected.type === 'copilot'" ref="copilotLogin"
          :config="{ integration_id: draft.integration_id }"
          :disabled="Boolean(busy) || !state.writable || !draftValid"
          @busy="loginBusy = $event" @connected="connected"
        />
        <ProviderOAuthLogin
          v-else-if="selected.oauth?.supported" ref="providerOAuthLogin"
          :provider="selected.type"
          :provider-name="selected.name"
          :oauth="selected.oauth"
          :disabled="Boolean(busy) || !state.writable"
          @busy="loginBusy = $event" @connected="oauthConnected"
        />
        <p v-if="selected.type === 'copilot'" class="caption dim">
          Alternatively, configure a GitHub token manually below.
        </p>
        <p v-else-if="selected.oauth?.supported && selected.fields?.length" class="caption dim">
          Alternatively, configure an API key manually below.
        </p>
        <DeclaredField
          v-for="field in selected.fields" :key="field.key" v-model="draft[field.key]"
          :field="field" :credential="selected.credential"
          :disabled="Boolean(busy) || loginBusy || (selected.configured && field.key === 'slug')"
        />
        <p class="caption dim">
          Credentials stay on agentgateway and are never returned to this page.
        </p>
        <p v-if="formError" class="connection-error" role="alert">{{ formError }}</p>
        <p v-if="busy && action === 'save'" class="caption" role="status">Saving {{ selected.name }} configuration to agentgateway…</p>
        <div class="row integration-actions">
          <button class="btn btn--sm" :disabled="Boolean(busy)" @click="requestCancel">Cancel</button>
          <button
            v-if="selected.fields?.length || !selected.oauth?.supported"
            class="btn btn--sm btn--primary" :disabled="Boolean(busy) || loginBusy || !draftValid" @click="save"
          >
            {{ busy
              ? 'Saving…'
              : selected.configured ? 'Save configuration' : 'Add integration' }}
          </button>
        </div>
      </template>
    </div>

    <p v-if="loadedAt && !loadError && !state.integrations.length && !loading" class="caption dim integration-empty">
      No model integration is configured.
    </p>
    <div class="connections-heading"><h3>Connections <small>{{ state.integrations.length }}</small></h3>
      <button class="btn btn--sm btn--outline" :disabled="loading || Boolean(busy) || loginBusy" @click="refresh">
        {{ loading ? 'Checking…' : 'Refresh models' }}
      </button>
    </div>
    <div v-if="state.integrations.length" class="provider-list">
      <div class="provider-columns caption dim" aria-hidden="true"><span>Provider</span><span>Connection</span><span>Models</span></div>
    <div v-for="item in state.integrations" :key="item.instance" class="integration-card">
      <div class="provider-row">
        <div class="provider-identity"><span class="provider-mark" aria-hidden="true">{{ item.name.slice(0, 1) }}</span><div><strong>{{ item.name }}</strong><div class="caption dim">{{ credentialLabel(item.credential || { mode: 'none' }) }}</div></div></div>
        <span class="chip provider-status" :class="providerStatus(item).tone ? `chip--${providerStatus(item).tone}` : ''">{{ providerStatus(item).label }}</span>
        <span class="caption provider-count">{{ item.model_count }} models</span>
        <button v-if="item.oauth?.supported || item.type === 'copilot'" class="btn btn--sm provider-signin" :disabled="Boolean(busy) || loginBusy || !state.writable" @click="item.type === 'copilot' ? signIn(item) : signInOAuth(item)">{{ item.type === 'copilot' ? 'Sign in with GitHub' : 'Sign in' }}</button>
      </div>
      <p v-if="item.discovery?.ok === false" class="caption integration-warning" role="alert">{{ item.discovery.message || 'Discovery failed. Test access or configure this provider.' }}</p>
      <p v-if="rowErrors[item.instance]" class="connection-error" role="alert">{{ rowErrors[item.instance] }} Retry Remove below.</p>
      <div v-if="tests[item.instance]" class="line" :role="tests[item.instance].ok ? 'status' : 'alert'">
        <span class="dot" :class="tests[item.instance].ok ? 'dot--ok' : 'dot--bad'" />
        <span class="caption grow">{{ tests[item.instance].message }}</span>
        <span class="caption dim">Last test: {{ checkedAt(tests[item.instance].checkedAt) }}</span>
        <span v-if="tests[item.instance].status" class="caption dim">
          HTTP {{ tests[item.instance].status }}
        </span>
      </div>
      <details class="integration-details">
        <summary :aria-label="`Actions for ${item.name}`"><span aria-hidden="true">···</span></summary>
        <p class="caption dim">{{ item.description }}</p>
        <p class="caption dim">Route: <code class="mono">{{ item.model_match }}</code></p>
        <div class="row integration-actions">
        <button
          class="btn btn--sm btn--outline" :disabled="Boolean(busy) || loginBusy" @click="test(item)"
        >
          {{ busy === item.instance && action === 'test' ? 'Testing…' : tests[item.instance]?.ok === false ? 'Retry test' : 'Test' }}
        </button>
        <SettingsActionsMenu :label="`Actions for ${item.instance}`">
          <q-item clickable v-close-popup v-if="item.fields?.length" :disable="Boolean(busy) || loginBusy || !state.writable" @click="choose(item)"><q-item-section>Configure</q-item-section></q-item>
          <q-item clickable v-close-popup :disable="Boolean(busy) || loginBusy || !state.writable" @click="remove(item)"><q-item-section>{{ busy === item.instance && action === 'remove' ? 'Removing…' : 'Remove' }}</q-item-section></q-item>
        </SettingsActionsMenu>
        </div>
      </details>
    </div>
    </div>
  </section>

  <details id="available-models" class="settings-disclosure model-catalog">
    <summary><span class="grow">Model catalog</span><span class="caption dim">{{ store.catalog.models?.length || 0 }} models</span></summary>
    <div class="catalog-body connection-pane">
    <p v-if="catalogLoading" class="caption dim" role="status">Loading model catalog…</p>
    <div v-if="store.catalogError" class="connection-error" role="alert">
      <p>{{ store.catalogError }}</p>
      <p v-if="store.catalogLoaded" class="caption dim">Showing cached models. Last check on this page: {{ checkedAt(catalogAt) }}.</p>
      <button class="btn btn--outline" :disabled="catalogLoading" @click="loadCatalog">Retry model catalog</button>
    </div>
    <p v-if="store.catalogLoaded && !catalogLoading && !store.catalogError && !modelGroups.length" class="caption dim">No models discovered. Connect or test a provider above.</p>
    <template v-for="gateway in modelGroups" :key="gateway.name">
      <p class="caption dim" style="margin-top: 10px">
        via <code class="mono">{{ gateway.name }}</code> · {{ gateway.total }} models
      </p>
      <div v-for="provider in gateway.providers" :key="provider.name" class="line">
        <span class="grow truncate">{{ provider.name }}</span>
        <span v-if="provider.hasDefault" class="chip chip--accent">default</span>
        <span class="caption dim">{{ provider.count }}</span>
      </div>
    </template>
    </div>
  </details>
</template>

<script setup>
import SettingsActionsMenu from './SettingsActionsMenu.vue'
import { computed, nextTick, onMounted, onBeforeUnmount, reactive, ref } from 'vue'
import { checkedAt, modelConnectionState } from '../../connection-state.js'
import { useConnectionDraft } from './connection-draft.js'
import { useConnectionRequests } from './connection-requests.js'
import { account } from '../../auth-session.js'
import { useQuasar } from 'quasar'
import DeclaredField from './DeclaredField.vue'
import CopilotLogin from './CopilotLogin.vue'
import ProviderOAuthLogin from './ProviderOAuthLogin.vue'
import { credentialLabel, draftIsValid, resetDraft } from './fields'
import { actions, store } from '../../store'
import { api, server } from '../../api'

const $q = useQuasar()
const { capture, invalidate } = useConnectionRequests(() => `${server.url}|${account.user?.id}|${account.sessionId}`)
const state = reactive({ integrations: [], available: [], storage_mode: 'unknown', writable: false })
const tests = reactive({})
const draft = reactive({})
const loading = ref(true)
const loadedAt = ref(0), loadError = ref(''), formError = ref('')
const catalogLoading = ref(!store.catalogLoaded), catalogAt = ref(0)
const rowErrors = reactive({})
const adding = ref(false)
const selected = ref(null)
const busy = ref('')
const action = ref('')
const copilotLogin = ref(null)
const providerOAuthLogin = ref(null)
const loginBusy = ref(false)
const providerSearch = ref('')

const filteredAvailable = computed(() => {
  const q = providerSearch.value.trim().toLowerCase()
  if (!q) return state.available
  return state.available.filter((item) =>
    `${item.name} ${item.type} ${item.description}`.toLowerCase().includes(q)
  )
})

const draftValid = computed(() => !loading.value && state.writable && draftIsValid(selected.value?.fields, draft))
const { markClean, discard } = useConnectionDraft(() => JSON.stringify(draft), () => adding.value && Boolean(selected.value), options => $q.dialog(options), () => loginBusy.value, () => Boolean(busy.value) && action.value !== 'test')
const providerStatus = item => modelConnectionState(item, tests[item.instance])

const modelGroups = computed(() => {
  const byGateway = new Map()
  for (const model of store.catalog.models || []) {
    const gateway = model.gateway || 'gateway'
    if (!byGateway.has(gateway)) byGateway.set(gateway, new Map())
    const byProvider = byGateway.get(gateway)
    const provider = model.provider || 'other'
    byProvider.set(provider, [...(byProvider.get(provider) || []), model])
  }
  return [...byGateway].map(([name, byProvider]) => ({
    name,
    total: [...byProvider.values()].reduce((sum, list) => sum + list.length, 0),
    providers: [...byProvider]
      .map(([provider, list]) => ({
        name: provider,
        count: list.length,
        hasDefault: list.some((model) => model.id === store.catalog.default_model)
      }))
      .sort((a, b) => b.count - a.count)
  }))
})

function apply (data) {
  state.integrations = data.integrations || []
  state.available = data.available || []
  state.storage_mode = data.storage_mode || 'unknown'
  state.writable = Boolean(data.writable)
}

async function load () {
  const current = capture('load')
  loading.value = true
  try {
    const data = await api.modelIntegrations()
    if (!current()) return
    apply(data)
    loadedAt.value = Date.now()
    loadError.value = ''
  } catch (error) {
    if (current()) loadError.value = error.message
  } finally {
    if (current()) loading.value = false
  }
}

async function loadCatalog () {
  catalogLoading.value = true
  try { if (await actions.loadCatalog(true)) catalogAt.value = Date.now() }
  finally { catalogLoading.value = false }
}
async function refresh () {
  await Promise.all([load(), loadCatalog()])
}

async function choose (integration) {
  if (!await discard()) return false
  formError.value = ''
  adding.value = true
  selected.value = integration
  resetDraft(draft, integration.fields, integration.config)
  markClean()
  return true
}

async function signIn (integration) {
  if (!await choose(integration)) return
  await nextTick()
  await copilotLogin.value?.start()
}

async function signInOAuth (integration) {
  if (!await choose(integration)) return
  await nextTick()
  await providerOAuthLogin.value?.start()
}

async function connected () {
  delete tests.copilot
  cancelAdd()
  await refresh()
  $q.notify({ type: 'positive', message: 'GitHub Copilot signed in. Use Test to verify model access.' })
}

async function oauthConnected (providerName) {
  cancelAdd()
  await refresh()
  $q.notify({ type: 'positive', message: `${providerName} signed in. Use Test to verify model access.` })
}

function clearDraft () {
  selected.value = null
  resetDraft(draft, [])
  formError.value = ''
  markClean()
}

function cancelAdd () {
  adding.value = false
  providerSearch.value = ''
  clearDraft()
}

async function requestCancel () {
  if (loginBusy.value || await discard()) cancelAdd()
}
async function back () {
  if (loginBusy.value) return cancelAdd()
  if (!await discard()) return
  if (selected.value?.configured) cancelAdd()
  else clearDraft()
}

async function toggleAdd () {
  if (adding.value) return requestCancel()
  clearDraft()
  adding.value = true
}

async function save () {
  const integration = selected.value
  if (!integration || busy.value || loginBusy.value || !draftValid.value) return
  const current = capture('mutation')
  formError.value = ''
  busy.value = integration.instance || integration.type
  action.value = 'save'
  try {
    const data = await api.addModelIntegration(busy.value, { ...draft })
    if (!current()) return
    invalidate('load'); loading.value = false
    apply(data)
    delete tests[busy.value]
    delete rowErrors[busy.value]
    loadedAt.value = Date.now()
    loadError.value = ''
    cancelAdd()
    loadCatalog()
    if (!current()) return
    const verb = integration.configured ? 'updated' : 'added'
    $q.notify({ type: 'positive', message: `${integration.name} ${verb}` })
  } catch (error) {
    if (current()) formError.value = error.message
  } finally {
    busy.value = ''
    action.value = ''
  }
}

function remove (integration) {
  $q.dialog({
    title: `Remove ${integration.name}`,
    message: 'Its models will disappear from the pickers. Existing chats keep their selection, but chats relying on this provider may need another model or a restored connection.',
    cancel: true
  }).onOk(async () => {
    if (loading.value || busy.value || !state.writable) return
    const current = capture('mutation')
    delete rowErrors[integration.instance]
    busy.value = integration.instance
    action.value = 'remove'
    try {
      const data = await api.removeModelIntegration(integration.instance)
      if (!current()) return
      invalidate('load'); loading.value = false
      apply(data)
      delete tests[integration.instance]
      if (selected.value?.instance === integration.instance) cancelAdd()
      loadCatalog()
      if (!current()) return
      $q.notify({ type: 'positive', message: `${integration.name} removed` })
    } catch (error) {
      if (current()) rowErrors[integration.instance] = error.message
    } finally {
      busy.value = ''
      action.value = ''
    }
  })
}

async function test (integration) {
  if (busy.value || loginBusy.value) return
  const current = capture('mutation')
  busy.value = integration.instance
  action.value = 'test'
  try {
    const result = await api.testModelIntegration(integration.instance)
    if (!current()) return
    tests[integration.instance] = { ...result, checkedAt: Date.now() }
    if (result.ok) refresh()
  } catch (error) {
    if (current()) tests[integration.instance] = { ok: false, message: error.message, checkedAt: Date.now() }
  } finally {
    busy.value = ''
    action.value = ''
  }
}

onMounted(() => { load(); if (!store.catalogLoaded) loadCatalog() })
onBeforeUnmount(clearDraft)
</script>

<style scoped>
.connection-pane .row { flex-wrap: wrap; }
.connection-pane :deep(.btn) { min-height: 44px; max-width: 100%; white-space: normal; }
.connection-pane .integration-card > .row > strong { flex: 1 1 160px; min-width: 0; overflow-wrap: anywhere; }
.integration-head { align-items: center; gap: 8px; margin-bottom: 16px; }
.provider-heading { flex: 1 1 240px; }
.provider-heading h2 { font-size: 22px; line-height: 1.2; margin: 0 0 5px; }
.provider-heading p { margin: 0; }
.integration-card { border-radius: 0; border: 0; border-top: 1px solid var(--border); background: transparent; margin: 0; padding: 14px 0 4px; }
.integration-details { overflow-wrap: anywhere; }
.integration-details .integration-actions { margin-bottom: 12px; }
.connection-pane .line { flex-wrap: wrap; overflow-wrap: anywhere; }
.connection-pane .integration-details summary { min-height: 44px; cursor: pointer; padding-block: 12px; box-sizing: border-box; }
.connection-error { color: var(--warning); margin-block: 12px; overflow-wrap: anywhere; }
.connection-secondary { display: flex; flex-wrap: wrap; gap: 8px; margin-inline-start: auto; }
.provider-search { width: 100%; margin-bottom: 10px; }
@media (max-width: 480px) {
  .connection-secondary { width: 100%; margin-inline-start: 0; }
  .integration-actions > .btn, .connection-secondary > .btn { flex: 1 1 auto; }
}

.connections-heading { display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; }
.connections-heading small { color:var(--text-muted); margin-inline-start:8px; }
.provider-list { border:1px solid var(--border); border-radius:var(--radius-md); background:var(--surface-panel); }
.provider-columns,.provider-row { display:grid; grid-template-columns:minmax(0,2fr) minmax(0,1.25fr) minmax(0,.8fr) minmax(0,1fr); align-items:center; gap:12px; }
.provider-columns { padding:12px 64px 12px 16px; background:var(--surface-hover); border-radius:var(--radius-md) var(--radius-md) 0 0; }
.integration-card { position:relative; padding:12px 64px 12px 16px; min-height:72px; }
.provider-identity { display:flex; align-items:center; gap:12px; overflow-wrap:anywhere; }
.provider-mark { display:grid; place-items:center; flex:0 0 38px; height:38px; border-radius:8px; background:var(--accent-soft); color:var(--accent); font-weight:700; }
.provider-status { justify-self:start; white-space:normal; }
.integration-details summary { position:absolute; top:10px; right:10px; width:44px; text-align:center; list-style:none; font-weight:700; }
.integration-details summary::-webkit-details-marker { display:none; }
.integration-details[open] { border-top:1px solid var(--border); margin-top:10px; padding-top:8px; }
.provider-heading h2 { font-size:clamp(1.75rem,4vw,2.4rem); }
@container (max-width: 640px) {
  .provider-columns { display:none; }
  .provider-row { grid-template-columns:minmax(0,1fr) auto; gap:8px; }
  .provider-identity { grid-column:1/-1; }
  .provider-signin { grid-column:2; grid-row:2; }
  .provider-row:has(.provider-signin) .provider-count { grid-row:3; }
  .integration-head > button { width:100%; }
  .integration-card:first-of-type { border-top:0; }
}
.connection-pane { container-type:inline-size; }
</style>
