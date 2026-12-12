<template>
  <SettingsPageHeader title="Chat defaults" description="Set the shared starting point for new chats." :scope="false" />
  <p v-if="loadError" class="settings-state settings-state--error" role="alert">{{ loadError }} <button class="btn btn--sm" :disabled="loading" @click="load">Retry defaults</button></p>
  <p v-if="loading" class="caption muted" role="status">{{ loaded ? 'Refreshing shared defaults…' : 'Loading chat defaults…' }}</p>

  <section id="new-chat-default-preference" class="general-device">
    <div class="grow"><h3>{{ useLast ? 'This device reuses the last chat settings' : 'This device uses configured defaults' }}</h3>
      <p class="caption muted">{{ useLast ? 'Changing shared defaults may not change your next chat. Choosing an agent explicitly still uses that agent.' : 'New chats use your configured starting point unless you choose an agent explicitly.' }}</p>
      <p class="caption muted">This preference saves automatically on this device only.</p>
    </div>
    <RouterLink class="btn btn--outline" to="/settings/workspace#newChatSettings">Change device preference</RouterLink>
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
          <AgentPicker v-model="form.default_agent_id" include-hidden />
        </button>
        <RouterLink class="btn btn--outline" to="/settings/agents#agent-profiles">Manage agents</RouterLink>
      </div>
    </section>
    <div class="general-baseline"><h2 class="setting__group-title">Global defaults</h2><span class="caption muted">Shared workspace. Agents follow these unless they have an override.</span></div>
    <AgentConfigFields v-model="config" :defaults="configDefaults" prefix="default" global :disabled="saving || !loaded || !store.catalogLoaded" />

    <section id="subagent-limits" class="setting">
      <h2 class="setting__group-title">Agent delegation limits</h2>
      <div class="general-detail">
        <p class="caption muted">Allow subagents in each saved agent. Zero disables calls. Lower limits apply immediately; increases apply to new trees.</p>
        <div class="general-limits">
          <div><label for="subagent-depth">Maximum depth</label><input id="subagent-depth" v-model.number="form.subagent_max_depth" class="field" type="number" min="0" max="10" required :disabled="saving || !loaded" /></div>
          <div><label for="subagent-width">Maximum children per turn</label><input id="subagent-width" v-model.number="form.subagent_max_width" class="field" type="number" min="0" max="100" required :disabled="saving || !loaded" /></div>
          <div><label for="subagent-parallel">Maximum parallel calls per tree</label><input id="subagent-parallel" v-model.number="form.subagent_max_parallel" class="field" type="number" min="0" max="100" required :disabled="saving || !loaded" /></div>
        </div>
        <SettingsDisclosure title="How delegation limits work">
          <p class="caption dim">Root depth is 0; width counts all child calls per turn, including continuations. Parallelism counts unfinished subagent calls across one tree, including waiting parents (not the root). At capacity, new calls fail instead of queueing.</p>
        </SettingsDisclosure>
      </div>
    </section>

    <section id="history" class="setting" aria-labelledby="context-compaction-heading">
      <h2 id="context-compaction-heading" class="setting__group-title" data-settings-heading>Context compaction</h2>
      <div class="general-detail">
        <p class="caption muted">Pi summarizes older messages to make room for new ones. The original conversation stays in history. Saved settings apply on the next hosted chat turn, including in existing chats.</p>
        <label class="general-check"><input v-model="form.compaction_enabled" type="checkbox" :disabled="saving || !loaded" /> Automatic compaction</label>
        <div class="general-limits general-compaction">
          <div>
            <label for="compaction-reserve">Free tokens before compaction</label>
            <input id="compaction-reserve" v-model.number="form.compaction_reserve_tokens" class="field" type="number" min="0" :max="Number.MAX_SAFE_INTEGER" step="1" required :disabled="saving || !loaded" aria-describedby="compaction-reserve-help" />
            <p id="compaction-reserve-help" class="caption muted">A larger reserve makes Pi compact sooner. Used only for automatic compaction.</p>
          </div>
          <div>
            <label for="compaction-recent">Recent tokens to keep</label>
            <input id="compaction-recent" v-model.number="form.compaction_keep_recent_tokens" class="field" type="number" min="0" :max="Number.MAX_SAFE_INTEGER" step="1" required :disabled="saving || !loaded" aria-describedby="compaction-recent-help" />
            <p id="compaction-recent-help" class="caption muted">How much recent context Pi aims to keep verbatim, including when you compact manually.</p>
          </div>
        </div>
        <p class="caption muted">Send <code>/compact</code> anytime, even with automatic compaction off. Add instructions after the command to tell Pi what to preserve in the summary. Terminal Pi sessions use their own settings.</p>
      </div>
    </section>

    <button class="btn btn--outline" type="button" :disabled="saving || !loaded" @click="resetSettings">Restore defaults</button>
    <SettingsSaveBar class="settings__save" save-label="Save changes" :discard="discardChanges"
      :dirty="dirty" :saving="saving" :error="saveError" :status="notice" :disabled="!loaded" />
  </form>
</template>
<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import AgentConfigFields from './AgentConfigFields.vue'
import SettingsPageHeader from './SettingsPageHeader.vue'
import SettingsDisclosure from './SettingsDisclosure.vue'
import SettingsSaveBar from './SettingsSaveBar.vue'
import AgentPicker from '../AgentPicker.vue'
import { DEFAULT_CONFIG_KEYS as CONFIG_KEYS, globalChatConfig, resolveAgentConfig, toolLabel, projectLabel } from '../../agent-config'
import { actions, chatSettings, store } from '../../store'
import { preferences, preferenceError } from '../../preferences'
import { settingsSnapshot } from '../../settings-edit'
import { useSettingsLeaveGuard } from '../../settings-leave-guard'
import { tierLabelForId } from '../../model-tiers'
import { defaultReasoningLabel, effortLabel } from '../../reasoning'
import { api } from '../../api'

const $q = useQuasar()
const saving = ref(false), loading = ref(true), loaded = ref(false), loadError = ref(''), saveError = ref(''), notice = ref('')
const form = reactive({
  default_agent_id: null, subagent_max_depth: 3, subagent_max_width: 5, subagent_max_parallel: 4,
  compaction_enabled: true, compaction_reserve_tokens: 16384, compaction_keep_recent_tokens: 20000
})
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
    notice.value = Object.keys(changes).some(key => key.startsWith('compaction_'))
      ? 'Shared settings saved. Compaction changes apply on the next hosted chat turn.'
      : 'Shared defaults saved. Device preferences and existing chat configurations are unchanged. Delegation limits apply as described above.'
    actions.loadCatalog(true).then(refreshed => {
      if (!refreshed && store.catalogError && !disposed && !dirty.value) notice.value = 'Shared defaults saved. Choices could not refresh; the saved values are retained.'
    })
  } catch (error) { if (!disposed) saveError.value = error.message }
  finally { if (!disposed) saving.value = false }
}
function saveSettings () {
  if (!loaded.value || !dirty.value) return
  const changes = Object.fromEntries(Object.entries(payload()).filter(([key, value]) => settingsSnapshot(value) !== settingsSnapshot(baseline.value[key])))
  // Changing the model without an effort means reset on the server, even if
  // the user explicitly chose the same effort for the new model.
  if (Object.hasOwn(changes, 'default_model')) changes.default_reasoning_effort = config.value.reasoning_effort
  return persist(changes)
}
function discardChanges () {
  const saved = structuredClone(baseline.value)
  for (const key of Object.keys(form)) form[key] = saved[key]
  config.value = globalChatConfig(saved)
  saveError.value = ''
  notice.value = 'Draft discarded.'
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
.general-detail { padding-block: 4px var(--space-3); }
.general-detail > p { margin: 10px 0; }
.general-limits { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; margin-top: 16px; }
.general-limits label { display: block; min-height: 2.8em; margin-bottom: 6px; font-size: .75rem; line-height: 1.4; color: var(--text-muted); }
.general-limits input { width: 100%; min-width: 0; }
.general-check { display: flex; align-items: center; gap: 8px; min-height: 36px; width: fit-content; }
.general-compaction { grid-template-columns: repeat(2, minmax(0, 1fr)); }
.general-compaction label { min-height: 0; }
.general-compaction p { margin: 6px 0 0; }
@media (max-width: 600px) {
  .general-device .btn { width: 100%; white-space: normal; }
  .general-device { padding: 14px; }
  .general-starting-agent .btn { flex: 1; }
  .general-limits { grid-template-columns: 1fr; }
  .general-limits label { min-height: 0; }
}
</style>
