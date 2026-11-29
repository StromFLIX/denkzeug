<template>
  <!-- Reserve the hit target even while healthy: recovery must never resize a header. -->
  <span class="connection-slot" :class="{ 'connection-slot--compact': compact }">
    <span class="sr-only" role="status" aria-live="polite" aria-atomic="true">{{ label }}</span>
    <button v-show="label" class="connection-status" type="button" :aria-label="label + '. Connection details'" :title="label">
      <span class="material-icons" aria-hidden="true">{{ online ? 'cloud_off' : 'wifi_off' }}</span>
      <span v-if="!compact" class="connection-status__label">{{ label === 'Live updates paused' ? 'Paused' : label === 'Connecting…' ? 'Retrying' : label }}</span>
      <q-menu v-model="detailsOpen" class="pick-menu" :transition-duration="0">
        <div class="connection-details">
          <p>{{ label }}</p>
          <p class="caption dim">Live updates are paused. Your connection does not stop a running agent.</p>
          <p class="caption dim">{{ online ? 'Reconnecting automatically unless access needs attention.' : 'We’ll reconnect when your device is online.' }}</p>
          <p v-if="error" class="caption dim">{{ error }}</p>
          <button class="btn btn--sm" type="button" :disabled="!online" @click="$emit('retry'); detailsOpen = false">Retry connection</button>
        </div>
      </q-menu>
    </button>
  </span>
</template>

<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import { store } from '../store.js'
import { createConnectionFeedback } from '../connection-feedback.js'

const props = defineProps({ status: { type: String, default: '' }, error: { type: String, default: '' }, compact: Boolean })
defineEmits(['retry'])
const online = ref(navigator.onLine !== false)
const label = ref('')
const detailsOpen = ref(false)
const effectiveStatus = computed(() => !online.value ? 'offline' : props.status === 'failed' || store.liveStatus === 'failed'
  ? 'failed' : props.status === 'reconnecting' || ['connecting', 'reconnecting'].includes(store.liveStatus) ? 'reconnecting' : store.liveStatus)
const feedback = createConnectionFeedback(value => { label.value = value; if (!value) detailsOpen.value = false })
watch(effectiveStatus, status => feedback.set(status), { immediate: true })
function networkChanged () { online.value = navigator.onLine !== false }
window.addEventListener('online', networkChanged)
window.addEventListener('offline', networkChanged)
onUnmounted(() => {
  feedback.close()
  window.removeEventListener('online', networkChanged)
  window.removeEventListener('offline', networkChanged)
})
</script>

<style scoped>
.connection-slot { display: inline-flex; flex: none; width: 64px; height: 44px; align-items: center; justify-content: center; }
.connection-slot--compact { width: 44px; }
.connection-status { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px; width: 100%; height: 44px; padding: 0; border: 0; border-radius: var(--radius-md); background: transparent; color: var(--text-muted); font: inherit; cursor: pointer; touch-action: manipulation; }
.connection-status .material-icons { font-size: 18px; }
.connection-status__label { max-width: 100%; font-size: 0.625rem; line-height: 1.2; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.connection-status:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.connection-status:active { background: var(--surface-active); }
.connection-details { width: min(280px, calc(100vw - 32px)); padding: 12px; }
.connection-details p { margin: 0 0 10px; }
@media (hover: hover) and (pointer: fine) { .connection-status:hover { background: var(--surface-hover); } }
</style>
