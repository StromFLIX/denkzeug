<template>
  <button type="button" class="target-row" :aria-pressed="selected" :aria-disabled="device ? !device.can_start : undefined"
    @click="(!device || device.can_start) && $emit('select', device || null)">
    <span class="material-icons" aria-hidden="true">{{ device ? 'terminal' : 'cloud_queue' }}</span>
    <span class="target-copy">
      <strong>{{ device?.name || 'Denkzeug' }}</strong>
      <small v-if="!device">{{ host }}</small>
      <small v-else-if="device.can_start">Connected · Can start chats</small>
      <small v-else-if="device.connected">Connected · Existing chats only</small>
      <small v-else :title="new Date(device.last_seen_at * 1000).toLocaleString()">Offline · {{ lastSeen(device.last_seen_at) }}</small>
    </span>
    <span v-if="selected" class="material-icons target-check" aria-hidden="true">check</span>
    <span v-if="device" class="target-dot" :class="{ 'target-dot--connected': device.connected }" aria-hidden="true" />
  </button>
</template>

<script setup>
defineProps({ device: Object, host: String, selected: Boolean })
defineEmits(['select'])

const relative = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' })
function lastSeen (time) {
  const elapsed = Math.max(0, Date.now() / 1000 - time)
  if (elapsed < 60) return 'Last seen just now'
  const [unit, size] = elapsed < 3600 ? ['minute', 60] : elapsed < 86400 ? ['hour', 3600] : ['day', 86400]
  return `Last seen ${relative.format(-Math.floor(elapsed / size), unit)}`
}
</script>

<style scoped>
.target-row { display: grid; width: 100%; grid-template-columns: 20px minmax(0, 1fr) auto; align-items: center; gap: 9px; padding: 8px; min-height: 48px; border: 0; border-radius: var(--radius-sm); color: var(--text); background: transparent; text-align: left; cursor: pointer; }
.target-row:has(.target-check):has(.target-dot) { grid-template-columns: 20px minmax(0, 1fr) auto auto; }
.target-row[aria-pressed="true"] { background: var(--accent-soft); }
.target-row:hover:not([aria-disabled="true"]) { background: var(--surface-hover); }
.target-row[aria-disabled="true"] { cursor: default; }
.target-row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.target-row > .material-icons { font-size: 18px; color: var(--text-muted); }
.target-copy { display: grid; gap: 2px; }
.target-copy strong { font-size: .875rem; font-weight: 550; overflow-wrap: anywhere; }
.target-copy small { font-size: .75rem; line-height: 1.35; color: var(--text-muted); overflow-wrap: anywhere; }
.target-row .target-check { color: var(--accent); }
.target-dot { margin-inline: 4px; width: 8px; height: 8px; border-radius: 50%; background: var(--text-muted); }
.target-dot--connected { background: var(--success); }
</style>
