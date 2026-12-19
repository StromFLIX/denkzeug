<template>
  <div class="cli-session">
    <div class="cli-session__identity">
      <span class="material-icons" aria-hidden="true">terminal</span>
      <div class="cli-session__labels">
        <div class="cli-session__device" :title="deviceLabel">
          <strong>{{ deviceLabel }}</strong>
          <span class="dim"> · {{ status }}</span>
        </div>
        <div class="cli-session__description dim" :title="description">{{ description }}</div>
      </div>
    </div>
    <button class="btn btn--sm" type="button" aria-label="CLI session settings" aria-haspopup="dialog" @click="showSettings">
      <span class="material-icons" aria-hidden="true">tune</span><span class="cli-session__button-label">Settings</span>
    </button>
  </div>
  <q-dialog v-model="open" aria-labelledby="cli-settings-title">
    <div class="cli-settings scroll-y">
      <header class="cli-settings__heading">
        <h2 id="cli-settings-title">CLI session settings</h2>
        <button class="btn btn--icon" type="button" autofocus aria-label="Close CLI session settings" @click="open = false">
          <span class="material-icons" aria-hidden="true">close</span>
        </button>
      </header>
      <dl class="cli-settings__facts">
        <dt>Device</dt><dd>{{ deviceLabel }}<template v-if="runtime?.device_host && runtime.device_host !== cli.device_name"> ({{ runtime.device_host }})</template></dd>
        <dt>Denkzeug host</dt><dd>{{ host }}</dd>
        <dt>Connection</dt><dd>{{ status }} · Browser prompts {{ cli.browser_enabled ? 'enabled' : 'disabled' }}</dd>
        <dt>Agent</dt><dd>{{ agent }}</dd>
        <template v-if="runtime">
          <dt>Tools</dt><dd>{{ runtime.tools.join(', ') || 'None' }}</dd>
          <dt>Tool previews</dt><dd>{{ runtime.tool_previews ? 'Shared with this chat' : 'Not shared' }}</dd>
        </template>
      </dl>
      <form class="cli-settings__form" @submit.prevent="apply">
        <label>Model
          <select v-model="model" aria-label="Model" :disabled="!editable" @change="modelChanged">
            <option v-if="!models.some(item => item.id === model)" :value="model">{{ model || 'Not reported' }}</option>
            <option v-for="item in models" :key="item.id" :value="item.id">{{ item.name }}</option>
          </select>
        </label>
        <label>Reasoning
          <select v-model="reasoning" aria-label="Reasoning" :disabled="!editable">
            <option v-if="!efforts.includes(reasoning)" :value="reasoning">{{ reasoning || 'Not reported' }}</option>
            <option v-for="effort in efforts" :key="effort" :value="effort">{{ effort === 'off' ? 'Off' : effort }}</option>
          </select>
        </label>
        <div class="cli-settings__actions">
          <p class="caption dim" role="status">{{ settingsStatus }}</p>
          <button v-if="cli.runtime_current && cli.browser_enabled" type="submit" class="btn btn--primary btn--sm"
            :disabled="!editable || !changed || !efforts.includes(reasoning)">Apply</button>
        </div>
      </form>
      <p class="caption dim">The device, host, agent and local permissions are tied to this session. Start a new CLI session to change them, or branch to continue on Denkzeug without local files.</p>
      <div v-if="cli.session_id && !cli.connected" class="cli-settings__resume">
        <p class="caption dim">Resume on the original machine with the original device key:</p>
        <code>{{ resume }}</code>
      </div>
    </div>
  </q-dialog>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { server } from '../api'

const props = defineProps({ cli: { type: Object, required: true }, agent: String, busy: Boolean })
const emit = defineEmits(['apply'])
const open = ref(false)
const model = ref('')
const reasoning = ref('')
const runtime = computed(() => props.cli.runtime)
const models = computed(() => runtime.value?.models ?? [])
const host = computed(() => runtime.value?.server_host || new URL(server.url || location.href).host)
const deviceLabel = computed(() => props.cli.device_name || runtime.value?.device_host || 'CLI device')
const activeModel = computed(() => models.value.find(item => item.id === runtime.value?.model))
const description = computed(() => [host.value, props.agent, activeModel.value?.name || runtime.value?.model].filter(Boolean).join(' · '))
const status = computed(() => props.cli.connected ? props.cli.browser_enabled ? 'Connected' : 'Browser off' : 'Offline')
const efforts = computed(() => models.value.find(item => item.id === model.value)?.efforts || [])
const editable = computed(() => props.cli.connected && props.cli.browser_enabled && props.cli.runtime_current && !props.cli.selection_pending && !props.busy)
const changed = computed(() => model.value !== runtime.value?.model || reasoning.value !== runtime.value?.reasoning)
const resume = computed(() => `denkzeug --resume ${props.cli.session_id}${props.cli.browser_enabled ? '' : ' --no-browser'}${runtime.value?.tool_previews ? '' : ' --no-share-tool-details'}`)
const settingsStatus = computed(() => {
  if (!props.cli.connected) return runtime.value ? 'Last reported settings.' : 'No settings were reported by this CLI.'
  if (!props.cli.runtime_current) return 'Update and reconnect the CLI to see and change its live settings.'
  if (!props.cli.browser_enabled) return 'Change model and reasoning in the terminal.'
  if (props.cli.selection_pending) return 'Waiting for the CLI to apply changes…'
  if (props.cli.selection_error) return 'The CLI could not apply those settings. Try again or use the terminal.'
  if (props.busy) return 'The CLI must be idle to change settings.'
  return activeModel.value?.images ? 'The current model accepts images.' : 'Select an image-capable model to attach images.'
})

function sync () {
  model.value = runtime.value?.model || ''
  reasoning.value = runtime.value?.reasoning || ''
}
function showSettings () {
  sync()
  open.value = true
}
function modelChanged () {
  if (!efforts.value.includes(reasoning.value)) reasoning.value = efforts.value.includes('off') ? 'off' : efforts.value[0] || ''
}
function apply () {
  if (editable.value && changed.value && efforts.value.includes(reasoning.value)) emit('apply', { model: model.value, reasoning: reasoning.value })
}
watch(() => [runtime.value?.model, runtime.value?.reasoning], sync)
</script>

<style scoped>
.cli-session { display: flex; align-items: center; justify-content: space-between; gap: var(--space-2); padding-block: var(--space-1) var(--space-2); }
.cli-session__identity { display: flex; align-items: center; gap: var(--space-2); min-width: 0; }
.cli-session__identity > .material-icons { font-size: 18px; color: var(--color-text-muted, currentColor); }
.cli-session__labels { min-width: 0; }
.cli-session__device, .cli-session__description { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: .8125rem; }
.cli-session > button { flex: none; min-inline-size: 44px; min-block-size: 44px; }
.cli-settings { width: min(100%, 34rem); padding: var(--space-4); background: var(--surface-panel, var(--surface-app)); border-radius: 12px; }
.cli-settings__heading, .cli-settings__actions { display: flex; justify-content: space-between; align-items: center; gap: var(--space-2); }
.cli-settings h2 { font-size: 1.125rem; line-height: 1.3; margin: 0; }
.cli-settings__facts { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: var(--space-1) var(--space-3); margin-block: var(--space-3); font-size: .875rem; }
.cli-settings__facts dd { margin: 0; overflow-wrap: anywhere; }
.cli-settings__facts dt { font-weight: 600; }
.cli-settings__form { display: grid; gap: var(--space-2); }
.cli-settings__form label { display: grid; gap: var(--space-1); font-size: .875rem; }
.cli-settings__form select { min-width: 0; width: 100%; min-height: 36px; padding-inline: var(--space-2); border: 1px solid var(--border); border-radius: 6px; background: var(--surface-app); color: inherit; }
.cli-settings__actions p { margin: 0; }
.cli-settings__resume code { display: block; overflow-wrap: anywhere; user-select: all; }
@media (max-width: 420px) { .cli-session__button-label { display: none; } }
</style>
