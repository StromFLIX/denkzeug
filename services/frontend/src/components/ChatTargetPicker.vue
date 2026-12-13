<template>
  <button ref="trigger" class="pick target-trigger" type="button" :title="label" :aria-label="`Run on: ${label}`" :aria-expanded="open || browsing" aria-haspopup="dialog" :disabled="disabled">
    <span class="material-icons" aria-hidden="true">{{ selected ? 'terminal' : 'cloud_queue' }}</span>
    <span class="target-label truncate">{{ label }}</span>
    <span class="material-icons pick__caret" aria-hidden="true">expand_more</span>
    <q-menu v-model="open" :anchor="compact ? 'top middle' : 'top left'" :self="compact ? 'bottom middle' : 'bottom left'" :offset="[0, 8]" class="target-menu" @before-show="$emit('refresh')" @hide="openBrowserAfterMenu">
      <div class="target-list" role="dialog" aria-label="Where this chat runs">
        <h2>Run on</h2>
        <ChatTargetRow :host="host" :selected="!selected" @select="select" />
        <div v-if="shortcuts.length" class="target-group">CLI devices</div>
        <ChatTargetRow v-for="device in shortcuts" :key="device.id" :device="device" :selected="selected?.id === device.id" @select="select" />
        <button type="button" class="target-browse" @click="browse">
          <span class="material-icons" aria-hidden="true">search</span>
          <span>Browse CLI devices…</span>
          <span class="material-icons" aria-hidden="true">chevron_right</span>
        </button>
      </div>
    </q-menu>
  </button>

  <q-dialog v-model="browsing" class="target-browser-dialog" :maximized="compact" :position="compact ? 'bottom' : 'standard'" no-refocus
    :aria-labelledby="browserTitle" @hide="trigger?.focus({ preventScroll: true })">
    <div class="target-browser" :class="{ 'target-browser--mobile': compact }">
      <header class="target-browser__head">
        <div>
          <h2 :id="browserTitle">CLI devices</h2>
          <p>Choose where your new chat runs.</p>
        </div>
        <button type="button" class="btn btn--icon target-browser__close" aria-label="Close CLI devices" :data-autofocus="compact ? '' : undefined" @click="browsing = false">
          <span class="material-icons" aria-hidden="true">close</span>
        </button>
      </header>
      <div class="target-browser__controls">
        <div class="target-browser__search">
          <span class="material-icons" aria-hidden="true">search</span>
          <input v-model="query" type="search" placeholder="Search by device name…" aria-label="Search CLI devices"
            maxlength="100" autocomplete="off" :data-autofocus="!compact ? '' : undefined" />
        </div>
        <div class="target-browser__filters" role="group" aria-label="Connection status">
          <button v-for="filter in filters" :key="filter.id" type="button" :aria-pressed="status === filter.id" @click="status = filter.id">{{ filter.label }}</button>
        </div>
      </div>
      <div ref="results" class="target-browser__results scroll-y">
        <p v-if="error" class="target-browser__empty" role="status">Couldn’t refresh CLI devices. <button type="button" class="target-retry" @click="$emit('refresh')">Retry</button></p>
        <p v-else-if="loading && !devices.length" class="target-browser__empty" role="status">Loading CLI devices…</p>
        <p v-else-if="!devices.length" class="target-browser__empty" role="status">No recent CLI devices. Run <code>denkzeug listen</code> on your machine to accept new chats.</p>
        <p v-else-if="!matches.length" class="target-browser__empty" role="status">No devices match your search and filters.</p>
        <template v-else>
          <div class="target-browser__count" role="status">{{ matches.length }} {{ matches.length === 1 ? 'device' : 'devices' }}</div>
          <ChatTargetRow v-for="device in matches" :key="device.id" :device="device" :selected="selected?.id === device.id" @select="select" />
        </template>
      </div>
    </div>
  </q-dialog>
</template>

<script setup>
import { computed, ref, useId, watch } from 'vue'
import ChatTargetRow from './ChatTargetRow.vue'

const props = defineProps({ selected: Object, host: String, devices: Array, error: Boolean, loading: Boolean, disabled: Boolean, compact: Boolean })
const emit = defineEmits(['select', 'refresh'])
const trigger = ref(null)
const open = ref(false)
const browsing = ref(false)
const results = ref(null)
const browserTitle = useId()
const query = ref('')
const status = ref('all')
let browsePending = false

const filters = [
  { id: 'all', label: 'All' },
  { id: 'ready', label: 'Ready to start' },
  { id: 'connected', label: 'Connected' },
  { id: 'offline', label: 'Offline' }
]
const label = computed(() => props.selected ? `CLI · ${props.selected.name}` : `Denkzeug - ${props.host}`)
const shortcuts = computed(() => {
  const connected = props.devices.filter(device => device.connected && device.id !== props.selected?.id)
  // Presence is already ordered by readiness, then most recently seen.
  return [...(props.selected ? [props.selected] : []), ...connected].slice(0, 3)
})
const matches = computed(() => {
  const term = query.value.trim().toLocaleLowerCase()
  return props.devices.filter(device => device.name.toLocaleLowerCase().includes(term) && (
    status.value === 'all' || (status.value === 'ready' && device.can_start) ||
    (status.value === 'connected' && device.connected) || (status.value === 'offline' && !device.connected)
  ))
})
watch([query, status], () => { if (results.value) results.value.scrollTop = 0 })

function browse () {
  browsePending = true
  open.value = false
}
function openBrowserAfterMenu () {
  if (!browsePending) return
  browsePending = false
  query.value = ''
  status.value = 'all'
  browsing.value = true
  emit('refresh')
}
function select (device) {
  emit('select', device)
  open.value = false
  browsing.value = false
}
</script>

<style scoped>
.target-trigger { display: inline-flex; align-items: center; flex: 0 1 auto; min-width: 0; min-height: 2rem; gap: 5px; padding: 4px 7px; border: 1px solid transparent; border-radius: var(--radius-sm); color: var(--text-muted); background: transparent; font: inherit; font-size: .75rem; font-weight: 500; cursor: pointer; }
.target-trigger:hover:not(:disabled), .target-trigger[aria-expanded="true"] { background: var(--surface-hover); color: var(--text); }
.target-trigger:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.target-trigger:disabled { opacity: .6; cursor: default; }
.target-trigger > .material-icons { flex: none; font-size: 18px; }
.target-trigger > .pick__caret { opacity: .65; font-size: 16px; }
.target-list { width: 100%; min-width: 0; padding: 8px; color: var(--text); }
@media (max-width: 900px) {
  .target-trigger { flex: 0 0 44px; min-width: 44px; min-height: 44px; justify-content: center; padding: 0; }
  .target-trigger > .material-icons { font-size: 21px; }
  .target-trigger > :is(.target-label, .pick__caret) { display: none; }
}
.target-list h2, .target-group { margin: 0; padding: 6px 8px; color: var(--text-muted); font-size: .75rem; font-weight: 600; line-height: 1.2; }
.target-group { border-top: 1px solid var(--border); margin-top: 5px; padding-top: 10px; }
.target-browse { display: grid; width: 100%; min-height: 44px; grid-template-columns: 20px minmax(0, 1fr) auto; align-items: center; gap: 9px; margin-top: 5px; padding: 8px; border: 0; border-top: 1px solid var(--border); background: transparent; color: var(--text); text-align: left; font: inherit; font-size: .8125rem; cursor: pointer; }
.target-browse:hover { background: var(--surface-hover); }
.target-browse > .material-icons { font-size: 18px; color: var(--text-muted); }
.target-browser { display: flex; flex-direction: column; width: min(480px, calc(100dvw - 32px)); height: min(520px, calc(var(--app-height, 100dvh) - 48px)); border-radius: var(--radius-lg); background: var(--surface-raised); color: var(--text); }
.target-browser--mobile { width: 100%; height: var(--app-height, 100dvh); border-radius: 0; padding-inline: env(safe-area-inset-left) env(safe-area-inset-right); }
.target-browser__head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; padding: 18px 18px 12px; }
.target-browser__head h2 { font-size: 1.125rem; line-height: 1.3; margin: 0 0 4px; }
.target-browser__head p { margin: 0; font-size: .8125rem; color: var(--text-muted); }
.target-browser__close { flex: none; min-width: 44px; min-height: 44px; margin: -5px -5px 0 0; }
.target-browser__controls { padding: 0 18px 10px; border-bottom: 1px solid var(--border); }
.target-browser__search { display: flex; min-height: 44px; align-items: center; gap: 8px; padding-inline: 10px; border: 1px solid var(--border-strong); border-radius: var(--radius-sm); background: var(--surface-input); color: var(--text-muted); }
.target-browser__search:focus-within { border-color: var(--accent); }
.target-browser__search > .material-icons { font-size: 19px; }
.target-browser__search input { min-width: 0; flex: 1; padding: 6px 0; border: 0; outline: 0; background: transparent; color: var(--text); font: inherit; font-size: 1rem; }
.target-browser__search input::placeholder { color: var(--text-muted); }
.target-browser__filters { display: flex; flex-wrap: wrap; gap: 2px 4px; margin-top: 8px; }
.target-browser__filters button { min-height: 36px; padding: 4px 8px; border: 0; border-radius: var(--radius-sm); color: var(--text-muted); background: transparent; font: inherit; font-size: .75rem; cursor: pointer; }
.target-browser__filters button:hover { background: var(--surface-hover); }
.target-browser__filters button[aria-pressed="true"] { background: var(--accent-soft); color: var(--accent); }
.target-browser--mobile .target-browser__filters button { min-height: 44px; }
.target-browser__results { min-height: 0; flex: 1; padding: 8px 10px 12px; }
.target-browser__count, .target-browser__empty { margin: 0; padding: 8px; font-size: .8125rem; line-height: 1.45; color: var(--text-muted); }
.target-retry { color: var(--accent); background: transparent; border: 0; cursor: pointer; text-decoration: underline; }
</style>
<style>
.target-browser-dialog .q-dialog__inner--maximized { padding-inline: 0; }
.target-menu { width: min(320px, calc(100dvw - 24px)); background: var(--surface-raised); border: 1px solid var(--border-strong); border-radius: var(--radius-md); box-shadow: var(--shadow-md); }
</style>
