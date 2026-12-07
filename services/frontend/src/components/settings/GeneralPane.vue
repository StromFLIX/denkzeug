<template>
  <h2 class="settings__title">Chat defaults</h2>
  <p class="settings__intro">Set the shared starting point. Each device can choose whether to follow it or reuse its last chat settings.</p>
  <p v-if="loadError" class="settings-state settings-state--error" role="alert">{{ loadError }} <button class="btn btn--sm" :disabled="loading" @click="load">Retry defaults</button></p>
  <p v-if="loading" class="caption muted" role="status">{{ loaded ? 'Refreshing shared defaults…' : 'Loading chat defaults…' }}</p>

  <section id="new-chat-default-preference" class="general-device" :class="{ 'general-device--last': useLast }">
    <div class="grow"><h3>{{ useLast ? 'This device reuses the last chat settings' : 'This device uses configured defaults' }}</h3>
      <p class="caption muted">{{ useLast ? 'Changing shared defaults may not change your next chat. Choosing an agent explicitly still uses that agent.' : 'New chats use your configured starting point unless you choose an agent explicitly.' }}</p>
      <p class="caption muted">This preference saves automatically on this device only.</p>
    </div>
    <button class="btn btn--outline" type="button" @click="setPreference('newChatSettings', useLast ? 'defaults' : 'last')">{{ useLast ? 'Use configured defaults' : 'Reuse last chat settings' }}</button>
    <p v-if="preferenceError" class="caption field-hint--bad" role="alert">{{ preferenceError }}</p>
  </section>

  <section v-if="loaded && store.catalogLoaded" class="general-preview" aria-label="Starting configuration preview">
    <h3>{{ useLast && remembered ? 'Your next chat: remembered settings' : dirty ? 'Configured starting point (unsaved preview)' : 'Your next chat: configured defaults' }}</h3>
    <p>{{ previewAgent }} · {{ modelLabel(preview.model) }} · {{ previewReasoning }} · {{ toolLabel(preview.tools) }} · {{ projectLabel(preview.project_ids || []) }}</p>
    <p v-if="useLast && !remembered" class="caption muted">No remembered configuration yet. Configured defaults are used until you start a chat.</p>
    <p v-if="dirty && !(useLast && remembered)" class="caption muted">Save shared changes before this preview affects new chats.</p>
  </section>
  <p v-else-if="loaded" class="caption muted" :role="store.catalogError ? 'alert' : 'status'">{{ store.catalogError || 'Loading model and agent choices…' }} <button v-if="store.catalogError" class="btn btn--sm" @click="actions.loadCatalog(true)">Retry choices</button></p>

  <form aria-label="Chat default configuration" @submit.prevent="saveSettings">
    <section id="default-chat-agent" class="setting general-starting-agent">
      <label for="general-starting-agent" class="setting__label">Default agent</label>
      <div class="row">
        <button id="general-starting-agent" type="button" class="field field--button grow" :disabled="saving || !loaded || !store.catalogLoaded">
          <span class="grow truncate">{{ selectedAgent?.name || 'Global defaults' }}</span><span class="material-icons" aria-hidden="true">expand_more</span>
          <AgentPicker v-model="form.default_agent_id" />
        </button>
        <RouterLink class="btn btn--outline" to="/settings/agents#agent-profiles">Manage agents</RouterLink>
      </div>
    </section>
    <div class="general-baseline"><h3 class="setting__label">Global defaults</h3><span class="caption muted">Agents follow these unless they have an override.</span></div>
    <AgentConfigFields v-model="config" :defaults="configDefaults" prefix="default" global :disabled="saving || !loaded || !store.catalogLoaded" />

    <details id="subagent-limits" class="settings-disclosure general-advanced">
      <summary>Agent delegation limits <span class="caption dim">Workspace-wide</span></summary>
      <div class="general-detail">
        <p class="caption muted">Allow subagents in each saved agent. Zero disables calls. Lower limits apply immediately; increases apply to new trees.</p>
        <div class="general-limits">
          <div><label for="subagent-depth">Maximum depth</label><input id="subagent-depth" v-model.number="form.subagent_max_depth" class="field" type="number" min="0" max="10" required :disabled="saving || !loaded" /></div>
          <div><label for="subagent-width">Maximum children per turn</label><input id="subagent-width" v-model.number="form.subagent_max_width" class="field" type="number" min="0" max="100" required :disabled="saving || !loaded" /></div>
          <div><label for="subagent-parallel">Maximum parallel calls per tree</label><input id="subagent-parallel" v-model.number="form.subagent_max_parallel" class="field" type="number" min="0" max="100" required :disabled="saving || !loaded" /></div>
        </div>
        <details class="integration-details"><summary>How delegation limits work</summary>
          <p class="caption dim">Root depth is 0; width counts all child calls per turn, including continuations. Parallelism counts unfinished subagent calls across one tree, including waiting parents (not the root). At capacity, new calls fail instead of queueing.</p>
        </details>
      </div>
    </details>

    <details id="history" class="settings-disclosure general-history">
      <summary><span class="material-icons" aria-hidden="true">history</span><span class="grow">Conversation memory</span><span class="caption dim">Native Pi session</span></summary>
      <div class="general-detail">
        <p class="caption muted">Chats resume their native Pi session, including tool commands, results and extension session entries. Expanding or collapsing the timeline does not affect the agent's context.</p>
        <p class="caption dim">Pi automatically summarizes older context when needed; the original session remains available to the agent through read-only history retrieval. Send <code>/compact</code> to compact manually. Original attachments persist; other scratch files do not.</p>
        <p class="caption dim">Existing chats import their stored timeline once. Original tool output may already be truncated, and earlier compaction summaries cannot be recovered.</p>
      </div>
    </details>

    <div class="settings__save settings-savebar">
      <p v-if="saveError" class="caption field-hint--bad" role="alert">{{ saveError }}</p>
      <p v-if="notice" class="caption" role="status">{{ notice }}</p>
      <div class="row"><span class="caption muted grow" role="status">{{ saving ? 'Saving shared defaults…' : dirty ? 'Unsaved shared changes' : 'Shared defaults unchanged' }}</span>
        <button class="btn" type="button" :disabled="saving || !loaded" @click="resetSettings">Restore defaults</button>
        <button class="btn btn--primary" type="submit" :disabled="saving || !loaded || !dirty">{{ saving ? 'Saving…' : 'Save changes' }}</button>
      </div>
    </div>
  </form>
</template>
<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import AgentConfigFields from './AgentConfigFields.vue'
import AgentPicker from '../AgentPicker.vue'
import { DEFAULT_CONFIG_KEYS as CONFIG_KEYS, globalChatConfig, resolveAgentConfig, toolLabel, projectLabel } from '../../agent-config'
import { actions, chatSettings, store } from '../../store'
import { preferences, preferenceError, setPreference } from '../../preferences'
import { settingsSnapshot } from '../../settings-edit'
import { useSettingsLeaveGuard } from '../../settings-leave-guard'
import { tierLabelForId } from '../../model-tiers'
import { defaultReasoningLabel, effortLabel } from '../../reasoning'
import { api } from '../../api'

const $q = useQuasar()
const saving = ref(false), loading = ref(true), loaded = ref(false), loadError = ref(''), saveError = ref(''), notice = ref('')
const form = reactive({ default_agent_id: null, subagent_max_depth: 3, subagent_max_width: 5, subagent_max_parallel: 4 })
const config = ref(globalChatConfig(store.catalog)), configDefaults = ref(globalChatConfig(store.catalog)), baseline = ref({}), factoryForm = ref({})
const payload = () => ({ ...form, ...Object.fromEntries(CONFIG_KEYS.map(key => [`default_${key}`, config.value[key]])) })
const dirty = computed(() => loaded.value && settingsSnapshot(payload()) !== settingsSnapshot(baseline.value))
useSettingsLeaveGuard(dirty, 'Discard unsaved shared chat defaults and leave this page?', saving)
watch(dirty, value => { if (value) notice.value = '' })
const useLast = computed(() => preferences.newChatSettings === 'last')
const remembered = ref(chatSettings.load())
const selectedAgent = computed(() => store.catalog.agents?.find(agent => agent.id === form.default_agent_id))
const configured = computed(() => resolveAgentConfig(selectedAgent.value?.config || {}, config.value))
const preview = computed(() => useLast.value && remembered.value ? remembered.value : configured.value)
const previewReasoning = computed(() => preview.value.reasoning_effort
  ? `${effortLabel(preview.value.reasoning_effort)} reasoning`
  : defaultReasoningLabel(store.catalog.model_tiers?.find(tier => tier.id === preview.value.model)))
const previewAgent = computed(() => useLast.value && remembered.value ? store.catalog.agents?.find(agent => agent.id === remembered.value.agent_id)?.name || 'Last chat configuration' : selectedAgent.value?.name || 'Global defaults')
function modelLabel (id) { return tierLabelForId(id, store.catalog.model_tiers) || store.catalog.models?.find(model => model.id === id)?.name || id || 'No model' }
function apply (data) {
  for (const key of Object.keys(form)) if (Object.hasOwn(data.settings || {}, key)) form[key] = data.settings[key]
  config.value = globalChatConfig(data.settings || {})
  configDefaults.value = globalChatConfig(data.defaults || {})
  factoryForm.value = Object.fromEntries(Object.keys(form).map(key => [key, data.defaults?.[key] ?? (key === 'default_agent_id' ? null : form[key])]))
  baseline.value = JSON.parse(JSON.stringify(payload()))
}
let disposed = false, generation = 0
async function persist (changes) {
  if (saving.value) return
  saving.value = true; saveError.value = ''; notice.value = ''
  try {
    const saved = await api.saveSettings(changes)
    if (disposed) return
    apply(saved)
    actions.applyAgentSettings(saved.settings)
    $q.notify({ type: 'positive', message: 'Saved' })
    notice.value = 'Shared defaults saved. Device preferences and existing chat configurations are unchanged. Delegation limits apply as described above.'
    actions.loadCatalog(true).then(refreshed => {
      if (!refreshed && store.catalogError && !disposed && !dirty.value) notice.value = 'Shared defaults saved. Choices could not refresh; the saved values are retained.'
    })
  } catch (error) { if (!disposed) saveError.value = error.message }
  finally { if (!disposed) saving.value = false }
}
function saveSettings () {
  if (!loaded.value || !dirty.value) return
  const changes = Object.fromEntries(Object.entries(payload()).filter(([key, value]) => settingsSnapshot(value) !== settingsSnapshot(baseline.value[key])))
  return persist(changes)
}
function resetSettings () {
  if (dirty.value && !window.confirm('Replace this unsaved draft with the original defaults?')) return
  Object.assign(form, factoryForm.value); config.value = { ...configDefaults.value }
  notice.value = 'Original defaults restored in this draft. Save changes to apply them.'
}
async function load () {
  if (loaded.value && dirty.value && !window.confirm('Discard this draft and reload saved defaults?')) return
  const current = ++generation
  loading.value = true; loadError.value = ''
  try { const data = await api.settings(); if (!disposed && current === generation) { apply(data); loaded.value = true } }
  catch (error) { if (!disposed && current === generation) loadError.value = error.message }
  finally { if (!disposed && current === generation) loading.value = false }
}
onMounted(load)
onUnmounted(() => { disposed = true; generation++ })
</script>
<style scoped>
.general-device { display: flex; flex-wrap: wrap; align-items: center; gap: 12px 20px; padding: 18px; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-panel); margin: 20px 0; }
.general-device--last { background: var(--warning-soft); }
.general-device h3, .general-preview h3 { margin: 0 0 8px; font-size: .875rem; font-weight: 600; }
.general-device .grow { min-width: min(260px, 100%); }
.general-device p { margin: 4px 0 0; }
.general-device .btn { min-height: 44px; }
.general-preview { padding: 18px; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-panel); margin-bottom: 24px; overflow-wrap: anywhere; }
.general-preview p { margin: 8px 0 0; font-size: .8125rem; line-height: 1.7; }
.general-preview p.caption { font-size: .75rem; }
.general-starting-agent .row { gap: 12px; flex-wrap: wrap; }
.general-starting-agent .field { min-width: min(220px, 100%); width: auto; min-height: 44px; }
.general-starting-agent .btn { flex: none; min-height: 44px; }
.general-baseline { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 16px; margin-top: 28px; }
.general-baseline h3 { margin: 0; }
.general-detail { padding: 4px 0 18px 24px; }
.general-detail > p { margin: 10px 0; }
.general-limits { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-top: 16px; }
.general-limits label { display: block; min-height: 2.8em; margin-bottom: 6px; font-size: .75rem; line-height: 1.4; color: var(--text-muted); }
.general-limits input { width: 100%; min-width: 0; }
@media (max-width: 600px) {
  .general-device .btn { width: 100%; white-space: normal; }
  .general-device { padding: 14px; }
  .general-starting-agent .btn { flex: 1; }
  .general-detail { padding-left: 16px; }
  .general-limits { grid-template-columns: 1fr; }
  .general-limits label { min-height: 0; }
}
</style>
