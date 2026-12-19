<template>
  <section id="agent-profiles" class="setting profiles">
    <SettingsPageHeader v-if="!editing" title="Saved agents" :description="isAdmin ? 'Use the eye to hide an agent and its chats just for you. Select an agent to edit it.' : 'Use the eye to hide an agent and its chats just for you.'" :scope="false">
      <template v-if="isAdmin" #actions><button class="btn btn--primary" type="button" :disabled="busy || !store.catalogLoaded" @click="open()"><span class="material-icons" aria-hidden="true">add</span>New agent</button></template>
    </SettingsPageHeader>
    <p v-if="error && !editing" class="caption field-hint--bad" role="alert">{{ error }}</p>
    <p v-if="notice && !editing" class="caption" role="status">{{ notice }}</p>
    <p v-if="!store.catalogLoaded || store.catalogError" class="caption" :role="store.catalogError ? 'alert' : 'status'">
      {{ store.catalogError || 'Loading agents…' }}
      <button v-if="store.catalogError" class="btn btn--sm" type="button" @click="actions.loadCatalog(true)">Retry agents</button>
    </p>

    <template v-if="editing">
    <div class="profile-editor">
      <button class="btn settings-editor-back" type="button" aria-label="Back to saved agents" :disabled="busy || dreamBusy || packageBusy" @click="close"><span class="material-icons" aria-hidden="true">arrow_back</span>Saved agents</button>
      <SettingsPageHeader :title="draft.id ? baseline.name || 'Edit agent' : 'New agent'" :description="draft.system ? 'Changes apply the next time Denkzeug starts this task.' : 'Agent settings apply to new chats. Delegation changes apply on the next call.'">
        <template #actions>
          <button ref="sectionTrigger" class="btn btn--outline" type="button" aria-haspopup="true">
            Jump to section <span class="material-icons" aria-hidden="true">expand_more</span>
            <q-menu ref="sectionMenu" anchor="bottom left" self="top left" class="settings-actions-menu" no-refocus @hide="restoreSectionTrigger">
              <q-list aria-label="Agent sections">
                <q-item v-for="section in editorSections" :key="section.key" clickable @click="jumpFromMenu(section.key, $event)"><q-item-section>{{ section.label }}</q-item-section></q-item>
              </q-list>
            </q-menu>
          </button>
          <button v-if="dirty" class="btn btn--sm profile-editor__pending" type="button" @click="jumpToActions">Unsaved changes</button>
        </template>
      </SettingsPageHeader>
      <div class="profile-editor__main">
      <form id="agent-configuration-form" aria-label="Agent configuration" @submit.prevent="save">
      <section id="agent-editor-panel-identity" tabindex="-1">
      <h3>Identity &amp; instructions</h3>
      <label class="profile-editor__label" for="profile-name">Agent name</label>
      <input id="profile-name" v-model="draft.name" class="field" maxlength="80" required :disabled="busy" placeholder="e.g. Code review" />
      <label class="profile-editor__label" for="profile-chat-list-name">Chat list short name <span class="dim">optional</span></label>
      <input id="profile-chat-list-name" v-model.trim="draft.chat_list_name" class="field" maxlength="32" :disabled="busy" aria-describedby="profile-chat-list-help" placeholder="e.g. Infra" />
      <p id="profile-chat-list-help" class="caption dim">Leave blank to use the full agent name.</p>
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
      <p class="caption dim">{{ draft.system ? 'Instructions for this built-in task. Clear the field to restore its default instructions.' : 'Additional instructions for new chats. The app’s core operating rules still apply.' }}</p>
      </section>
      <section v-if="!draft.system" id="agent-editor-panel-delegation" tabindex="-1">
      <h3>Delegation &amp; memory</h3>
      <fieldset id="profile-subagents" :disabled="busy" class="profile-subagents" aria-describedby="profile-subagents-help">
        <legend class="setting__label">Allowed subagents</legend>
        <p id="profile-subagents-help" class="caption muted">None by default. Choose which agents this agent may delegate to. Changes apply to its next delegation, including existing chats; instance-wide depth, width and parallel limits still apply.</p>
        <div v-if="delegatableAgents.length" class="profile-subagents__choices">
          <label v-for="agent in delegatableAgents" :key="agent.id" class="profile-subagents__option" :class="{ 'profile-subagents__option--selected': draft.allowed_subagents.includes(agent.id) }">
            <input v-model="draft.allowed_subagents" type="checkbox" :value="agent.id" />
            <AgentAvatar :agent="agent" />
            <span>{{ agent.name }}</span>
          </label>
        </div>
        <p v-else class="caption dim">Save another agent first.</p>
      </fieldset>
      </section>
      <section id="agent-editor-panel-model" tabindex="-1">
        <h3>Model &amp; reasoning</h3><p class="caption dim">{{ draft.model_source ? 'Use the model from the task that started this agent, or choose a model just for this task.' : 'Keep following global defaults, or override a value for this agent.' }}</p>
        <AgentConfigFields v-model="draft.config" :defaults="editorDefaults" :model-source-label="modelSourceLabel(draft)" :field-keys="draft.model_source && !draft.config.model ? ['model'] : ['model', 'reasoning_effort']" inheritable :disabled="busy" />
        <p v-if="draft.model_source" class="caption dim">The selected provider processes conversation excerpts used for this task.</p>
      </section>
      <section id="agent-editor-panel-access" tabindex="-1">
        <h3>Tools &amp; projects</h3>
        <p v-if="draft.model_source" class="caption muted">This task uses no tools, projects, extensions or subagents.</p>
        <p v-else-if="draft.system" class="caption muted">This task cannot access writable projects or subagents. Its external tool access is limited by its built-in role.</p>
        <template v-else>
          <q-tabs v-model="accessTab" class="profile-access-tabs" align="left" active-color="primary" no-caps aria-label="Tools and projects">
            <q-tab name="tools" label="Tool access" />
            <q-tab name="exposure" label="Tool exposure" />
            <q-tab name="projects" label="Projects" />
          </q-tabs>
          <div v-show="accessTab === 'tools'">
            <AgentConfigFields v-model="draft.config" :defaults="globalConfig" :field-keys="['tools']" inheritable :disabled="busy" />
          </div>
          <div v-show="accessTab === 'exposure'" id="agent-config-tool-exposure">
            <ToolExposure v-if="accessTab === 'exposure'" :key="draft.id" :model-value="draft.config.tool_exposure" :agent-name="draft.name.trim()"
              :tools="store.catalog.tools || []" :allowed="effectiveTools" :catalog-error="Boolean(store.catalogError)" :disabled="busy"
              @update:model-value="setExposure" />
          </div>
          <div v-show="accessTab === 'projects'">
            <AgentConfigFields v-model="draft.config" :defaults="globalConfig" :field-keys="['project_ids']" inheritable :disabled="busy" />
          </div>
        </template>
      </section>
      <section v-if="!draft.model_source" id="agent-editor-panel-advanced" tabindex="-1">
        <h3>Environment &amp; extensions</h3>
        <AgentConfigFields v-model="draft.config" :defaults="globalConfig" :field-keys="['agent_set']" inheritable :disabled="busy" />
        <div v-if="!draft.system" id="agent-extensions"><AgentPackages :key="draft.id" :model-value="draft.config.packages || []" :disabled="busy" @update:model-value="draft.config.packages = $event" @busy="packageBusy = $event" /></div>
        <p v-else class="caption muted">System agents do not load custom extensions.</p>
      </section>
      <SettingsSaveBar id="agent-form-actions" :dirty="dirty" :saving="busy" :status="notice" :error="error"
        save-label="Save agent" :discard="discardAgent" :discard-disabled="dreamBusy || packageBusy" :disabled="packageBusy || imageBusy || dreamBusy || !draft.name.trim()">
        <template #secondary><button class="btn" type="button" :disabled="busy || !dirty" @click="reviewOpen = true">Review changes</button></template>
      </SettingsSaveBar>
      </form>
      <section v-if="!draft.system" id="agent-editor-panel-dream" aria-label="Private memory" tabindex="-1">
        <AgentDream v-if="draft.id" ref="dream" :key="draft.id" :id="draft.id" :disabled="busy" @busy="dreamBusy = $event" />
        <p v-else class="caption dim">Save this agent before configuring private memory.</p>
      </section>
      </div>
    </div>
    <q-dialog v-model="reviewOpen">
      <div class="settings-review" role="document" aria-labelledby="agent-review-title">
        <h3 id="agent-review-title">Review agent changes</h3>
        <dl><div v-for="change in changes" :key="change.key"><dt>{{ change.label }}</dt><dd><span class="dim">{{ changeLabel(change, 'before') }}</span><span aria-hidden="true"> → </span><strong>{{ changeLabel(change, 'after') }}</strong></dd></div></dl>
        <p class="caption muted">{{ draft.system ? 'Changes apply the next time Denkzeug starts this task.' : 'Model, instructions and tool/project configuration apply to new chats. Allowed subagents apply to the next delegation, including existing chats. Dreaming is saved separately.' }}</p>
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
        <p id="system-agents-help" class="caption muted">View and edit the agents Denkzeug uses for chat titles, dream reflection, workflow authoring and repair. This only changes what you see here, not which tasks run.</p>
        <p v-if="systemError" class="caption field-hint--bad" role="alert">{{ systemError }}</p>
      </section>
      <p v-if="store.agentNavigation.error" class="caption field-hint--bad" role="alert">Could not load agent visibility. <button class="btn btn--sm" type="button" @click="actions.loadAgents()">Retry</button></p>
      <label class="profiles__search">Find an agent<input v-model="query" type="search" class="field" placeholder="Name or description" /></label>
      <p v-if="query.trim() && !filteredAgents.length" class="caption dim" role="status">No agents match this search.</p>
      <p v-if="!agents.length && !isAdmin" class="caption dim">No agents have been shared with you yet.</p>
      <article v-if="isAdmin" class="profile-card">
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
        <button v-if="isAdmin" class="profile-card__info profile-card__open grow" type="button" :aria-label="`Edit ${agent.name}`" :disabled="busy" @click="open(agent, false, $event.currentTarget)">
          <span class="profile-card__title"><strong>{{ agent.name }}</strong><span v-if="agent.system" class="chip">System</span></span><span v-if="agent.description" class="caption dim">{{ agent.description }}</span>
          <span class="caption dim">{{ summary(agent.resolved || resolveAgentConfig(agent.config, globalConfig), agent) }}</span>
        </button>
        <div v-else class="profile-card__info grow"><strong>{{ agent.name }}</strong><span v-if="agent.description" class="caption dim">{{ agent.description }}</span></div>
        <span v-if="isAdmin && defaultId === agent.id" class="chip chip--accent">Default</span>
        <div v-if="!agent.system" class="profile-card__actions">
        <button class="btn btn--icon btn--sm profile-card__visibility" type="button" :aria-label="visibilityLabel(agent)"
          :aria-disabled="!store.agentNavigation.visibilityLoaded || visibilitySaving.has(agent.id)" @click="toggleVisibility(agent)">
          <span class="material-icons" aria-hidden="true">{{ store.agentNavigation.hiddenIds.has(agent.id) ? 'visibility_off' : 'visibility' }}</span>
          <q-tooltip>{{ visibilityLabel(agent) }}</q-tooltip>
        </button>
        <SettingsActionsMenu v-if="isAdmin" :label="`Actions for ${agent.name}`">
          <q-item clickable v-close-popup :aria-label="`Make ${agent.name} the default agent`" :disable="busy || defaultId === agent.id" @click="makeDefault(agent.id)"><q-item-section>Use for new chats</q-item-section></q-item>
          <q-item clickable v-close-popup :aria-label="`Duplicate ${agent.name}`" :disable="busy" @click="open(agent, true)"><q-item-section>Duplicate agent</q-item-section></q-item>
          <q-item clickable v-close-popup :aria-label="`Delete ${agent.name}`" :disable="busy" @click="remove(agent)"><q-item-section>Delete agent</q-item-section></q-item>
        </SettingsActionsMenu>
        </div>
      </article>
    </div>
  </section>
</template>

<script setup>
import SettingsActionsMenu from './SettingsActionsMenu.vue'
import SettingsPageHeader from './SettingsPageHeader.vue'
import SettingsSaveBar from './SettingsSaveBar.vue'
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'
import { useQuasar } from 'quasar'
import { account } from '../../auth-session.js'
import { AGENT_EDITOR_SECTIONS, agentDraftChanges, agentEditorSection } from '../../settings-edit'
import { useSettingsLeaveGuard } from '../../settings-leave-guard'
import { useSettingsEditor } from '../../settings-destination.js'
import { tierLabelForId } from '../../model-tiers'
import AgentConfigFields from './AgentConfigFields.vue'
import ToolExposure from './ToolExposure.vue'
import { copyToolExposure, exposureLabel } from '../../tool-exposure.js'
import AgentDream from './AgentDream.vue'
import AgentAvatar from '../AgentAvatar.vue'
import AgentPackages from './AgentPackages.vue'
import { api } from '../../api'
import { actions, store } from '../../store'
import { copyConfig, globalChatConfig, resolveAgentConfig, toolLabel, projectLabel } from '../../agent-config'

const $q = useQuasar()
const isAdmin = computed(() => account.user?.role === 'admin')
const visibilitySaving = reactive(new Set())
function visibilityLabel (agent) {
  return `${store.agentNavigation.hiddenIds.has(agent.id) ? 'Show' : 'Hide'} ${agent.name} for me`
}
async function toggleVisibility (agent) {
  if (!store.agentNavigation.visibilityLoaded || visibilitySaving.has(agent.id)) return
  visibilitySaving.add(agent.id)
  try {
    await actions.setAgentVisibility(agent.id, !store.agentNavigation.hiddenIds.has(agent.id))
  } catch (failure) {
    $q.notify({ type: 'negative', message: failure.message })
  } finally {
    visibilitySaving.delete(agent.id)
  }
}
const route = useRoute(), router = useRouter()
const editing = ref(false), query = ref(''), reviewOpen = ref(false), notice = ref(''), dream = ref(null)
const baseline = ref({ name: '', description: '', image: '', config: {}, allowed_subagents: [] })
const changes = computed(() => agentDraftChanges(baseline.value, draft))
const dirty = computed(() => editing.value && changes.value.length > 0)
const anyDirty = computed(() => dirty.value || Boolean(dream.value?.isDirty))
useSettingsLeaveGuard(anyDirty, 'Discard unsaved agent or memory changes and leave this page?', computed(() => busy.value || dreamBusy.value || packageBusy.value), { destination: true })
onBeforeRouteUpdate((to, from) => {
  if (to.params.tab !== from.params.tab || to.params.destination !== from.params.destination || to.query.edit === from.query.edit) return true
  if (busy.value || dreamBusy.value || packageBusy.value) return false
  if (!anyDirty.value) return true
  return window.confirm('Discard this agent’s unsaved changes?')
})
watch(dirty, value => { if (value) notice.value = '' })
useSettingsEditor(editing, 'Saved agents', () => close())
const busy = ref(false), packageBusy = ref(false), dreamBusy = ref(false)
const error = ref('')
const showSystemAgents = ref(false), systemLoading = ref(false), systemSaving = ref(false), systemError = ref('')
const sectionMenu = ref(null), sectionTrigger = ref(null)
let editorOpener = null
const draft = reactive({ id: null, system: false, model_source: null, name: '', chat_list_name: '', description: '', image: '', config: {}, allowed_subagents: [] })
const editorSections = computed(() => AGENT_EDITOR_SECTIONS.filter(({ key }) =>
  !(draft.system && ['delegation', 'dream'].includes(key)) && !(draft.model_source && key === 'advanced')))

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
const delegatableAgents = computed(() => agents.value.filter(agent => !agent.system))
const filteredAgents = computed(() => agents.value.filter(agent => (!agent.system || showSystemAgents.value) && `${agent.name} ${agent.description || ''}`.toLowerCase().includes(query.value.trim().toLowerCase())))
const defaultId = computed(() => store.catalog.default_agent_id ?? null)
const globalConfig = computed(() => globalChatConfig(store.catalog))
const accessTab = ref('tools')
const effectiveTools = computed(() => Object.hasOwn(draft.config, 'tools') ? draft.config.tools : globalConfig.value.tools)
function setExposure (policy) {
  if (policy) draft.config.tool_exposure = policy
  else delete draft.config.tool_exposure
}
const editorDefaults = computed(() => draft.model_source ? { ...globalConfig.value, model: null, reasoning_effort: null } : globalConfig.value)
function modelSourceLabel (agent) {
  return agent.model_source === 'chat' ? 'Chat model' : agent.model_source === 'agent' ? 'Reflecting agent’s model' : ''
}
function summary (config, agent = {}) {
  const model = store.catalog.models?.find(item => item.id === config.model)?.name || config.model?.split('/').pop() || 'No model'
  if (agent.model_source) return agent.config?.model ? model : modelSourceLabel(agent)
  return `${model} · ${toolLabel(config.tools)} · ${projectLabel(config.project_ids)}${config.packages?.length ? ` · ${config.packages.length} packages` : ''}`
}
function open (agent = null, duplicate = false, opener = null) {
  if (packageBusy.value || dreamBusy.value) return
  if (editing.value && anyDirty.value && !window.confirm('Discard unsaved changes and edit another agent?')) return
  error.value = notice.value = ''
  accessTab.value = 'tools'
  Object.assign(draft, {
    id: duplicate ? null : agent?.id ?? null,
    system: duplicate ? false : Boolean(agent?.system),
    model_source: duplicate ? null : agent?.model_source ?? null,
    name: agent ? `${agent.name}${duplicate ? ' copy' : ''}`.slice(0, 80) : '',
    chat_list_name: duplicate ? '' : agent?.chat_list_name || '',
    description: agent?.description || '', image: agent?.image || '', config: copyConfig(agent?.config || {}),
    allowed_subagents: [...(agent?.allowed_subagents || [])].filter(id => delegatableAgents.value.some(item => item.id === id))
  })
  baseline.value = JSON.parse(JSON.stringify({ ...draft, name: duplicate ? '' : draft.name }))
  if (!agent) baseline.value = { name: '', description: '', image: '', config: {}, allowed_subagents: [] }
  imageGeneration++; imageBusy.value = false; imageError.value = ''
  editorOpener = opener?.getAttribute('aria-label') || null
  editing.value = true
  nextTick(() => {
    if (!route.hash || route.hash === '#agent-profiles') document.querySelector('.profile-editor [data-settings-heading]')?.focus()
    else revealSetting(route.hash.slice(1))
  })
}
// Rail context menus can open a specific agent, even before discovery finishes.
watch([() => route.query.edit, () => store.catalogLoaded], ([id, loaded]) => {
  if (isAdmin.value && loaded && typeof id === 'string') {
    const agent = agents.value.find(agent => agent.id === id)
    if (agent) open(agent)
  }
}, { immediate: true })
function discardAgent () {
  if (!draft.id) return close(true)
  const saved = JSON.parse(JSON.stringify(baseline.value))
  const id = draft.id
  Object.assign(draft, { ...saved, id, system: Boolean(saved.system) })
  imageGeneration++; imageBusy.value = false; imageError.value = ''; error.value = ''
  notice.value = 'Draft discarded.'
}
function close (force = false) {
  if ((busy.value && force !== true) || packageBusy.value || dreamBusy.value) return
  if (force !== true && anyDirty.value && !window.confirm('Discard unsaved agent or memory changes?')) return
  imageGeneration++; imageBusy.value = false; editing.value = false; reviewOpen.value = false; error.value = ''
  nextTick(() => {
    const row = [...document.querySelectorAll('.profiles .profile-card__open')].find(button => button.getAttribute('aria-label') === editorOpener)
    ;(row || document.querySelector('.profiles [data-settings-heading]'))?.focus()
    editorOpener = null
  })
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
    const body = { name: draft.name.trim(), chat_list_name: draft.chat_list_name, description: draft.description, image: draft.image, config: draft.config, allowed_subagents: draft.allowed_subagents }
    const saved = draft.id ? await api.updateAgent(draft.id, body) : await api.createAgent(body)
    draft.id = saved.id // A failed refresh must not make a retry create a duplicate.
    actions.syncAgentCatalog({ agents: [...agents.value.filter(agent => agent.id !== saved.id), saved].sort((a, b) => a.name.localeCompare(b.name)) })
    Object.assign(draft, { id: saved.id, name: saved.name, chat_list_name: saved.chat_list_name || '', description: saved.description || '', image: saved.image || '', config: copyConfig(saved.config || {}), allowed_subagents: [...(saved.allowed_subagents || [])] })
    baseline.value = JSON.parse(JSON.stringify(draft))
    notice.value = draft.system ? 'Agent saved. Changes apply to the next task.' : 'Agent saved. Existing chats keep their configuration; delegation permissions apply to their next call.'
    if (!dream.value?.isDirty) {
      busy.value = false
      close(true)
    }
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
  if (!editing.value || id === 'agent-profiles') return
  const accessTarget = /^agent-config-(tool-exposure|tools|projects)$/.exec(id)?.[1]
  if (accessTarget) {
    accessTab.value = accessTarget === 'tool-exposure' ? 'exposure' : accessTarget
    if (!document.getElementById(id)?.getClientRects().length) nextTick(() => {
      document.getElementById(id)?.scrollIntoView?.({ block: 'center' })
    })
    return
  }
  if (!document.getElementById(id)?.getClientRects().length) jumpTo(id.startsWith('agent-dream') ? 'dream' : id.startsWith('agent-editor-panel-') ? id.slice(19) : agentEditorSection(id))
}
function jumpFromMenu (key, event) {
  sectionMenu.value?.hide(event)
  // Do not wait for the exit animation: its callback could steal focus and
  // scroll after the user has already moved on to another control.
  jumpTo(key)
}
function restoreSectionTrigger () {
  if (document.activeElement === document.body) sectionTrigger.value?.focus({ preventScroll: true })
}
function jumpToActions () {
  const footer = document.getElementById('agent-form-actions')
  footer?.scrollIntoView({ block: 'center' })
  footer?.querySelector('button[type="submit"]')?.focus({ preventScroll: true })
}
function jumpTo (key) {
  const target = document.getElementById(`agent-editor-panel-${key}`)
  target?.focus({ preventScroll: true })
  target?.scrollIntoView?.({ block: 'start' })
}
watch(() => route.hash, hash => { if (hash) nextTick(() => revealSetting(hash.slice(1))) })
function changeLabel (change, side) {
  const value = change[side]
  if (change.key === 'tool_exposure') {
    const policy = copyToolExposure(value)
    const groups = Object.keys(policy.groups).length, tools = Object.keys(policy.tools).length
    const summary = [`${exposureLabel(policy.default)} by default`]
    if (groups) summary.push(`${groups} group ${groups === 1 ? 'override' : 'overrides'}`)
    if (tools) summary.push(`${tools} tool ${tools === 1 ? 'override' : 'overrides'}`)
    return summary.join(' · ')
  }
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
.profile-editor__pending { color: var(--warning); }
.profile-editor__main { min-width: 0; max-width: 40rem; }
.profile-editor__main h3 { margin: 0 0 14px; font-size: 1rem; font-weight: 600; }
.profile-editor__main :deep(.config-fields) { grid-template-columns: minmax(0, 1fr); }
.profile-editor__main section[id^='agent-editor-panel-'] { scroll-margin-block: var(--space-3); padding-block-start: var(--space-4); margin-block-start: var(--space-5); border-top: 1px solid var(--border); }
.profile-editor__main #agent-editor-panel-identity { margin-block-start: 0; }
.profile-access-tabs { border-bottom: 1px solid var(--border); }
.profile-access-tabs :deep(.q-tab) { min-height: 44px; padding-inline: var(--space-2); }
.profile-access-tabs :deep(.q-tab__label) { font-size: .75rem; }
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
.profile-card__visibility[aria-disabled='true'] { opacity: .55; cursor: default; }
.profile-card__visibility:focus-visible { outline: 2px solid var(--accent); }
@media (pointer: coarse) { .profile-card__visibility { min-width: 44px; min-height: 44px; } }
.profile-editor { min-width: 0; padding: 0; background: transparent; }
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
.settings-review { width: 640px; max-width: calc(100vw - 32px); padding: 24px; border-radius: var(--radius-md); background: var(--surface-panel); color: var(--text); overflow-wrap: anywhere; }
.settings-review h3 { font-size: 1.125rem; margin: 0 0 18px; }
.settings-review dl > div { padding: 12px 0; border-bottom: 1px solid var(--border); }
.settings-review dt { font-size: .75rem; color: var(--text-muted); margin-bottom: 6px; }
.settings-review dd { margin: 0; font-size: .8125rem; }
.settings-review p { line-height: 1.7; margin: 18px 0; }
@media (max-width: 640px) {
  .profile-card { padding: 12px; }
}
</style>
