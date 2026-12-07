<template>
  <section id="model-integrations" class="setting connection-pane" aria-label="Model integrations">
    <SettingsPageHeader title="Model providers" description="Connect providers to make their models available in chat.">
      <template #actions><button type="button" class="btn btn--primary" :disabled="!state.writable || !state.available.length || loginBusy || Boolean(busy)" aria-haspopup="dialog" @click="openPicker">
        <span class="material-icons" aria-hidden="true">add</span>Add provider
      </button></template>
    </SettingsPageHeader>
    <p v-if="loading" class="caption dim" role="status">Loading model integrations…</p>
    <div v-if="loadError" class="connection-error" role="alert">
      <p>{{ loadError }}</p>
      <p v-if="loadedAt" class="caption dim">Showing cached integrations. Last check: {{ checkedAt(loadedAt) }}.</p>
      <button class="btn btn--outline" :disabled="loading || Boolean(busy) || loginBusy" @click="load">Retry loading integrations</button>
    </div>
    <p v-if="loadedAt && !state.writable" class="caption dim">Integrations are managed by gateway configuration and cannot be changed here.</p>

    <!-- Dismiss through our draft and in-flight write guards, not Quasar's automatic close. -->
    <q-dialog :model-value="adding" :aria-labelledby="dialogTitleId" persistent no-shake
      @keyup.esc.stop="!$event.isComposing && requestCancel()" @hide="restoreFocus">
      <div class="provider-dialog" :class="{ 'provider-dialog--picker': !selected }">
        <header class="provider-dialog__head">
          <button v-if="selected && fromPicker" type="button" class="btn btn--icon" aria-label="Back to providers"
            :disabled="Boolean(busy)" @click="back">
            <span class="material-icons" aria-hidden="true">arrow_back</span>
          </button>
          <div class="provider-dialog__intro">
            <h2 :id="dialogTitleId" ref="dialogTitle" tabindex="-1" :data-autofocus="selected ? '' : undefined">
              {{ selected ? `${selected.configured ? 'Configure' : 'Add'} ${selected.name}` : 'Add provider' }}
            </h2>
            <p class="caption dim">{{ selected?.description || 'Choose a provider to connect.' }}</p>
          </div>
          <button type="button" class="btn btn--icon" aria-label="Close provider dialog" :disabled="Boolean(busy)" @click="requestCancel">
            <span class="material-icons" aria-hidden="true">close</span>
          </button>
        </header>

        <template v-if="!selected">
          <div class="provider-dialog__search">
            <span class="material-icons" aria-hidden="true">search</span>
            <input ref="searchInput" v-model="providerSearch" type="search" data-autofocus autocomplete="off" spellcheck="false"
              placeholder="Search providers" aria-label="Search available providers" @keydown="onSearchKey" />
          </div>
          <div ref="results" class="provider-dialog__scroll provider-picker" @keydown="onResultKey">
            <span class="sr-only" role="status">{{ resultCount }} {{ resultCount === 1 ? 'provider' : 'providers' }} available</span>
            <template v-for="group in providerGroups" :key="group.label">
              <h3 class="provider-picker__label">{{ group.label }}</h3>
              <ul class="provider-picker__list" role="list" :aria-label="group.label">
                <li v-for="integration in group.items" :key="integration.type">
                  <button type="button" class="provider-picker__row" :data-provider="integration.type" @click="choose(integration)">
                    <span class="provider-picker__mark" :class="{ 'provider-picker__mark--recommended': recommendations.has(integration.type) }" aria-hidden="true">
                      {{ providerMark(integration) }}
                    </span>
                    <strong>{{ integration.name }}</strong>
                    <span class="provider-picker__description">{{ integration.description }}</span>
                    <span class="provider-picker__auth">{{ pickerAuth(integration) }}</span>
                    <span class="material-icons provider-picker__next" aria-hidden="true">chevron_right</span>
                  </button>
                </li>
              </ul>
            </template>
            <div v-if="!resultCount" class="provider-picker__empty">
              <strong>{{ searching ? 'No matching providers' : 'No providers available to add' }}</strong>
              <p class="caption dim">{{ searching ? 'Try another provider name, model, or sign-in method.' : 'You can manage existing providers in Connections.' }}</p>
              <button v-if="searching" type="button" class="btn btn--outline btn--sm" @click="clearSearch">Clear search</button>
            </div>
          </div>
        </template>

        <div v-else :key="selected.instance || selected.type" class="integration-add">
          <div class="provider-dialog__scroll provider-dialog__setup">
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
            <p v-else-if="selected.oauth?.supported && hasApiKey(selected)" class="caption dim">
              Alternatively, configure an API key manually below.
            </p>
            <DeclaredField
              v-for="field in selected.fields" :key="field.key" v-model="draft[field.key]"
              :field="field" :credential="selected.credential"
              :disabled="Boolean(busy) || loginBusy || (selected.configured && field.key === 'slug')"
            />
            <p v-if="selected.fields?.length" class="caption dim">
              Credentials stay on agentgateway and are never returned to this page.
            </p>
            <p v-if="formError" class="connection-error" role="alert">{{ formError }}</p>
            <p v-if="busy && action === 'save'" class="caption" role="status">Saving {{ selected.name }} configuration to agentgateway…</p>
          </div>
          <footer class="provider-dialog__actions">
            <button type="button" class="btn btn--sm" :disabled="Boolean(busy)" @click="requestCancel">Cancel</button>
            <button
              v-if="selected.fields?.length || !selected.oauth?.supported"
              type="button" class="btn btn--sm btn--primary" :disabled="Boolean(busy) || loginBusy || !draftValid" @click="save"
            >
              {{ busy ? 'Saving…' : selected.configured ? 'Save configuration' : 'Add integration' }}
            </button>
          </footer>
        </div>
      </div>
    </q-dialog>

    <p v-if="loadedAt && !loadError && !state.integrations.length && !loading" class="caption dim integration-empty">
      No model integration is configured.
    </p>
    <div class="connections-heading"><div><h2 ref="connectionsHeading" class="setting__group-title" tabindex="-1">Connections <small>{{ state.integrations.length }}</small></h2><p v-if="loadedAt && !loadError" class="caption dim">Last discovery check: {{ checkedAt(loadedAt) }}</p></div>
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
        <div class="provider-actions">
          <button v-if="oauthAvailable(item) && providerNeedsSignIn(item)" class="btn btn--outline btn--sm provider-signin" :disabled="Boolean(busy) || loginBusy || !state.writable" @click="startProviderSignIn(item)">{{ item.type === 'copilot' ? 'Sign in with GitHub' : 'Sign in' }}</button>
          <SettingsActionsMenu :label="`Actions for ${item.name}`">
            <q-item v-close-popup clickable :disable="Boolean(busy) || loginBusy" @click="test(item)"><q-item-section>{{ tests[item.instance]?.ok === false ? 'Retry test' : 'Test' }}</q-item-section></q-item>
            <q-item v-if="item.fields?.length" v-close-popup clickable :disable="Boolean(busy) || loginBusy || !state.writable" @click="choose(item)"><q-item-section>Configure</q-item-section></q-item>
            <q-item v-if="oauthAvailable(item)" v-close-popup clickable :disable="Boolean(busy) || loginBusy || !state.writable" @click="startProviderSignIn(item)"><q-item-section>{{ item.type === 'copilot' ? 'Sign in with GitHub' : 'Sign in' }}</q-item-section></q-item>
            <q-item v-close-popup clickable class="settings-action--danger" :disable="Boolean(busy) || loginBusy || !state.writable" @click="remove(item)"><q-item-section>Remove</q-item-section></q-item>
          </SettingsActionsMenu>
        </div>
      </div>
      <p v-if="item.discovery?.ok === false" class="caption integration-warning" role="alert">{{ item.discovery.message || 'Discovery failed. Test access or configure this provider.' }}</p>
      <p v-if="rowErrors[item.instance]" class="connection-error" role="alert">{{ rowErrors[item.instance] }} Open actions to retry.</p>
      <div v-if="tests[item.instance]" class="line" :role="tests[item.instance].ok ? 'status' : 'alert'">
        <span class="dot" :class="tests[item.instance].ok ? 'dot--ok' : 'dot--bad'" />
        <span class="caption grow">{{ tests[item.instance].message }}</span>
        <span class="caption dim">Last test: {{ checkedAt(tests[item.instance].checkedAt) }}</span>
        <span v-if="tests[item.instance].status" class="caption dim">
          HTTP {{ tests[item.instance].status }}
        </span>
      </div>
      <p v-if="busy === item.instance && action === 'test'" class="caption muted" role="status">Testing {{ item.name }}…</p>
    </div>
    </div>
  </section>

  <SettingsDisclosure id="available-models" class="model-catalog" title="Model catalog" :meta="`${store.catalog.models?.length || 0} models`">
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
  </SettingsDisclosure>
</template>

<script setup>
import SettingsActionsMenu from './SettingsActionsMenu.vue'
import SettingsDisclosure from './SettingsDisclosure.vue'
import SettingsPageHeader from './SettingsPageHeader.vue'
import { computed, nextTick, onMounted, onBeforeUnmount, reactive, ref, useId, watch } from 'vue'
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
const fromPicker = ref(false)
const searchInput = ref(null), results = ref(null), dialogTitle = ref(null), connectionsHeading = ref(null)
const dialogTitleId = `provider-dialog-${useId()}`
let discardPending = false

// Use gateway IDs to prioritize only the providers this installation can add.
const recommendations = new Map([
  ['copilot', 'GH'], ['openrouter', 'OR'], ['openai-codex', 'OA'], ['vercel-ai-gateway', 'V']
])
const providerMark = item => recommendations.get(item.type) || item.name.slice(0, 1).toUpperCase()
const oauthAvailable = item => item.oauth?.supported || item.type === 'copilot'
const hasApiKey = item => item.fields?.some(field => field.key === 'api_key')
function pickerAuth (item) {
  if (item.type === 'copilot') return 'GitHub sign-in'
  if (item.oauth?.supported) return hasApiKey(item) ? 'Sign in / API key' : 'Sign in'
  return hasApiKey(item) ? 'API key' : 'Gateway setup'
}
const words = text => text.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []
const searching = computed(() => Boolean(providerSearch.value.trim()))
const providerGroups = computed(() => {
  const available = state.available
  const recommended = [...recommendations.keys()].flatMap(type => available.find(item => item.type === type) || [])
  const others = available.filter(item => !recommendations.has(item.type)).sort((a, b) => a.name.localeCompare(b.name))
  if (searching.value) {
    const terms = words(providerSearch.value)
    if (!terms.length) return []
    const query = terms.join(' ')
    const matches = text => terms.every(term => text.includes(term))
    const exact = [], partial = [], related = []
    for (const item of [...recommended, ...others]) {
      const name = words(item.name).join(' '), id = words(item.type).join(' ')
      const identity = `${name} ${id}`
      if (query === name || query === id) exact.push(item)
      else if (matches(identity)) partial.push(item)
      else {
        const details = words([item.description, pickerAuth(item), oauthAvailable(item) ? 'OAuth' : '', item.oauth?.name,
          ...(item.fields || []).map(field => field.label)].join(' ')).join(' ')
        if (matches(`${identity} ${details}`)) related.push(item)
      }
    }
    const items = [...exact, ...partial, ...related]
    return items.length ? [{ label: 'Search results', items }] : []
  }
  return [
    { label: 'Recommended', items: recommended },
    { label: recommended.length ? 'Other providers' : 'Available providers', items: others },
  ].filter(group => group.items.length)
})
const resultCount = computed(() => providerGroups.value.reduce((sum, group) => sum + group.items.length, 0))
watch(providerSearch, () => { if (results.value) results.value.scrollTop = 0 })

function clearSearch () {
  providerSearch.value = ''
  searchInput.value?.focus()
}

const resultButtons = () => [...(results.value?.querySelectorAll('button[data-provider]') || [])]
function onSearchKey (event) {
  if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey || !['ArrowDown', 'ArrowUp', 'Enter'].includes(event.key)) return
  const buttons = resultButtons()
  if (!buttons.length || (event.key === 'Enter' && !searching.value)) return
  event.preventDefault()
  if (event.key === 'Enter') buttons[0].click()
  else (event.key === 'ArrowUp' ? buttons.at(-1) : buttons[0]).focus()
}

function onResultKey (event) {
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return
  const buttons = resultButtons()
  const index = buttons.indexOf(event.target)
  if (index < 0) return
  event.preventDefault()
  if (event.key === 'ArrowUp' && index === 0) searchInput.value?.focus()
  else if (event.key === 'Home') buttons[0].focus()
  else if (event.key === 'End') buttons.at(-1).focus()
  else buttons[index + (event.key === 'ArrowDown' ? 1 : -1)]?.focus()
}

function restoreFocus () {
  // Quasar normally restores the opener. It may now be disabled or gone.
  if (document.activeElement === document.body) connectionsHeading.value?.focus({ preventScroll: true })
}

const draftValid = computed(() => !loading.value && state.writable && draftIsValid(selected.value?.fields, draft))
const { markClean, discard } = useConnectionDraft(() => JSON.stringify(draft), () => adding.value && Boolean(selected.value), options => $q.dialog(options), () => loginBusy.value, () => Boolean(busy.value) && action.value !== 'test')
const startProviderSignIn = item => item.type === 'copilot' ? signIn(item) : signInOAuth(item)
const providerNeedsSignIn = item => !item.oauth?.connected && (!['oauth', 'stored', 'environment'].includes(item.credential?.mode) || [401, 403].includes(item.discovery?.status))
const providerStatus = item => oauthAvailable(item) && providerNeedsSignIn(item) && !tests[item.instance] ? { label: 'Sign-in required', tone: 'warning' } : modelConnectionState(item, tests[item.instance])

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
  if (busy.value || loginBusy.value || !state.writable || !await mayDiscard()) return false
  const wasOpen = adding.value
  formError.value = ''
  selected.value = integration
  resetDraft(draft, integration.fields, integration.config)
  markClean()
  adding.value = true
  if (wasOpen) {
    await nextTick()
    dialogTitle.value?.focus()
  }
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
  loginBusy.value = false
  resetDraft(draft, [])
  formError.value = ''
  markClean()
}

function cancelAdd () {
  adding.value = false
  fromPicker.value = false
  providerSearch.value = ''
  clearDraft()
}

async function mayDiscard () {
  if (busy.value || discardPending) return false
  if (loginBusy.value) return true // Unmounting the sign-in flow cancels it.
  discardPending = true
  try { return await discard() }
  finally { discardPending = false }
}

async function requestCancel () {
  if (await mayDiscard()) cancelAdd()
}

async function back () {
  const type = selected.value?.type
  if (!await mayDiscard()) return
  clearDraft()
  await nextTick()
  const row = resultButtons().find(button => button.dataset.provider === type)
  if (row) row.focus()
  else searchInput.value?.focus()
}

function openPicker () {
  clearDraft()
  fromPicker.value = true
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
.connection-pane .row, .connection-pane .line { flex-wrap: wrap; }
.connection-error { color: var(--danger); margin-block: var(--space-3); }

.provider-dialog {
  --provider-gutter: var(--space-5);
  display: flex;
  flex-direction: column;
  width: 34rem;
  min-width: 0;
  background: var(--surface-overlay);
  color: var(--text);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  overflow: hidden;
  overflow-wrap: anywhere;
}
.provider-dialog--picker { height: 29rem; }
.provider-dialog__head {
  display: flex;
  align-items: flex-start;
  gap: var(--space-2);
  padding: var(--space-4) var(--provider-gutter) var(--space-3);
}
.provider-dialog__intro { min-width: 0; flex: 1; align-self: center; }
.provider-dialog__intro h2 { margin: 0; font-size: 1.05rem; font-weight: 650; line-height: 1.3; }
.provider-dialog__intro h2:focus { outline: none; } /* Programmatic focus announces the setup step. */
.provider-dialog__intro p { margin: var(--space-1) 0 0; }
.provider-dialog__head .btn { flex: 0 0 44px; width: 44px; height: 44px; padding: 0; }
.provider-dialog__search {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-shrink: 0;
  margin: 0 var(--provider-gutter) var(--space-3);
  padding-inline: var(--space-3);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  background: var(--surface-input);
  color: var(--text-muted);
}
.provider-dialog__search:focus-within { outline: 2px solid var(--accent); outline-offset: -1px; }
.provider-dialog__search input {
  flex: 1;
  width: 100%;
  min-width: 0;
  min-height: 44px;
  padding: 0;
  border: 0;
  outline: 0;
  background: transparent;
  color: var(--text);
  font: inherit;
  font-size: max(.8rem, 16px);
}
.provider-dialog__search input::placeholder { color: var(--text-muted); }
.provider-dialog__scroll { min-height: 0; overflow: auto; overscroll-behavior: contain; scrollbar-gutter: stable; }
.provider-picker { flex: 1; border-top: 1px solid var(--border); padding: 0 var(--provider-gutter) var(--space-3); }
.provider-picker__label { color: var(--text-muted); font-weight: 650; font-size: .72rem; line-height: 1.4; margin: var(--space-3) 0 var(--space-2); }
.provider-picker__list { list-style: none; padding: 0; margin: 0; }
.provider-picker__list + .provider-picker__label { border-top: 1px solid var(--border); padding-top: var(--space-3); }
.provider-picker__row {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto auto;
  grid-template-areas: 'mark name auth next' 'mark description description next';
  align-items: center;
  gap: 2px var(--space-2);
  width: 100%;
  min-height: 58px;
  padding: var(--space-2);
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: start;
  cursor: pointer;
  scroll-margin-block: var(--space-2);
}
.provider-picker__row:is(:hover, :focus-visible) { background: var(--surface-hover); }
.provider-picker__row:focus-visible { outline-offset: -2px; }
.provider-picker__row strong { grid-area: name; font-size: .8rem; font-weight: 650; line-height: 1.3; }
.provider-picker__mark {
  grid-area: mark;
  display: grid;
  place-items: center;
  width: 1.85rem;
  height: 1.85rem;
  border-radius: var(--radius-sm);
  background: var(--surface-raised);
  color: var(--text-muted);
  font-size: .65rem;
  font-weight: 650;
}
.provider-picker__mark--recommended { background: var(--accent-soft); color: var(--accent); }
.provider-picker__description { grid-area: description; font-size: .69rem; line-height: 1.45; color: var(--text-muted); }
.provider-picker__auth {
  grid-area: auth;
  justify-self: end;
  border: 1px solid var(--border);
  border-radius: var(--radius-xs);
  padding: .08rem .3rem;
  color: var(--text-muted);
  font-size: .64rem;
  font-weight: 550;
  line-height: 1.4;
}
.provider-picker__next { grid-area: next; font-size: 1rem; color: var(--text-muted); }
.provider-picker__empty { padding: var(--space-5) 0; }
.provider-picker__empty p { margin: var(--space-1) 0 var(--space-3); }
.provider-dialog .integration-add { display: flex; flex-direction: column; min-height: 0; padding: 0; margin: 0; border: 0; border-radius: 0; background: transparent; }
.provider-dialog :deep(.btn) { min-height: 44px; max-width: 100%; white-space: normal; }
.provider-dialog__setup { border-top: 1px solid var(--border); padding: var(--space-3) var(--provider-gutter); }
.provider-dialog__setup > p { margin-top: var(--space-3); }
.provider-dialog__setup :deep(.input) { min-width: 0; max-width: 100%; }
.provider-dialog__actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: var(--space-2); padding: var(--space-3) var(--provider-gutter); border-top: 1px solid var(--border); }
@media (max-width: 440px) {
  .provider-dialog { --provider-gutter: var(--space-2); }
  .provider-picker__row { grid-template-columns: auto minmax(0, 1fr); grid-template-areas: 'mark name' 'mark description' 'mark auth'; }
  .provider-picker__auth { justify-self: start; margin-top: 2px; }
  .provider-picker__next { display: none; }
  .provider-dialog__head { gap: var(--space-1); }
  .provider-dialog__setup :deep(.input) { font-size: max(.8rem, 16px); }
}
.connections-heading { display: flex; align-items: center; justify-content: space-between; gap: var(--space-2); flex-wrap: wrap; padding-block: var(--space-3); border-top: 1px solid var(--border); }
.connections-heading p { margin-top: var(--space-1); }
.connections-heading small { color: var(--text-muted); padding: .2em .45em; background: var(--surface-raised); border-radius: var(--radius-xs); }
.provider-row, .provider-columns { display: grid; grid-template-columns: minmax(0, 2fr) minmax(0, 1.2fr) minmax(0, .7fr) minmax(44px, 1.7fr); align-items: center; gap: var(--space-2); }
.provider-columns { border-top: 1px solid var(--border); padding-block: var(--space-2); }
.integration-card { position: relative; margin: 0; padding: var(--space-3) 0; }
.provider-identity { display: flex; align-items: center; gap: var(--space-3); }
.provider-mark { display: grid; place-items: center; flex: 0 0 1.9rem; width: 1.9rem; height: 1.9rem; border-radius: var(--radius-sm); background: var(--accent-soft); color: var(--accent); font-weight: 650; }
.provider-status { justify-self: start; white-space: normal; }
.provider-actions { display: flex; flex-wrap: wrap; align-items: center; justify-content: end; gap: var(--space-1); }
.provider-signin { white-space: normal; }
@container settings-content (width < 36rem) {
  .provider-columns { display: none; }
  .provider-row { grid-template-columns: minmax(0, 1fr); padding-inline: calc(1.9rem + var(--space-2)) 46px; gap: var(--space-1); }
  .provider-mark { position: absolute; inset-inline-start: 0; inset-block-start: var(--space-3); }
  .provider-identity { display: block; }
  .provider-count { grid-row: 2; }
  .provider-actions { justify-content: start; }
  .provider-actions :deep(.settings-actions-trigger) { position: absolute; inset-inline-end: 0; inset-block-start: var(--space-2); }
}
</style>
