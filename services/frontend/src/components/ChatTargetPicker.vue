<template>
  <button class="pick target-trigger" type="button" :title="label" :aria-label="`Run on: ${label}`" :aria-expanded="open" aria-haspopup="dialog" :disabled="disabled">
    <span class="material-icons" aria-hidden="true">{{ selected ? 'terminal' : 'cloud_queue' }}</span>
    <span class="target-label truncate">{{ label }}</span>
    <span class="material-icons pick__caret" aria-hidden="true">expand_more</span>
    <q-menu v-model="open" :anchor="compact ? 'top middle' : 'top left'" :self="compact ? 'bottom middle' : 'bottom left'" :offset="[0, 8]" class="target-menu" @before-show="$emit('refresh')">
      <div class="target-list" role="dialog" aria-label="Where this chat runs">
        <h2>Run on</h2>
        <button type="button" class="target-row" :aria-pressed="!selected" @click="select(null)">
          <span class="material-icons" aria-hidden="true">cloud_queue</span>
          <span class="target-copy"><strong>Denkzeug</strong><small>{{ host }}</small></span>
          <span v-if="!selected" class="material-icons target-check" aria-hidden="true">check</span>
        </button>
        <div class="target-group">CLI devices</div>
        <button v-for="device in devices" :key="device.id" type="button" class="target-row" :aria-pressed="selected?.id === device.id" :aria-disabled="!device.can_start" @click="device.can_start && select(device)">
          <span class="material-icons" aria-hidden="true">terminal</span>
          <span class="target-copy">
            <strong>{{ device.name }}</strong>
            <small v-if="device.can_start">Connected · Can start chats</small>
            <small v-else-if="device.connected">Connected · Existing chats only</small>
            <small v-else :title="new Date(device.last_seen_at * 1000).toLocaleString()">Offline · {{ lastSeen(device.last_seen_at) }}</small>
          </span>
          <span v-if="selected?.id === device.id" class="material-icons target-check" aria-hidden="true">check</span>
          <span class="target-dot" :class="{ 'target-dot--connected': device.connected }" aria-hidden="true" />
        </button>
        <p v-if="error" class="target-note" role="status">Couldn’t refresh CLI devices. <button type="button" class="target-retry" @click="$emit('refresh')">Retry</button></p>
        <p v-else-if="!devices.some(device => device.can_start)" class="target-note">To accept new chats, run <code>denkzeug listen</code> on your machine.</p>
      </div>
    </q-menu>
  </button>
</template>

<script setup>
import { computed, ref } from 'vue'

const props = defineProps({ selected: Object, host: String, devices: Array, error: Boolean, disabled: Boolean, compact: Boolean })
const emit = defineEmits(['select', 'refresh'])
const open = ref(false)
const label = computed(() => props.selected ? `CLI · ${props.selected.name}` : `Denkzeug - ${props.host}`)
const relative = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' })
function lastSeen (time) {
  const elapsed = Math.max(0, Date.now() / 1000 - time)
  if (elapsed < 60) return 'Last seen just now'
  const [unit, size] = elapsed < 3600 ? ['minute', 60] : elapsed < 86400 ? ['hour', 3600] : ['day', 86400]
  return `Last seen ${relative.format(-Math.floor(elapsed / size), unit)}`
}
function select (device) {
  emit('select', device)
  open.value = false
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
.target-row { display: grid; width: 100%; grid-template-columns: 20px minmax(0, 1fr) auto; align-items: center; gap: 9px; padding: 8px; min-height: 48px; border: 0; border-radius: var(--radius-sm); color: var(--text); background: transparent; text-align: left; cursor: pointer; }
.target-row:has(.target-check):has(.target-dot) { grid-template-columns: 20px minmax(0, 1fr) auto auto; }
.target-row[aria-pressed="true"] { background: var(--accent-soft); }
.target-row:hover:not([aria-disabled="true"]) { background: var(--surface-hover); }
.target-row[aria-disabled="true"] { cursor: default; }
.target-row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.target-row > .material-icons { font-size: 18px; color: var(--text-muted); }
.target-copy { display: grid; gap: 2px; }
.target-copy strong { font-size: .875rem; font-weight: 550; overflow-wrap: anywhere; }
.target-copy small, .target-note { font-size: .75rem; line-height: 1.35; color: var(--text-muted); overflow-wrap: anywhere; }
.target-row .target-check { color: var(--accent); }
.target-dot { margin-inline: 4px; width: 8px; height: 8px; border-radius: 50%; background: var(--text-muted); }
.target-dot--connected { background: var(--success); }
.target-note { margin: 4px 8px 6px; }
.target-retry { color: var(--accent); background: transparent; border: 0; cursor: pointer; text-decoration: underline; }
</style>
<style>
.target-menu { width: min(320px, calc(100dvw - 24px)); background: var(--surface-raised); border: 1px solid var(--border-strong); border-radius: var(--radius-md); box-shadow: var(--shadow-md); }
</style>
