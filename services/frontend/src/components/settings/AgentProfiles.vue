<template>
  <section id="agent-profiles" class="setting profiles">
    <div class="row profiles__head">
      <div v-if="!editing" class="grow"><h3 class="setting__label">Saved agents</h3><p class="caption dim">Choose an agent to edit its reusable configuration.</p></div>
      <button v-if="!editing" class="btn btn--primary btn--sm" type="button" :disabled="busy || !store.catalogLoaded" @click="open()"><span class="material-icons" aria-hidden="true">add</span>New agent</button>
    </div>
    <p v-if="error && !editing" class="caption field-hint--bad" role="alert">{{ error }}</p>
    <p v-if="notice && !editing" class="caption" role="status">{{ notice }}</p>
    <p v-if="!store.catalogLoaded || store.catalogError" class="caption" :role="store.catalogError ? 'alert' : 'status'">
      {{ store.catalogError || 'Loading agents…' }}
      <button v-if="store.catalogError" class="btn btn--sm" type="button" @click="actions.loadCatalog(true)">Retry agents</button>
    </p>

    <template v-if="editing">
    <div class="profile-editor">
      <div class="row profile-editor__head"><div class="grow"><h2 class="settings__title">{{ draft.id ? draft.name || 'Edit agent' : 'New agent' }}</h2><p class="caption dim">Configuration applies to new chats. Delegation permissions apply to the next call.</p></div>
        <span v-if="dirty" class="chip chip--warning">Unsaved changes</span>
        <button class="btn btn--icon btn--sm" type="button" aria-label="Close agent editor" :disabled="busy || dreamBusy" @click="close"><span class="material-icons" aria-hidden="true">close</span></button>
      </div>
      <div class="profile-editor__grid">
        <SettingsSectionNav v-model="editorSection" :items="editorSections" label="Agent editor section" nav-id="agent-editor" vertical />
        <div class="profile-editor__main">
      <form id="agent-configuration-form" aria-label="Agent configuration" @submit.prevent="save">
      <section v-show="editorSection === 'identity'" id="agent-editor-panel-identity" role="tabpanel" aria-labelledby="agent-editor-identity">
      <h3>Identity &amp; instructions</h3>
      <label class="profile-editor__label" for="profile-name">Agent name</label>
      <input id="profile-name" ref="nameInput" v-model="draft.name" class="field" maxlength="80" required :disabled="busy" placeholder="e.g. Code review" />
      <label class="profile-editor__label" for="profile-description">Description <span class="dim">optional</span></label>
      <input id="profile-description" v-model="draft.description" class="field" maxlength="500" :disabled="busy" placeholder="What this agent is for" />
      <label class="profile-editor__label" for="profile-image-file">Agent image <span class="dim">optional</span></label>
      <div class="row profile-editor__portrait">
        <button id="profile-image" class="profile-editor__image-button" type="button" :aria-label="draft.image ? 'Change agent image' : 'Choose agent image'" :disabled="busy || imageBusy" @click="imageInput?.click()">
          <AgentAvatar :agent="draft" />
          <span class="profile-editor__image-overlay material-icons" aria-hidden="true">add_a_photo</span>
        </button>
        <div class="profile-editor__image-actions">
          <button class="btn btn--sm btn--outline" type="button" :disabled="busy || imageBusy" @click="imageInput?.click()">{{ imageBusy ? 'Reading image…' : draft.image ? 'Change image' : 'Choose image' }}</button>
          <button v-if="draft.image" class="btn btn--sm" type="button" :disabled="busy || imageBusy" @click="clearImage">Remove image</button>
        </div>
        <input id="profile-image-file" ref="imageInput" type="file" accept="image/png,image/jpeg,image/webp" hidden :disabled="busy || imageBusy" @change="chooseImage" />
      </div>
      <p class="caption dim">PNG, JPEG or WebP · up to 5 MiB. Stored with this agent.</p>
      <p v-if="imageError" class="caption field-hint--bad" role="alert">{{ imageError }}</p>
      <label class="profile-editor__label" for="profile-prompt">System prompt <span class="dim">optional</span></label>
      <textarea id="profile-prompt" class="field profile-editor__prompt" :value="draft.config.system_prompt || ''" rows="5" maxlength="32000" :disabled="busy" placeholder="How should this agent think, speak and help?" @input="setPrompt($event.target.value)" />
      <p class="caption dim">Additional instructions for new chats. The app’s core operating rules still apply.</p>
      </section>
      <section v-show="editorSection === 'delegation'" id="agent-editor-panel-delegation" role="tabpanel" aria-labelledby="agent-editor-delegation">
      <h3>Delegation &amp; memory</h3>
      <p v-if="draft.system" class="caption muted">System agents cannot delegate to subagents.</p>
      <fieldset v-else id="profile-subagents" :disabled="busy" class="profile-subagents" aria-describedby="profile-subagents-help">
        <legend class="setting__label">Allowed subagents</legend>
        <p id="profile-subagents-help" class="caption muted">None by default. Choose which agents this agent may delegate to. Changes apply to its next delegation, including existing chats; instance-wide depth, width and parallel limits still apply.</p>
        <div v-if="agents.length" class="profile-subagents__choices">
          <label v-for="agent in agents" :key="agent.id" class="profile-subagents__option" :class="{ 'profile-subagents__option--selected': draft.allowed_subagents.includes(agent.id) }">
            <input v-model="draft.allowed_subagents" type="checkbox" :value="agent.id" />
            <AgentAvatar :agent="agent" />
            <span>{{ agent.name }}</span>
          </label>
        </div>
        <p v-else class="caption dim">Save another agent first.</p>
      </fieldset>
      </section>
      <section v-show="editorSection === 'model'" id="agent-editor-panel-model" role="tabpanel" aria-labelledby="agent-editor-model">
        <h3>Model &amp; reasoning</h3><p class="caption dim">Keep following global defaults, or override a value for this agent.</p>
        <AgentConfigFields v-model="draft.config" :defaults="globalConfig" :field-keys="['model', 'reasoning_effort']" inheritable :disabled="busy" />
      </section>
      <section v-show="editorSection === 'access'" id="agent-editor-panel-access" role="tabpanel" aria-labelledby="agent-editor-access">
        <h3>Tools &amp; projects</h3>
        <p v-if="draft.system" class="caption muted">This system agent is restricted to workflow tools only and cannot access writable projects.</p>
        <template v-else>
          <p class="caption dim">Review the external tools and writable projects this agent can use.</p>
          <AgentConfigFields v-model="draft.config" :defaults="globalConfig" :field-keys="['tools', 'project_ids']" inheritable :disabled="busy" />
        </template>
      </section>
      <section v-show="editorSection === 'advanced'" id="agent-editor-panel-advanced" role="tabpanel" aria-labelledby="agent-editor-advanced">
        <h3>Environment &amp; extensions</h3>
        <AgentConfigFields v-model="draft.config" :defaults="globalConfig" :field-keys="['agent_set']" inheritable :disabled="busy" />
        <div v-if="!draft.system" id="agent-extensions"><AgentPackages :key="draft.id" :model-value="draft.config.packages || []" :disabled="busy" @update:model-value="draft.config.packages = $event" @busy="packageBusy = $event" /></div>
        <p v-else class="caption muted">System agents do not load custom extensions.</p>
      </section>
      </form>
      <section v-show="editorSection === 'delegation'" aria-label="Private memory">
        <AgentDream v-if="draft.id" ref="dream" :key="draft.id" :id="draft.id" :disabled="busy" @busy="dreamBusy = $event" />
        <p v-else class="caption dim">Save this agent before configuring private memory.</p>
      </section>
      </div></div>
      <div class="profile-editor__actions settings-savebar">
        <p v-if="error" class="caption field-hint--bad" role="alert">{{ error }}</p>
        <p v-if="notice" class="caption" role="status">{{ notice }}</p>
        <div class="row">
          <div class="profile-editor__statusline"><span class="caption dim grow" role="status">{{ busy ? 'Saving agent…' : dirty ? `${changes.length} unsaved change${changes.length === 1 ? '' : 's'}` : 'No unsaved agent changes' }}</span>
          <button class="btn" type="button" :disabled="busy || !dirty" @click="reviewOpen = true">Review changes</button></div>
          <button class="btn" type="button" :disabled="busy || dreamBusy" @click="close">Cancel</button>
          <button class="btn btn--primary" type="submit" form="agent-configuration-form" :disabled="busy || packageBusy || imageBusy || dreamBusy || !draft.name.trim() || !dirty">{{ busy ? 'Saving…' : 'Save agent' }}</button>
        </div>
      </div>
    </div>
    <q-dialog v-model="reviewOpen">
      <div class="settings-review" role="document" aria-labelledby="agent-review-title">
        <h3 id="agent-review-title">Review agent changes</h3>
        <dl><div v-for="change in changes" :key="change.key"><dt>{{ change.label }}</dt><dd><span class="dim">{{ changeLabel(change, 'before') }}</span><span aria-hidden="true"> → </span><strong>{{ changeLabel(change, 'after') }}</strong></dd></div></dl>
        <p class="caption muted">Model, instructions and tool/project configuration apply to new chats. Allowed subagents apply to the next delegation, including existing chats. Dreaming is saved separately.</p>
        <button class="btn btn--primary" type="button" @click="reviewOpen = false">Back to editor</button>
      </div>
    </q-dialog>
    </template>

    <div v-else-if="store.catalogLoaded" class="profiles__list">
      <section v-if="account.user?.role === 'admin'" id="system-agent-settings" class="profiles__system">
        <label class="profiles__toggle">
          <input v-model="showSystemAgents" type="checkbox" :disabled="systemLoading || systemSaving" aria-describedby="system-agents-help" @change="toggleSystemAgents" />
          <span>Show system agents</span>
        </label>
        <p id="system-agents-help" class="caption muted">Show Denkzeug’s built-in system agents (such as Workflow Self-Healer) in Saved agents to inspect or customize their defaults. Hidden by default.</p>
        <p v-if="systemError" class="caption field-hint--bad" role="alert">{{ systemError }}</p>
      </section>
      <label class="profiles__search">Find an agent<input v-model="query" type="search" class="field" placeholder="Name or description" /></label>
      <p v-if="!filteredAgents.length && agents.length" class="caption dim" role="status">No agents match this search.</p>
      <article class="profile-card">
        <span class="profile-card__mark material-icons" aria-hidden="true">tune</span>
        <div class="grow profile-card__info"><strong>Global defaults</strong><span class="caption dim">{{ summary(globalConfig) }}</span></div>
        <span v-if="!defaultId" class="chip chip--accent">Default</span>
        <div class="profile-card__actions">
          <button class="btn btn--icon btn--sm" type="button" aria-label="Make Global defaults the default agent" :disabled="busy || !defaultId" @click="makeDefault(null)"><span class="material-icons" aria-hidden="true">star_outline</span><q-tooltip>Use for new chats</q-tooltip></button>
          <RouterLink class="btn btn--icon btn--sm" aria-label="Edit global defaults" to="/settings/general#default-model"><span class="material-icons" aria-hidden="true">edit</span></RouterLink>
        </div>
      </article>
      <article v-for="agent in filteredAgents" :key="agent.id" class="profile-card">
        <AgentAvatar :agent="agent" />
        <button class="profile-card__info profile-card__open grow" type="button" :aria-label="`Edit ${agent.name}`" :disabled="busy" @click="open(agent)">
          <span class="profile-card__title"><strong>{{ agent.name }}</strong><span v-if="agent.system" class="chip">System</span></span><span v-if="agent.description" class="caption dim">{{ agent.description }}</span>
          <span class="caption dim">{{ summary(agent.resolved || resolveAgentConfig(agent.config, globalConfig)) }}</span>
        </button>
        <span v-if="defaultId === agent.id" class="chip chip--accent">Default</span>
        <div class="profile-card__actions">
          <button v-if="!agent.system" class="btn btn--icon btn--sm" type="button" :aria-label="`Make ${agent.name} the default agent`" :disabled="busy || defaultId === agent.id" @click="makeDefault(agent.id)"><span class="material-icons" aria-hidden="true">star_outline</span><q-tooltip>Use for new chats</q-tooltip></button>
          <button class="btn btn--icon btn--sm" type="button" :aria-label="`Duplicate ${agent.name}`" :disabled="busy" @click="open(agent, true)"><span class="material-icons" aria-hidden="true">content_copy</span><q-tooltip>Duplicate agent</q-tooltip></button>
          <button v-if="!agent.system" class="btn btn--icon btn--sm" type="button" :aria-label="`Delete ${agent.name}`" :disabled="busy" @click="remove(agent)"><span class="material-icons" aria-hidden="true">delete_outline</span><q-tooltip>Delete agent</q-tooltip></button>
        </div>
      </article>
    </div>
  </section>
</template>

<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { useQuasar } from 'quasar'
import { account } from '../../auth-session.js'
import SettingsSectionNav from './SettingsSectionNav.vue'
import { AGENT_EDITOR_SECTIONS, agentDraftChanges, agentEditorSection } from '../../settings-edit'
import { useSettingsLeaveGuard } from '../../settings-leave-guard'
import { tierLabelForId } from '../../model-tiers'
import AgentConfigFields from './AgentConfigFields.vue'
import AgentDream from './AgentDream.vue'
import AgentAvatar from '../AgentAvatar.vue'
import AgentPackages from './AgentPackages.vue'
import { api } from '../../api'
import { actions, store } from '../../store'
import { copyConfig, globalChatConfig, resolveAgentConfig, toolLabel, projectLabel } from '../../agent-config'

const $q = useQuasar()
const route = useRoute(), router = useRouter()
const emit = defineEmits(['editing'])
const editing = ref(false), editorSection = ref('identity'), query = ref(''), reviewOpen = ref(false), notice = ref(''), dream = ref(null)
const editorSections = AGENT_EDITOR_SECTIONS
const baseline = ref({ name: '', description: '', image: '', config: {}, allowed_subagents: [] })
const changes = computed(() => agentDraftChanges(baseline.value, draft))
const dirty = computed(() => editing.value && changes.value.length > 0)
const anyDirty = computed(() => dirty.value || Boolean(dream.value?.isDirty))
useSettingsLeaveGuard(anyDirty, 'Discard unsaved agent or memory changes and leave this page?', computed(() => busy.value || dreamBusy.value || packageBusy.value))
onBeforeRouteUpdate((to, from) => {
  if (to.params.tab !== from.params.tab || to.query.edit === from.query.edit) return true
  if (busy.value || dreamBusy.value || packageBusy.value) return false
  if (!anyDirty.value) return true
  const confirmed = window.confirm('Discard this agent’s unsaved changes and open another agent?')
  if (confirmed) editing.value = false
  return confirmed
})
watch(dirty, value => { if (value) notice.value = '' })
watch(editing, value => emit('editing', value))
watch(() => route.hash, hash => { if (editing.value && hash) revealSetting(hash.slice(1)) })
const busy = ref(false), packageBusy = ref(false), dreamBusy = ref(false)
const error = ref('')
const showSystemAgents = ref(false), systemLoading = ref(false), systemSaving = ref(false), systemError = ref('')
const nameInput = ref(null)
const draft = reactive({ id: null, system: false, name: '', description: '', image: '', config: {}, allowed_subagents: [] })

async function loadSystemAgentsSetting () {
  if (account.user?.role !== 'admin') return
  systemLoading.value = true
  systemError.value = ''
  try {
    const data = await api.settings()
    showSystemAgents.value = Boolean(data?.settings?.show_system_agents)
  } catch (failure) {
    systemError.value = failure.message
  } finally {
    systemLoading.value = false
  }
}

async function toggleSystemAgents () {
  if (systemSaving.value) return
  const next = showSystemAgents.value
  systemSaving.value = true
  systemError.value = ''
  try {
    const saved = await api.saveSettings({ show_system_agents: next })
    showSystemAgents.value = Boolean(saved?.settings?.show_system_agents)
    await actions.loadCatalog(true)
  } catch (failure) {
    showSystemAgents.value = !next
    systemError.value = failure.message
  } finally {
    systemSaving.value = false
  }
}

onMounted(loadSystemAgentsSetting)
const imageInput = ref(null), imageBusy = ref(false), imageError = ref('')
let imageGeneration = 0
function clearImage () { imageGeneration++; draft.image = ''; imageError.value = ''; if (imageInput.value) imageInput.value.value = '' }
async function chooseImage (event) {
  const file = event.target.files?.[0]
  if (!file) return
  const generation = ++imageGeneration
  imageError.value = ''
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type) || file.size > 5 * 1024 * 1024) {
    imageError.value = 'Choose a PNG, JPEG or WebP of at most 5 MiB.'
    event.target.value = ''; return
  }
  imageBusy.value = true
  try {
    const image = await new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(reader.result)
      reader.onerror = () => reject(new Error('Could not read the image. Please try again.'))
      reader.readAsDataURL(file)
    })
    if (generation === imageGeneration) draft.image = image
  } catch (failure) { if (generation === imageGeneration) imageError.value = failure.message }
  finally { if (generation === imageGeneration) imageBusy.value = false }
}
function setPrompt (value) {
  if (value) draft.config.system_prompt = value
  else delete draft.config.system_prompt
}
const agents = computed(() => store.catalog.agents || [])
const filteredAgents = computed(() => agents.value.filter(agent => `${agent.name} ${agent.description || ''}`.toLowerCase().includes(query.value.trim().toLowerCase())))
const defaultId = computed(() => store.catalog.default_agent_id ?? null)
const globalConfig = computed(() => globalChatConfig(store.catalog))
function summary (config) {
  const model = store.catalog.models?.find(item => item.id === config.model)?.name || config.model?.split('/').pop() || 'No model'
  return `${model} · ${toolLabel(config.tools)} · ${projectLabel(config.project_ids)}${config.packages?.length ? ` · ${config.packages.length} packages` : ''}`
}
function open (agent = null, duplicate = false) {
  if (packageBusy.value || dreamBusy.value) return
  if (editing.value && anyDirty.value && !window.confirm('Discard unsaved changes and edit another agent?')) return
  error.value = notice.value = ''
  Object.assign(draft, {
    id: duplicate ? null : agent?.id ?? null,
    system: duplicate ? false : Boolean(agent?.system),
    name: agent ? `${agent.name}${duplicate ? ' copy' : ''}`.slice(0, 80) : '',
    description: agent?.description || '', image: agent?.image || '', config: copyConfig(agent?.config || {}),
    allowed_subagents: [...(agent?.allowed_subagents || [])].filter(id => agents.value.some(item => item.id === id))
  })
  baseline.value = JSON.parse(JSON.stringify({ ...draft, name: duplicate ? '' : draft.name }))
  if (!agent) baseline.value = { name: '', description: '', image: '', config: {}, allowed_subagents: [] }
  imageGeneration++; imageBusy.value = false; imageError.value = ''
  editorSection.value = route.hash && route.hash !== '#agent-profiles' ? agentEditorSection(route.hash.slice(1)) : 'identity'
  editing.value = true
  nextTick(() => { if (editorSection.value === 'identity') nameInput.value?.focus() })
}
// Rail context menus can open a specific agent, even before discovery finishes.
watch([() => route.query.edit, () => store.catalogLoaded], ([id, loaded]) => {
  if (loaded && typeof id === 'string') {
    const agent = agents.value.find(agent => agent.id === id)
    if (agent) open(agent)
  }
}, { immediate: true })
function close (force = false) {
  if (packageBusy.value || dreamBusy.value) return
  if (force !== true && anyDirty.value && !window.confirm('Discard unsaved agent or memory changes?')) return
  imageGeneration++; imageBusy.value = false; editing.value = false; reviewOpen.value = false; error.value = ''
  if (route.query.edit) {
    const query = { ...route.query }
    delete query.edit
    router.replace({ query, hash: '#agent-profiles' })
  }
}
async function save () {
  if (busy.value || packageBusy.value || imageBusy.value || dreamBusy.value || !draft.name.trim()) return
  busy.value = true
  error.value = ''
  try {
    const body = { name: draft.name.trim(), description: draft.description, image: draft.image, config: draft.config, allowed_subagents: draft.allowed_subagents }
    const saved = draft.id ? await api.updateAgent(draft.id, body) : await api.createAgent(body)
    draft.id = saved.id // A failed refresh must not make a retry create a duplicate.
    actions.syncAgentCatalog({ agents: [...agents.value.filter(agent => agent.id !== saved.id), saved].sort((a, b) => a.name.localeCompare(b.name)) })
    Object.assign(draft, { id: saved.id, name: saved.name, description: saved.description || '', image: saved.image || '', config: copyConfig(saved.config || {}), allowed_subagents: [...(saved.allowed_subagents || [])] })
    baseline.value = JSON.parse(JSON.stringify(draft))
    notice.value = 'Agent saved. Existing chats keep their configuration; delegation permissions apply to their next call.'
    if (!dream.value?.isDirty) close(true)
    $q.notify({ type: 'positive', message: 'Agent saved' })
    actions.loadCatalog(true).then(refreshed => {
      if (!refreshed && store.catalogError && !editing.value) notice.value = 'Agent saved. Discovery could not refresh; the saved configuration is retained.'
    })
  } catch (failure) { error.value = failure.message }
  finally { busy.value = false }
}
async function makeDefault (id) {
  busy.value = true
  error.value = ''
  try {
    const saved = await api.saveSettings({ default_agent_id: id })
    actions.applyAgentSettings(saved.settings)
    await actions.loadCatalog(true)
    $q.notify({ type: 'positive', message: 'Default agent updated' })
  } catch (failure) { error.value = failure.message }
  finally { busy.value = false }
}
function revealSetting (id) {
  if (editing.value && id !== 'agent-profiles') editorSection.value = agentEditorSection(id)
}
defineExpose({ revealSetting })
function changeLabel (change, side) {
  const value = change[side]
  if (change[`inherited${side === 'before' ? 'Before' : 'After'}`]) return 'Global default'
  if (change.key === 'system_prompt') return value ? `${value.length.toLocaleString()} characters` : 'No additional instructions'
  if (change.key === 'image') return value ? 'Custom image' : 'Default avatar'
  if (change.key === 'model') return tierLabelForId(value, store.catalog.model_tiers) || store.catalog.models?.find(model => model.id === value)?.name || value || 'No model'
  if (change.key === 'reasoning_effort') return value || 'Provider default'
  if (change.key === 'tools') return toolLabel(value ?? null)
  if (change.key === 'project_ids') return projectLabel(value || [])
  if (change.key === 'packages') return `${value?.length || 0} extensions`
  if (change.key === 'allowed_subagents') return (value || []).map(id => agents.value.find(agent => agent.id === id)?.name || id).join(', ') || 'None'
  return value || 'Not set'
}
function remove (agent) {
  $q.dialog({ title: `Delete ${agent.name}?`, message: 'Existing chats keep their configuration. If this is your default agent, new chats return to global defaults.', cancel: true })
    .onOk(async () => {
      busy.value = true
      error.value = ''
      try {
        await api.deleteAgent(agent.id)
        actions.syncAgentCatalog({ agents: agents.value.filter(item => item.id !== agent.id),
          default_agent_id: defaultId.value === agent.id ? null : defaultId.value })
        await actions.loadCatalog(true)
        $q.notify({ type: 'positive', message: 'Agent deleted' })
      } catch (failure) { error.value = failure.message }
      finally { busy.value = false }
    })
}
</script>

<style scoped>
.profiles__head { gap: 12px; margin-bottom: 16px; }
.profiles__system { margin-bottom: 12px; padding-bottom: 12px; border-bottom: 1px solid var(--border); }
.profiles__toggle { display: inline-flex; align-items: center; gap: 8px; min-height: 36px; font-size: 0.875rem; font-weight: 500; cursor: pointer; }
.profiles__toggle input { margin: 0; }
.profiles__system p { margin: 4px 0 0; }
.profile-card__title { display: inline-flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.profiles__search { display: grid; gap: 8px; margin: 4px 0 14px; font-size: .75rem; }
.profiles__search .field { width: 100%; }
.profile-editor__grid { display: grid; grid-template-columns: 190px minmax(0, 1fr); gap: 28px; margin-top: 24px; }
.profile-editor__main { min-width: 0; }
.profile-editor__main h3 { margin: 0 0 14px; font-size: 1rem; font-weight: 600; }
.profile-editor__main :deep(.config-fields) { grid-template-columns: minmax(0, 1fr); }
.profile-editor__main > section { margin-top: 18px; }
.profile-editor__head h2 { margin: 0 0 8px; font-size: 1.5rem; overflow-wrap: anywhere; }
.profile-editor__head { flex-wrap: wrap; gap: 12px; }
.profile-editor__head > .grow { min-width: 180px; }
.profile-editor__head p { margin: 0; max-width: 68ch; }
@media (max-width: 900px) { .profile-editor__grid { grid-template-columns: 160px minmax(0, 1fr); gap: 20px; } }
@media (max-width: 760px) { .profile-editor__grid { grid-template-columns: minmax(0, 1fr); } .profile-editor__head > .grow { flex-basis: calc(100% - 60px); } .profile-editor__head > .chip { display: none; } .profile-editor__head h2 { font-size: 1.25rem; } }
.profiles__head h3 { margin: 0; }
.profiles__head p { margin: 6px 0 0; }
.profiles__head > .btn { flex: none; }
.profiles__head .material-icons { font-size: 1rem; }
.profiles__list { display: grid; gap: 10px; }
.profile-card { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; padding: 14px; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-panel); }
.profile-card__mark { display: grid; place-items: center; width: 34px; height: 34px; flex: none; border-radius: var(--radius-sm); background: var(--accent-soft); color: var(--accent); font-size: 1.0625rem; }
.profile-card__info { display: grid; gap: 4px; min-width: 100px; flex-basis: 45%; overflow-wrap: anywhere; }
.profile-card__info strong { font-size: 0.8125rem; font-weight: 600; }
.profile-card__open { border: 0; padding: 0; text-align: left; background: none; color: var(--text); cursor: pointer; font: inherit; }
.profile-card__open:hover strong { color: var(--accent); }
.profile-card__actions { display: flex; gap: 2px; margin-left: auto; }
.profile-card__actions .material-icons { font-size: 1.0625rem; }
.profile-editor { min-width: 0; padding: 0; background: transparent; }
.profile-editor__head { margin-bottom: 16px; }
.profile-editor__label { display: block; margin: 16px 0 8px; font-size: 0.75rem; }
.profile-editor__label .dim { margin-left: 6px; font-size: 0.6875rem; }
.profile-editor__portrait { gap: 16px; flex-wrap: wrap; --agent-avatar-size: 72px; }
.profile-editor__image-button { position: relative; display: grid; flex: none; padding: 4px; border: 1px dashed var(--border-strong); border-radius: var(--radius-md); background: transparent; color: var(--text); cursor: pointer; }
.profile-editor__image-button:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
.profile-editor__image-button:hover:not(:disabled) { border-color: var(--accent); }
.profile-editor__image-button:disabled { opacity: 0.5; cursor: not-allowed; }
.profile-editor__image-overlay { position: absolute; display: grid; place-items: center; inset: 4px; border-radius: var(--radius-sm); background: rgb(0 0 0 / 45%); color: white; font-size: 1.5rem; opacity: 0; transition: opacity var(--transition); }
.profile-editor__image-button:hover .profile-editor__image-overlay, .profile-editor__image-button:focus-visible .profile-editor__image-overlay { opacity: 1; }
.profile-editor__image-actions { display: flex; flex-wrap: wrap; gap: 4px; min-width: 0; flex: 1; }
@media (pointer: coarse) { .profile-editor__image-actions .btn { min-height: 44px; } }
.profile-editor__prompt { width: 100%; resize: vertical; line-height: 1.6; }
.profile-subagents { min-width: 0; margin: 24px 0; padding: 0; border: 0; }
.profile-subagents > legend { float: none; width: 100%; padding: 0; margin-bottom: 8px; }
.profile-subagents > p { margin: 0; line-height: 1.7; }
.profile-subagents__choices { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; margin-top: 14px; }
.profile-subagents__option { display: flex; align-items: center; gap: 10px; min-width: 0; min-height: 48px; padding: 10px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface-app); cursor: pointer; --agent-avatar-size: 28px; }
.profile-subagents__option > input { flex: none; margin: 0; }
.profile-subagents__option > span:last-child { min-width: 0; overflow-wrap: anywhere; font-size: .8125rem; line-height: 1.5; }
.profile-subagents__option--selected { border-color: var(--accent); background: var(--accent-soft); }
.profile-subagents__option:focus-within { outline: 2px solid var(--accent); outline-offset: 3px; }
.profile-subagents[disabled] .profile-subagents__option { opacity: .55; cursor: default; }
@media (hover: hover) and (pointer: fine) { .profile-subagents__option:hover { border-color: var(--accent); } }
@media (max-width: 760px) { .profile-subagents__choices { grid-template-columns: minmax(0, 1fr); } }
.profile-editor__actions > .row { flex-wrap: wrap; gap: 8px; }
.profile-editor__statusline { display: contents; }
@media (max-width: 760px) {
  .profile-editor__statusline { display: flex; align-items: center; justify-content: space-between; gap: 8px; width: 100%; }
  .profile-editor__actions .profile-editor__statusline .grow { min-width: 0; flex-basis: auto; }
  .profile-editor__actions .profile-editor__statusline .btn { flex: none; font-size: .6875rem; }
}
.profile-editor__actions > p { margin: 0 0 10px; }
.profile-editor__actions .btn { min-height: 44px; }
.profile-editor__actions .grow { min-width: 140px; }
.settings-review { width: 640px; max-width: calc(100vw - 32px); padding: 24px; border-radius: var(--radius-md); background: var(--surface-panel); color: var(--text); overflow-wrap: anywhere; }
.settings-review h3 { font-size: 1.125rem; margin: 0 0 18px; }
.settings-review dl > div { padding: 12px 0; border-bottom: 1px solid var(--border); }
.settings-review dt { font-size: .75rem; color: var(--text-muted); margin-bottom: 6px; }
.settings-review dd { margin: 0; font-size: .8125rem; }
.settings-review p { line-height: 1.7; margin: 18px 0; }
@media (max-width: 640px) {
  .profile-card { padding: 12px; }
  .profile-editor__actions .grow { flex-basis: 100%; margin-bottom: 4px; }
  .profile-editor__actions .btn { flex: 1 1 auto; }
  .profile-editor__actions .btn--primary { flex-grow: 2; }
}
</style>
