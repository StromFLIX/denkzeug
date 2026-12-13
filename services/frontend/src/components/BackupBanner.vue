<template>
  <div v-if="message" class="backup-banner" role="status">{{ message }}</div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api.js'

const phase = ref('open')
const message = computed(() => ({
  draining: 'Backup in progress. Active work can finish, but new work cannot start.',
  'read-only': 'Backup in progress. You can browse, but changes are paused.',
  'recovery-required': 'Backup interrupted. Changes remain paused until the backup hold is recovered.'
})[phase.value])
const controller = new AbortController()
let timer
async function status () {
  try {
    const result = await api.backupPhase(AbortSignal.any([controller.signal, AbortSignal.timeout(5000)]))
    if (typeof result?.phase === 'string') phase.value = result.phase
  } catch {
    // A lost response does not prove the maintenance window has ended.
  } finally {
    if (!controller.signal.aborted) timer = setTimeout(status, message.value ? 3000 : 10000)
  }
}
onMounted(status)
onBeforeUnmount(() => {
  controller.abort()
  clearTimeout(timer)
})
</script>

<style scoped>
.backup-banner {
  flex: 0 0 auto;
  padding: .45rem 1rem;
  text-align: center;
  background: var(--surface-2);
  color: var(--text);
  border-block-end: 1px solid var(--border);
  font-size: .875rem;
}
</style>
