<template>
  <SettingsPageHeader title="Activity" description="Recent instance changes and failures, newest first." />
  <p class="settings__intro"><RouterLink to="/workflows?view=runs">Open Runs</RouterLink> for workflow execution history.</p>
  <section id="activity-log" class="setting">
    <div class="activity-controls">
      <input v-model="query" class="field grow" type="search" placeholder="Filter events…" aria-label="Filter activity" />
      <button class="btn btn--sm" :disabled="loading" @click="load">{{ error ? 'Retry activity' : 'Refresh activity' }}</button>
    </div>
    <p v-if="error" class="activity-error" role="alert">{{ error }}</p>
    <p v-if="loading" class="caption dim" role="status">Loading activity…</p>
    <article v-for="item in events" :key="item.event.id || JSON.stringify(item.event)" class="activity-event">
      <div class="activity-event__heading">
        <h3>{{ item.title }}</h3>
        <span v-if="item.outcome" class="caption" :class="{ 'activity-error': item.outcome === 'Failed' }">{{ item.outcome }}</span>
        <time class="caption dim" :datetime="timestamp(item.event.at)">{{ date(item.event.at) }}</time>
      </div>
      <p class="caption activity-resource"><RouterLink v-if="item.link" :to="item.link">{{ item.resource }}</RouterLink><span v-else>{{ item.resource }}</span></p>
      <p v-if="item.event.error || item.event.message" class="caption dim">{{ detail(item.event.error || item.event.message) }}</p>
      <SettingsDisclosure class="settings-disclosure" title="Raw event JSON">
        <pre>{{ JSON.stringify(item.event, null, 2) }}</pre>
      </SettingsDisclosure>
    </article>
    <p v-if="!events.length && !loading && !error" class="caption dim activity-empty">{{ query ? 'No matching events. Try another filter.' : 'No recent activity. New instance events will appear here automatically.' }}</p>
  </section>
</template>

<script setup>
import SettingsPageHeader from './SettingsPageHeader.vue'
import SettingsDisclosure from './SettingsDisclosure.vue'

import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../../api'
import { onLiveEvent, store } from '../../store'
import { activitySummary } from './activity-summary'
const query = ref(''), loading = ref(true), error = ref('')
const recentEvents = ref(store.events.slice())
const events = computed(() => recentEvents.value.map(event => ({ event, ...activitySummary(event) })).filter(item => JSON.stringify(item).toLowerCase().includes(query.value.trim().toLowerCase())))
const validDate = at => { const value = new Date(Number(at) * 1000); return Number.isFinite(value.getTime()) ? value : null }
const timestamp = at => validDate(at)?.toISOString()
const date = at => validDate(at)?.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' }) || 'Time unavailable'
const detail = value => typeof value === 'string' ? value : value?.message || JSON.stringify(value)
let disposed = false, unsubscribe, pendingStop, generation = 0
async function load () {
  if (loading.value && generation) return
  const current = ++generation
  loading.value = true; error.value = ''
  // Capture live arrivals while the recent-events request is in flight so its
  // response cannot erase them. Keep this view's snapshot local: background
  // store refreshes must not overwrite its loaded or in-flight live arrivals.
  const arrivals = []
  const stop = onLiveEvent(event => { if (event.kind !== 'client.reconnect') arrivals.unshift(event) })
  pendingStop = stop
  try {
    const data = await api.events()
    if (!disposed && current === generation) {
      const recent = data.events.slice().reverse()
      const keys = new Set(recent.map(event => JSON.stringify(event)))
      recentEvents.value = [...arrivals.filter(event => !keys.has(JSON.stringify(event))), ...recent].slice(0, 200)
    }
  } catch (failure) { if (!disposed) error.value = failure.message || 'Activity could not be loaded.' }
  finally { stop(); pendingStop = null; if (!disposed) loading.value = false }
}
onMounted(() => {
  load()
  unsubscribe = onLiveEvent(event => {
    if (event.kind === 'client.reconnect') load()
    else recentEvents.value = [event, ...recentEvents.value].slice(0, 200)
  })
})
onUnmounted(() => { disposed = true; unsubscribe?.(); pendingStop?.() })
defineExpose({ revealSetting: () => {} })
</script>

<style scoped>
.activity-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.activity-controls .field { min-width: 0; flex: 1; }
.activity-event { padding: 18px 0; border-bottom: 1px solid var(--border); overflow-wrap: anywhere; }
.activity-event__heading { display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: baseline; }
.activity-event h3 { margin: 0; font-size: 0.875rem; font-weight: 600; }
.activity-event time { margin-left: auto; }
.activity-resource { margin: 8px 0 12px; }
.activity-event pre { margin: 0; padding: 12px 16px; border-top: 1px solid var(--border); white-space: pre-wrap; overflow-wrap: anywhere; color: var(--text-muted); }
.activity-empty { padding: 24px 0; }
.activity-error { color: var(--danger); overflow-wrap: anywhere; }
@media (max-width: 420px) {
  .activity-controls .field { flex-basis: 100%; }
  .activity-event time { flex-basis: 100%; margin-left: 0; }
}
</style>
