<template>
  <div class="composer" data-skin-part="composer" :class="[`composer--${variant}`, { 'composer--focus': focused && !configurationOpen, 'composer--running': running && !configurationOpen, 'composer--configuration': configurationOpen }]">
    <div v-show="!configurationOpen" class="composer__draft" @dragover.prevent @drop.prevent="drop" @paste="paste">
    <div class="composer__editor scroll-y">
    <div v-if="attachments.length" class="composer__attachments">
      <div v-for="image in attachments" :key="image.id" class="composer__attachment">
        <ChatAttachment :attachment="image" />
        <button class="btn btn--icon" type="button" :disabled="busy" :aria-label="`Remove ${image.name}`" @click="removeImage(image)">
          <span class="material-icons" aria-hidden="true">close</span>
        </button>
      </div>
    </div>
    <!-- Keep the draft area clean while startup auth is still checking. -->
    <p v-if="!configurationReady && account.user" class="composer__notice caption" role="status">Loading chat defaults…</p>
    <p v-else-if="account.user && !readOnly && !cli && !canSendWithoutModel && !effectiveModelId" class="composer__notice caption" role="status">Choose a model to send a message. If none are listed, connect a model provider in Settings.</p>
    <p v-if="imageError" class="composer__notice caption" role="alert">{{ imageError }}</p>
    <p v-if="voiceNotice" class="composer__notice caption" role="status">{{ voiceNotice }}</p>
    <p v-if="imageSupport !== true && hasImages" class="composer__notice caption" role="status">{{ imageNotice }}</p>
    <div v-if="commandPickerOpen" class="composer__commands">
      <div v-if="commandSuggestions.length" :id="`${commandId}-list`" ref="commandList" class="composer__command-list" role="listbox" aria-label="Chat commands">
        <div v-for="(command, index) in commandSuggestions" :id="`${commandId}-${index}`" :key="command.name"
          class="pick-menu__item composer__command" role="option" :aria-selected="index === activeCommand"
          @mousedown="preserveDraftFocus" @click="chooseCommand(command.name)">
          <strong>/{{ command.name }}</strong><span class="caption muted">{{ command.description || 'Provided by Pi or an installed extension.' }}</span>
        </div>
      </div>
      <p :id="`${commandId}-hint`" class="caption muted composer__command-hint">
        {{ commandSuggestions.length ? '↑↓ Navigate · Enter or Tab to insert · Send to run · Esc to close' : 'No matching chat commands. Escape to dismiss.' }}
      </p>
    </div>
    <!-- Disabling or making the native editor readonly dismisses the IME.
         Freeze edits during preparation without taking away editor focus. -->
    <textarea ref="input" class="composer__input" :value="modelValue" :placeholder="placeholder" aria-label="Message" :readonly="readOnly"
      :rows="variant === 'welcome' && !narrow ? 3 : 1" :aria-disabled="busy || voiceActive || undefined"
      aria-autocomplete="list" :aria-controls="commandSuggestions.length ? `${commandId}-list` : undefined"
      :aria-activedescendant="commandSuggestions[activeCommand] ? `${commandId}-${activeCommand}` : undefined"
      :aria-describedby="commandPickerOpen ? `${commandId}-hint` : undefined"
      @beforeinput="(busy || voiceActive) && $event.preventDefault()" @input="onInput"
      @focus="focused = true" @blur="focused = false" @keydown="onKeydown" />

    </div>
    <input ref="fileInput" type="file" :accept="cli ? IMAGE_TYPES.join(',') : undefined" :disabled="busy || !allowAttachments" multiple hidden @change="chooseFiles" />
    <div class="composer__bar" :inert="readOnly && !showStop && !cli" :class="{ 'composer__bar--paused': readOnly && !showStop && !cli }">
      <button v-if="!textOnly" class="pick pick--icon" type="button" :disabled="busy || !allowAttachments" :title="attachmentNotice" :aria-label="cli ? 'Attach images' : 'Attach files'" @click="fileInput?.click()">
        <span class="material-icons" aria-hidden="true">add</span>
        <q-tooltip>{{ attachmentNotice }}</q-tooltip>
      </button>
      <button v-if="!textOnly && (cli || account.user?.role === 'admin')" ref="configurationToggle" class="pick pick--icon composer__config-toggle" type="button"
        aria-label="Chat configuration" :aria-expanded="configurationOpen" :aria-controls="configurationId"
        :disabled="voiceActive" @click="openConfiguration">
        <span class="material-icons" aria-hidden="true">tune</span>
        <span v-if="customConfiguration && !configurationOpen" class="composer__configured" aria-label="Custom configuration" />
        <q-tooltip>Chat settings · model, reasoning, tools, projects & extensions{{ customConfiguration ? ' · customized' : '' }}</q-tooltip>
      </button>
      <button v-if="!configurationOpen && (cli || account.user?.role === 'admin' || variant === 'welcome')" class="pick composer__quick-agent" type="button" aria-label="Select agent" :aria-description="`Current agent: ${profileLabel}`"
        :disabled="Boolean(cli) || configurationBusy || configurationSaving || voiceActive || !configurationReady" :aria-haspopup="cli ? undefined : 'menu'">
        <AgentAvatar :agent="selectedAgent" class="composer__agent-avatar" />
        <span class="composer__quick-agent-label truncate">{{ profileLabel }}</span>
        <span v-if="!cli" class="material-icons pick__caret" aria-hidden="true">expand_more</span>
        <AgentPicker v-if="!cli" :model-value="agentId" :customized="customConfiguration" @update:model-value="$emit('update:agentId', $event)" />
        <q-tooltip>{{ profileLabel }} · {{ cli ? 'set by the CLI session' : 'change agent or reset defaults' }}</q-tooltip>
      </button>
      <div v-if="$slots.target" class="composer__target"><slot name="target" :disabled="voiceActive || configurationOpen" :compact="narrow" /></div>
      <span class="grow" />
      <div class="composer__actions" :class="{ 'composer__actions--recording': voiceActive, 'composer__bar--paused': cli && readOnly && !showStop }">
      <VoiceControl v-if="!readOnly" v-model="voiceDraft" :disabled="configurationBusy || !configurationReady" :language="preferences.dictationLanguage"
        @active="voiceActive = $event" @notice="voiceNotice = $event" />
      <span class="composer__divider" aria-hidden="true" />
      <button type="button" :class="showStop ? 'composer__stop' : ['composer__send', { 'composer__send--busy': busy }]"
        :aria-label="showStop ? 'Stop response' : running ? 'Queue message' : 'Send message'"
        :disabled="showStop ? stopping : !canSubmit" @mousedown="preserveDraftFocus" @click="showStop ? $emit('stop') : submit()">
        <span class="material-icons" aria-hidden="true">{{ showStop ? 'stop' : busy && variant !== 'welcome' ? 'more_horiz' : running ? 'playlist_add' : 'arrow_upward' }}</span>
        <!-- Touch tooltips clear the native editor selection on pointerenter,
             before mousedown, which can dismiss the keyboard without a blur. -->
        <q-tooltip v-if="!focused"><template v-if="showStop">{{ stopping ? 'Stopping response' : 'Stop response' }}</template><template v-else>{{ running ? 'Queue message' : 'Send message' }} · {{ preferences.sendShortcut === 'enter' ? 'Enter' : '⌘ / Ctrl + Enter' }}</template></q-tooltip>
      </button>
      </div>
    </div>
    </div>

    <section v-if="configurationOpen" :id="configurationId" class="composer__configuration" data-skin-part="chat-configuration"
      :aria-labelledby="`${configurationId}-title`" @keydown.esc.stop="closeConfiguration">
      <header class="composer__configuration-head">
        <div>
          <h2 :id="`${configurationId}-title`">Chat preferences</h2>
          <p v-if="cli">{{ cli.device_name || cli.runtime?.device_host || 'CLI device' }} · {{ cliStatus }}</p>
          <p v-else>All settings for this chat, in one place.</p>
        </div>
        <button ref="configurationClose" class="pick pick--icon" type="button" aria-label="Close chat preferences" @click="closeConfiguration">
          <span class="material-icons" aria-hidden="true">close</span>
        </button>
      </header>
      <div class="composer__configuration-body scroll-y">
      <div class="composer__profile">
        <button class="pick composer__profile-picker" type="button" aria-label="Select agent" :disabled="Boolean(cli) || configurationBusy">
          <AgentAvatar :agent="selectedAgent" class="composer__agent-avatar" /><span class="truncate">{{ profileLabel }}</span>
          <span v-if="!cli" class="material-icons pick__caret" aria-hidden="true">expand_more</span>
          <AgentPicker v-if="!cli" :model-value="agentId" @update:model-value="$emit('update:agentId', $event)" />
        </button>
        <span v-if="customConfiguration" class="caption dim">{{ profileDefaults ? 'Customized' : 'Agent removed' }}</span>
        <button v-if="customConfiguration && profileDefaults" class="pick pick--icon" type="button" aria-label="Reapply agent defaults" :disabled="configurationBusy" @click="$emit('update:agentId', agentId)">
          <span class="material-icons" aria-hidden="true">restart_alt</span><q-tooltip>Reapply this agent's current settings</q-tooltip>
        </button>
      </div>
      <div class="composer__options">
        <div class="composer__option">
          <span class="composer__option-label">Model</span>
          <button class="pick" type="button" :disabled="configurationBusy || cliModelLocked" aria-label="Select model">
            <span class="material-icons pick__icon" aria-hidden="true">memory</span>
            <span class="truncate">{{ shortModel }}</span>
            <span v-if="!cliModelLocked" class="material-icons pick__caret" aria-hidden="true">expand_more</span>
            <ModelPicker v-if="!cliModelLocked" :model-value="cli ? cli.runtime?.model : model" :models="cliSelectableModels" @select="selectModel" />
            <q-tooltip>Model for this chat</q-tooltip>
          </button>
        </div>
        <div class="composer__option">
          <span class="composer__option-label">Environment</span>
          <button class="pick" type="button" aria-label="Select agent set" :disabled="Boolean(cli) || configurationBusy">
            <span class="material-icons pick__icon" aria-hidden="true">smart_toy</span>
            <span class="truncate">{{ cli ? 'Local CLI' : agentSet || 'default' }}</span>
            <span v-if="!cli" class="material-icons pick__caret" aria-hidden="true">expand_more</span>
            <q-menu v-if="!cli" anchor="top left" self="bottom left" class="pick-menu">
              <div class="pick-menu__label section-label">Agent set</div>
              <button v-for="set in agentSets" :key="set.name" v-close-popup class="pick-menu__item" @click="$emit('update:agentSet', set.name)">
                <span class="grow truncate">{{ set.name }}</span><span v-if="!set.ready" class="chip chip--warning">building</span>
                <span v-if="set.name === agentSet" class="material-icons pick-menu__check" aria-hidden="true">check</span>
              </button>
            </q-menu>
            <q-tooltip>Container environment for this chat</q-tooltip>
          </button>
        </div>
        <div class="composer__option">
          <span class="composer__option-label">Reasoning</span>
          <ReasoningPicker :model-value="cli ? cli.runtime?.reasoning || null : reasoningEffort" :capabilities="selectedModel" :explicit="Boolean(cli)"
            :busy="configurationBusy || Boolean(cli && !cliEditable)" @update:model-value="selectReasoning" />
        </div>
        <div class="composer__option">
          <span class="composer__option-label">Tools</span>
          <button class="pick" :class="{ 'pick--quiet': !toolCount }" type="button" aria-label="Select tools" :disabled="Boolean(cli) || configurationBusy">
            <span class="material-icons pick__icon" aria-hidden="true">extension</span><span class="truncate">{{ cli ? cliToolLabel : toolLabel }}</span>
            <span v-if="!cli" class="material-icons pick__caret" aria-hidden="true">expand_more</span>
            <ToolPicker v-if="!cli" :model-value="tools" @update:model-value="$emit('update:tools', $event)" />
            <q-tooltip>MCP tools this chat may call</q-tooltip>
          </button>
        </div>
        <div class="composer__option">
          <span class="composer__option-label">Projects</span>
          <button class="pick" type="button" aria-label="Select projects" :class="{ 'pick--quiet': !projectIds.length }" :disabled="Boolean(cli) || configurationBusy">
            <span class="material-icons pick__icon" aria-hidden="true">folder_open</span>
            <span class="truncate">{{ cli ? 'Local files' : projectIds.length ? `${projectIds.length} project${projectIds.length === 1 ? '' : 's'}` : 'Projects' }}</span>
            <span v-if="!cli" class="material-icons pick__caret" aria-hidden="true">expand_more</span>
            <ProjectPicker v-if="!cli" :model-value="projectIds" @update:model-value="$emit('update:projectIds', $event)" />
            <q-tooltip>Writable projects for the next message</q-tooltip>
          </button>
        </div>
        <div class="composer__option">
          <span class="composer__option-label">Extensions</span>
          <button class="pick" type="button" aria-label="Select extensions" :class="{ 'pick--quiet': !packages.length }" :disabled="Boolean(cli) || configurationBusy || configurationSaving">
            <span class="material-icons pick__icon" aria-hidden="true">widgets</span>
            <span class="truncate">{{ cli ? 'CLI managed' : packages.length ? `${packages.length} selected` : 'Extensions' }}</span>
            <span v-if="!cli" class="material-icons pick__caret" aria-hidden="true">expand_more</span>
            <PackagePicker v-if="!cli" :model-value="packages" :disabled="configurationBusy || configurationSaving" @update:model-value="$emit('update:packages', $event)" />
            <q-tooltip>Extensions, skills and prompts for the next message</q-tooltip>
          </button>
        </div>
      </div>
      <p v-if="!configurationReady" class="composer__configuration-notice caption" role="status">Loading chat defaults…</p>
      <p v-if="cliSettingsNotice" class="composer__configuration-notice caption" role="status">{{ cliSettingsNotice }}</p>
      <p v-else-if="imageSupport !== true" class="composer__configuration-notice caption" role="status">{{ imageNotice }}</p>
      <div class="composer__configuration-foot"><span>{{ meter.label }}</span><RouterLink v-if="!cli" to="/settings/workspace">Workspace preferences<span class="material-icons" aria-hidden="true">arrow_outward</span></RouterLink></div>
      </div>
    </section>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, useId, watch } from 'vue'
import ModelPicker from './ModelPicker.vue'
import VoiceControl from './VoiceControl.vue'
import AgentPicker from './AgentPicker.vue'
import AgentAvatar from './AgentAvatar.vue'
import { agentConfig, sameConfig } from '../agent-config'
import { tierLabelForId } from '../model-tiers'
import ReasoningPicker from './ReasoningPicker.vue'
import ChatAttachment from './ChatAttachment.vue'
import { addAttachments, IMAGE_TYPES, isImage } from '../attachments'
import ToolPicker from './ToolPicker.vue'
import ProjectPicker from './ProjectPicker.vue'
import PackagePicker from './PackagePicker.vue'
import { store } from '../store'
import { preferences } from '../preferences'
import { account } from '../auth-session.js'
import { contextMeter, modelContextWindow } from '../context'

const props = defineProps({
  modelValue: { type: String, default: '' }, attachments: { type: Array, default: () => [] },
  agentId: { type: String, default: null }, agentName: { type: String, default: '' },
  readOnly: Boolean, cli: { type: Object, default: null }, cliDeliveryPending: Boolean, textOnly: Boolean, sendDisabled: Boolean, agentCustomized: Boolean, systemPrompt: { type: String, default: '' },
  agentSet: { type: String, default: '' }, model: { type: String, default: '' },
  reasoningEffort: { type: String, default: null }, tools: { type: Array, default: null },
  toolExposure: { type: Object, default: null },
  packages: { type: Array, default: () => [] }, commands: { type: Array, default: () => [] },
  projectIds: { type: Array, default: () => [] }, busy: { type: Boolean, default: false },
  running: { type: Boolean, default: false }, stopping: { type: Boolean, default: false },
  context: { type: Object, default: null }, variant: { type: String, default: 'docked' },
  placeholder: { type: String, default: 'Message…' }, configurationReady: { type: Boolean, default: true }, configurationSaving: Boolean, canSendWithoutModel: Boolean
})
const emit = defineEmits(['update:attachments', 'update:modelValue', 'update:agentId', 'update:agentSet', 'selectModel', 'update:reasoningEffort', 'update:tools', 'update:projectIds', 'update:packages', 'selectCliSettings', 'send', 'stop'])
const input = ref(null)
const focused = ref(false)
const narrowMedia = typeof window !== 'undefined' && window.matchMedia ? window.matchMedia('(max-width: 900px)') : null
const narrow = ref(Boolean(narrowMedia?.matches))
const updateNarrow = event => { narrow.value = event.matches }
onMounted(() => narrowMedia?.addEventListener('change', updateNarrow))
onUnmounted(() => narrowMedia?.removeEventListener('change', updateNarrow))
const fileInput = ref(null)
const imageError = ref('')
const voiceActive = ref(false)
const voiceNotice = ref('')
const voiceDraft = computed({ get: () => props.modelValue, set: value => { emit('update:modelValue', value); nextTick(resizeInput) } })
function resizeInput () {
  if (!input.value) return
  input.value.style.height = 'auto'
  input.value.style.height = `${Math.min(220, input.value.scrollHeight)}px`
}
const configurationId = useId()
// Preferences replace this composer's draft in place, never carried into other chats.
const configurationOpen = ref(false)
const selectedAgent = computed(() => store.catalog.agents?.find(agent => agent.id === props.agentId) || null)
const configurationToggle = ref(null)
const configurationClose = ref(null)
function openConfiguration () {
  if (voiceActive.value || (props.readOnly && !props.cli)) return
  configurationOpen.value = true
  nextTick(() => configurationClose.value?.focus({ preventScroll: true }))
}
function closeConfiguration () {
  configurationOpen.value = false
  nextTick(() => configurationToggle.value?.focus({ preventScroll: true }))
}
const profileDefaults = computed(() => agentConfig(store.catalog, props.agentId))
const profileLabel = computed(() => {
  if (props.cli) return props.agentName || profileDefaults.value?.agent_name || 'Default agent'
  return props.agentId ? profileDefaults.value?.agent_name || props.agentName || 'Removed agent' : 'Global defaults'
})
const customConfiguration = computed(() => !props.cli && (props.agentCustomized || !sameConfig(profileDefaults.value, {
  agent_set: props.agentSet || 'default', model: props.model || store.catalog.default_model,
  reasoning_effort: props.reasoningEffort, tools: props.tools, tool_exposure: props.toolExposure,
  project_ids: props.projectIds, packages: props.packages, system_prompt: props.systemPrompt
})))
const cliModels = computed(() => props.cli ? (props.cli.runtime?.models ?? []).map(model => ({
  id: model.id, name: model.name, gateway: 'CLI', provider: model.id.split('/')[0],
  supports_images: model.images, reasoning_efforts: model.efforts
})) : null)
const cliStatus = computed(() => !props.cli?.connected ? 'Offline' : props.cli.browser_enabled ? 'Connected' : 'Browser prompts off')
const cliToolLabel = computed(() => props.cli?.runtime ? props.cli.runtime.tools.join(', ') || 'No tools' : 'Not reported')
const cliSettingsPending = computed(() => props.cli?.selection_pending || props.configurationSaving)
const cliEditable = computed(() => Boolean(props.cli?.connected && props.cli.browser_enabled && props.cli.runtime_current &&
  !props.readOnly && !cliSettingsPending.value && !props.running && !props.busy && !props.cliDeliveryPending))
const cliSelectableModels = computed(() => cliModels.value?.filter(model => model.reasoning_efforts.length) ?? null)
const cliModelLocked = computed(() => Boolean(props.cli && (!cliEditable.value ||
  !cliSelectableModels.value.some(model => model.id !== props.cli.runtime?.model))))
const cliSettingsNotice = computed(() => {
  if (!props.cli) return ''
  if (!props.cli.connected) return props.cli.runtime ? 'Last reported settings from this CLI.' : 'No settings were reported by this CLI.'
  if (!props.cli.browser_enabled) return 'Change model and reasoning in the terminal.'
  if (!props.cli.runtime_current) return 'Update and reconnect the CLI to change its live settings.'
  if (cliSettingsPending.value) return 'Waiting for the CLI to apply changes…'
  if (props.cli.selection_error) return 'The CLI could not apply those settings. Try again or use the terminal.'
  if (!cliEditable.value) return 'The CLI must be idle to change model or reasoning.'
  return ''
})
function selectModel (selection) {
  if (!props.cli) return emit('selectModel', selection)
  const efforts = cliModels.value.find(model => model.id === selection.model)?.reasoning_efforts ?? []
  const current = props.cli.runtime?.reasoning
  selectCliSettings(selection.model, efforts.includes(current) ? current : efforts.includes('off') ? 'off' : efforts[0])
}
function selectReasoning (effort) {
  if (!props.cli) return emit('update:reasoningEffort', effort)
  selectCliSettings(props.cli.runtime?.model, effort)
}
function selectCliSettings (model, reasoning) {
  if (!cliEditable.value || !cliModels.value.find(item => item.id === model)?.reasoning_efforts.includes(reasoning)) return
  if (model === props.cli.runtime?.model && reasoning === props.cli.runtime?.reasoning) return
  emit('selectCliSettings', { model, reasoning })
}
const selectedModel = computed(() => {
  if (props.cli) return cliModels.value.find(model => model.id === props.cli.runtime?.model)
  const id = props.model || store.catalog.default_model
  return (store.catalog.model_tiers || []).find(t => t.id === id) || store.catalog.models?.find(m => m.id === id)
})
const cliImages = computed(() => Boolean(props.cli?.runtime_current && !props.readOnly && selectedModel.value?.supports_images))
const allowAttachments = computed(() => !props.textOnly && (!props.cli || cliImages.value))
const imageSupport = computed(() => props.cli ? cliImages.value : selectedModel.value?.supports_images)
const hasImages = computed(() => props.attachments.some(isImage))
const hasDraft = computed(() => Boolean(props.modelValue.trim() || props.attachments.length))
const showStop = computed(() => props.running && (props.cli || !hasDraft.value))
// Preparing a new chat gates server-dependent actions, never typing or attachments.
const configurationBusy = computed(() => props.busy)
const effectiveModelId = computed(() => props.model || store.catalog.default_model)
const canSubmit = computed(() => !props.sendDisabled && !props.readOnly && !voiceActive.value && !configurationBusy.value && props.configurationReady && ((props.cli || props.textOnly) ? !props.running && (cliImages.value ? hasDraft.value && props.attachments.every(isImage) : Boolean(props.modelValue.trim()) && !props.attachments.length) : (Boolean(effectiveModelId.value) || props.canSendWithoutModel) && hasDraft.value && !(hasImages.value && imageSupport.value === false)))
const imageNotice = computed(() => {
  if (props.cli && !cliImages.value) return 'Images require a connected CLI using an image-capable model.'
  if (imageSupport.value === true) return selectedModel.value?.image_support_reason || 'Image input supported.'
  if (imageSupport.value === false) return `${selectedModel.value?.image_support_reason || 'Image input is unavailable for this model/API route.'} Choose another model${hasImages.value ? ' or remove the images' : ''}.`
  return 'Image support unverified for this model/API route. Images may not be understood.'
})
const attachmentNotice = computed(() => props.cli ? (cliImages.value ? 'Paste, drop or attach images · up to 4, 5 MiB each.' : imageNotice.value) : `Paste, drop or attach files · up to 4, 5 MiB each.${imageSupport.value === true ? '' : ` ${imageNotice.value} Other files remain available.`}`)
function attach (files) {
  if (props.busy || !allowAttachments.value || !files?.length) return
  if (props.cli && !Array.from(files).every(isImage)) { imageError.value = 'Only images can be attached to a CLI chat.'; return }
  if (imageSupport.value === false && Array.from(files).some(isImage)) { imageError.value = imageNotice.value; return }
  try { emit('update:attachments', addAttachments(props.attachments, files)); imageError.value = '' }
  catch (error) { imageError.value = error.message }
}
function chooseFiles (event) { attach(event.target.files); event.target.value = '' }
function drop (event) { if (!props.readOnly) attach(event.dataTransfer.files) }
function paste (event) {
  if (props.readOnly) return
  const files = Array.from(event.clipboardData?.items || []).filter(item => item.kind === 'file').map(item => item.getAsFile()).filter(Boolean)
  if (!files.length) return
  event.preventDefault()
  attach(files)
}
function removeImage (image) {
  emit('update:attachments', props.attachments.filter(item => item.id !== image.id))
  imageError.value = ''
  // Synced drafts on another device may still reference this upload. Removing
  // it from this composer must not destroy their attachment bytes.
}
const agentSets = computed(() => store.catalog.agent_sets || [])
const allTools = computed(() => store.catalog.tools || [])
const toolCount = computed(() => props.tools === null ? allTools.value.length : props.tools.length)
const toolLabel = computed(() => props.tools === null ? `${allTools.value.length} tools` : `${props.tools.length}/${allTools.value.length} tools`)
const meter = computed(() => contextMeter(props.context, modelContextWindow(store.catalog, props.context?.model || props.cli?.runtime?.model || props.model)))
const shortModel = computed(() => {
  if (props.cli) return selectedModel.value?.name || props.cli.runtime?.model || 'Not reported'
  return selectedModel.value?.name || tierLabelForId(effectiveModelId.value, store.catalog.model_tiers) || (effectiveModelId.value || 'Choose model').split('/').pop()
})
const commandId = useId()
const commandList = ref(null)
const activeCommand = ref(0)
const commandsDismissed = ref(false)
const commandPickerOpen = computed(() => !props.readOnly && !props.cli && !props.textOnly && !props.busy && !voiceActive.value && !commandsDismissed.value && /^\/[^\s]*$/.test(props.modelValue))
const chatCommands = computed(() => [
  { name: 'compact', description: 'Summarize older context without deleting history. Optionally add what to keep.' },
  ...props.commands.filter(command => !['compact', 'llama'].includes(command.name)).map(command => command.name === 'mcp'
    ? { ...command, description: 'Show Pi’s MCP status. To manage hosted connections, go to Settings → Tool connections.' }
    : command)
])
const commandSuggestions = computed(() => commandPickerOpen.value
  ? chatCommands.value.filter(command => command.name.startsWith(props.modelValue.slice(1))) : [])
watch(() => props.modelValue, () => { commandsDismissed.value = false; activeCommand.value = 0 })
watch(commandSuggestions, () => { activeCommand.value = 0 })
function chooseCommand (name) {
  emit('update:modelValue', `/${name} `)
  input.value?.focus({ preventScroll: true })
  nextTick(() => { input.value?.setSelectionRange(props.modelValue.length, props.modelValue.length); resizeInput() })
}
function onInput (event) {
  // IME/autofill input is not always preceded by a cancelable beforeinput.
  if (props.busy || voiceActive.value) { event.target.value = props.modelValue; return }
  emit('update:modelValue', event.target.value)
  event.target.style.height = 'auto'
  event.target.style.height = `${Math.min(220, event.target.scrollHeight)}px`
}
function onKeydown (event) {
  if (event.isComposing || event.keyCode === 229) return
  const modifier = event.ctrlKey || event.metaKey
  if (commandPickerOpen.value && !modifier && !event.shiftKey && !event.altKey) {
    if (event.key === 'Escape') {
      event.preventDefault(); event.stopPropagation(); commandsDismissed.value = true
      return
    }
    const count = commandSuggestions.value.length
    if (count && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
      event.preventDefault()
      activeCommand.value = (activeCommand.value + (event.key === 'ArrowDown' ? 1 : count - 1)) % count
      nextTick(() => commandList.value?.children[activeCommand.value]?.scrollIntoView({ block: 'nearest' }))
      return
    }
    if (count && (event.key === 'Enter' || event.key === 'Tab')) {
      event.preventDefault(); chooseCommand(commandSuggestions.value[activeCommand.value].name)
      return
    }
  }
  if (event.key !== 'Enter' || event.shiftKey || event.altKey) return
  if (preferences.sendShortcut === 'enter' ? modifier : !modifier) return
  event.preventDefault()
  submit()
}
function preserveDraftFocus (event) {
  // Blurring the draft dismisses the mobile keyboard and can move this button
  // before the tap becomes a click. Cancel mousedown's focus change, not
  // pointerdown/touchstart: Safari suppresses the click when those are canceled.
  // Activation stays on click for canceled gestures and keyboard/accessibility.
  if (event.button === 0 && document.activeElement === input.value) event.preventDefault()
}
function submit () {
  if (!canSubmit.value) return
  emit('send')
  if (input.value) input.value.style.height = 'auto'
}
defineExpose({
  focus: () => (configurationOpen.value ? configurationClose.value : input.value)?.focus()
})
</script>

<style scoped>
.composer__bar--paused { opacity: .58; }
.composer { position: relative; display: flex; flex-direction: column; min-width: 0; min-height: 0; max-height: 100%; border: 1px solid var(--border-strong); border-radius: var(--radius-lg); background: var(--surface-panel); transition: border-color var(--transition), box-shadow var(--transition); }
/* Keep the draft mounted so switching views preserves text, attachments and height. */
.composer__draft, .composer__editor { display: flex; flex-direction: column; min-height: 0; }
.composer__editor > * { flex-shrink: 0; }
.composer--configuration { overflow: hidden; }
.composer--docked .composer__input { min-height: calc(var(--chat-font-size) * 1.6 + 28px); }
.composer--focus { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }
.composer--welcome { border-radius: var(--radius-xl); box-shadow: var(--shadow-sm); }
.composer--running { border-color: var(--agent-color); box-shadow: 0 0 0 1px var(--accent-soft); }
.composer--running.composer--focus { box-shadow: 0 0 0 3px var(--accent-soft); }
/* The running indicator is a border, never an overlay on the text. */
.composer--running::before {
  content: ''; position: absolute; inset: -1px; border-radius: inherit; padding: 2px; pointer-events: none;
  background: conic-gradient(from var(--composer-orbit-angle), transparent 0deg 250deg, var(--agent-color) 300deg, var(--accent-hover) 330deg, transparent 360deg);
  -webkit-mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0); -webkit-mask-composite: xor;
  mask: linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0); mask-composite: exclude;
  animation: composer-light-orbit 4s linear infinite;
}
@keyframes composer-light-orbit { to { --composer-orbit-angle: 360deg; } }
.composer__agent-avatar { --agent-avatar-size: 24px; }
.composer__commands { border-bottom: 1px solid var(--border); padding: 6px; }
.composer__command-list { max-height: 180px; overflow: auto; }
.composer__command { flex-wrap: wrap; column-gap: 8px; row-gap: 2px; cursor: pointer; overflow-wrap: anywhere; }
.composer__command[aria-selected='true'] { background: var(--surface-active); }
.composer__command-hint { margin: 4px 8px 2px; }
.composer__attachments { display: flex; flex-wrap: wrap; gap: 10px; padding: 0 14px; }
.composer__attachment { position: relative; padding-top: 12px; max-width: 150px; }
.composer__attachment > button { position: absolute; right: 0; top: 8px; background: var(--surface-input); }
.composer__notice { margin: 10px 16px; color: var(--warning); }
.composer__input { display: block; width: 100%; max-height: 220px; padding: 16px 18px 10px; border: none; background: none; color: var(--text); font: inherit; font-size: var(--chat-font-size); line-height: 1.6; resize: none; outline: none; overflow-y: auto; }
.composer__input::placeholder { color: var(--text-dim); }
.composer--welcome .composer__input { padding: 22px 22px 12px; }
.composer__bar { display: flex; flex: none; align-items: center; gap: 6px; min-width: 0; padding: 8px 12px 12px; }
.composer__quick-agent { flex: 0 1 200px; }
.composer__quick-agent .composer__agent-avatar { flex: none; }
.composer__target { display: flex; min-width: 0; }
.composer__bar:where(:has(.composer__target)) .composer__quick-agent { flex: 0 1 auto; min-width: 0; }
@media (max-width: 900px) {
  .composer--welcome .composer__quick-agent {
    flex: 0 0 44px;
    min-width: 44px;
    min-height: 44px;
    justify-content: center;
    padding: 0;
  }
  .composer--welcome .composer__quick-agent .composer__agent-avatar { display: inline-flex; --agent-avatar-size: 26px; }
  .composer--welcome .composer__quick-agent > :is(.composer__quick-agent-label, .pick__caret) { display: none; }
  .composer--welcome .composer__target { flex: none; }
}
.pick { display: inline-flex; align-items: center; gap: 6px; min-width: 0; max-width: 250px; min-height: 2rem; padding: 0.25rem 0.5rem; border: 1px solid transparent; border-radius: var(--radius-sm); background: transparent; color: var(--text-muted); font: inherit; font-size: 0.75rem; font-weight: 500; cursor: pointer; transition: background var(--transition), color var(--transition); }
.pick:disabled { opacity: 0.5; cursor: not-allowed; }
.pick:hover:not(:disabled) { background: var(--surface-active); color: var(--text); }
.pick--quiet { color: var(--text-dim); }
.pick--icon, .composer__send, .composer__stop { width: 2.125rem; height: 2rem; }
.pick--icon { position: relative; flex: none; justify-content: center; padding: 0; }
.pick--icon > .material-icons { font-size: 1.1875rem; }
.pick--active { background: var(--accent-soft); color: var(--accent); }
.pick__icon, .pick__caret { flex: none; font-size: 1rem; }
.pick__caret { margin-left: auto; opacity: 0.6; }
.composer__configured { position: absolute; top: 1px; right: 2px; width: 5px; height: 5px; border-radius: 50%; background: var(--accent); }
.composer__actions { display: flex; align-items: center; flex: none; min-height: 40px; padding: 2px; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-hover); transition: border-color var(--transition); }
.composer__actions--recording { border-color: var(--accent); }
.composer__divider { height: 20px; width: 1px; margin: 0 3px; background: var(--border-strong); }
.composer__send, .composer__stop { position: relative; display: grid; place-items: center; flex: none; border: none; border-radius: var(--radius-sm); background: transparent; color: var(--action-text); cursor: pointer; }
.composer__actions .composer__send, .composer__actions .composer__stop { width: 42px; height: 38px; }
.composer__send::before { content: ''; position: absolute; inset: 0; background: var(--action-bg); border-radius: inherit; transition: background var(--transition); }
.composer__send:not(:disabled):hover::before { background: var(--action-hover); }
.composer__send > .material-icons { position: relative; }
.composer__stop { background: var(--danger-soft); color: var(--danger); }
.composer__send:disabled, .composer__stop:disabled { color: var(--text-dim); cursor: default; }
.composer__send:disabled::before { background: var(--surface-active); }
.composer__send .material-icons, .composer__stop .material-icons { font-size: 1.25rem; }
.composer__configuration { display: flex; flex-direction: column; min-width: 0; min-height: 0; max-height: min(480px, calc(var(--app-height) - 120px)); color: var(--text); }
.composer__configuration-head { display: flex; flex: none; align-items: flex-start; justify-content: space-between; gap: 16px; padding: 18px 20px; border-bottom: 1px solid var(--border); }
.composer__configuration-head h2 { margin: 0; font-size: 1rem; font-weight: 600; }
.composer__configuration-head p { margin: 4px 0 0; color: var(--text-dim); font-size: 0.6875rem; }
.composer__configuration-body { min-height: 0; padding: 18px 20px 0; scroll-padding-block: 2px; }
.composer__configuration-notice { margin: 14px 8px 0; color: var(--warning); }
.composer__profile { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; margin: 0 0 14px; }
.composer__profile-picker { max-width: min(280px, 100%); color: var(--text); background: var(--surface-hover); }
.composer__profile > .caption { font-size: 0.625rem; }
.composer__options { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
.composer__option { min-width: 0; }
.composer__option-label { display: block; color: var(--text-dim); font-size: 0.625rem; margin: 0 8px 4px; }
.composer__option > .pick { width: 100%; max-width: none; background: var(--surface-hover); }
.composer__configuration-foot { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 12px; margin: 18px -20px 0; padding: 14px 20px; border-top: 1px solid var(--border); color: var(--text-dim); font-size: 0.625rem; }
.composer__configuration-foot a { display: flex; align-items: center; gap: 4px; color: var(--text-muted); text-decoration: none; }
.composer__configuration-foot .material-icons { font-size: 0.75rem; }
@media (max-width: 1100px) { .composer__options { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 900px) {
  .composer__attachments { flex-wrap: nowrap; overflow-x: auto; overflow-y: hidden; overscroll-behavior-x: contain; gap: 8px; padding: var(--attachment-strip-top, 6px) 10px 0; }
  .composer__attachment { display: flex; align-items: center; flex: none; max-width: 180px; padding: 0; }
  .composer__attachment > button { position: static; background: transparent; }
  .composer__attachment :deep(.chat-image__open img) { height: var(--attachment-preview-size, 48px); }
  .composer__attachment :deep(.chat-file__download) { height: var(--attachment-preview-size, 48px); padding-block: 4px; }
  .composer__attachment :deep(.chat-file__details) { display: block; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
  .composer__attachment :deep(.chat-file__details .caption) { display: block; }
  /* Use app height rather than viewport height: some keyboards overlay the
     viewport and only --app-height shrinks. Keep the editor before previews. */
  .composer--docked .composer__editor { flex: 1 1 auto; }
  .composer--docked .composer__input { order: -1; --editor-budget: clamp(44px, calc(var(--app-height) * .28), 220px); max-height: var(--editor-budget); }
  .composer--docked:has(.composer__attachments) .composer__input { max-height: min(var(--attachment-editor-budget, 220px), var(--editor-budget)); }
}
@media (max-width: 640px) {
  .composer__bar { padding: 6px 8px 10px; gap: 3px; }
  .composer--docked:has(.composer__attachments) .composer__bar { padding-block: var(--attachment-bar-padding, 2px 4px); }
  .composer__bar:has(.composer__actions--recording) > :is(.pick, .composer__target) { display: none; }
  .composer:not(.composer--welcome) .composer__quick-agent .composer__agent-avatar { display: none; }
  .composer__input, .composer--welcome .composer__input { padding: 10px 14px 6px; }
  .composer--docked .composer__input { min-height: 44px; }
  .composer__configuration-head { padding: 14px; }
  .composer__configuration-body { padding: 14px 14px 0; }
  .composer__configuration-foot { margin: 14px -14px 0; padding: 12px 14px; }
  .composer__options { gap: 10px; }
}
@media (max-height: 480px) {
  .composer__configuration-head { align-items: center; padding: 8px 12px; }
  .composer__configuration-head p { display: none; }
}
@media (max-width: 360px) {
  .composer--welcome .composer__bar { gap: 0; padding-inline: 4px; }
}
@media (max-width: 380px) {
  .composer__send, .composer__stop, .pick--icon { width: 32px; }
}
@media (pointer: coarse) {
  .composer__input { font-size: max(16px, var(--chat-font-size)); }
  .pick, .composer__send, .composer__stop { min-height: 44px; }
  .pick--icon, .composer__send, .composer__stop { min-width: 44px; }
}
</style>

<style>
@property --composer-orbit-angle { syntax: '<angle>'; initial-value: 0deg; inherits: false; }
.pick-menu { min-width: 240px; max-width: min(340px, calc(100vw - 24px)); }
.pick-menu__label { padding: 8px 10px 6px; }
.pick-menu__item { display: flex; align-items: center; gap: 8px; width: 100%; padding: 8px 10px; border: none; border-radius: var(--radius-sm); background: none; color: var(--text); font: inherit; font-size: 0.8125rem; text-align: left; cursor: pointer; }
.pick-menu__item:hover { background: var(--surface-hover); }
.pick-menu__check { font-size: 1rem; color: var(--accent-hover); }
</style>
