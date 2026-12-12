<template>
  <section class="pane-section workflow-runs" :aria-label="preview ? 'Recent runs' : 'Runs'" :class="{ 'workflow-runs--preview': preview }">
    <h2 v-if="preview || workflow" class="pane-section__title">{{ preview ? 'Recent runs' : 'Runs' }}</h2>
    <div v-if="!preview" class="runs-filters">
      <WorkspaceSearchButton class="runs-search" label="Search runs" scope="runs" :options="searchOptions" />
      <button v-if="route.query.runSearch" type="button" class="btn runs-search" @click="filter('runSearch', '')">Clear search: {{ route.query.runSearch }}</button>
      <select class="field" aria-label="Run outcome" :value="route.query.runStatus || ''" @change="filter('runStatus', $event.target.value)">
        <option value="">All outcomes</option><option v-for="status in ['running', 'completed', 'failed', 'canceled', 'terminated', 'timed_out']" :key="status" :value="status">{{ runStatusLabel(status) }}</option>
      </select>
      <select class="field" aria-label="Run trigger" :value="route.query.runTrigger || ''" @change="filter('runTrigger', $event.target.value)">
        <option value="">Any trigger</option><option value="manual">Manual</option><option value="schedule">Scheduled</option><option value="webhook">Webhook</option><option value="self_heal">Self-heal</option>
      </select>
    </div>
    <p v-if="error" class="runs-error" role="alert">{{ error }} <button class="btn btn--sm" @click="load(false)">Retry</button></p>
    <div v-if="showLatestResult" class="latest-result">
      <div class="latest-result__head">
        <div>
          <h3>Latest result</h3>
          <div class="latest-result__meta caption dim">
            <span class="chip" :class="RUN_TONE[latestRun.status] && `chip--${RUN_TONE[latestRun.status]}`">{{ runStatusLabel(latestRun.status) }}</span>
            <span>{{ fullTime(latestRun.created_at) }}</span>
            <span>{{ runTriggerLabel(latestRun.trigger) }}</span>
          </div>
        </div>
        <RouterLink class="btn btn--outline btn--sm" :to="runLocation(workflow, latestRun.workflow_id)">View result</RouterLink>
      </div>
      <ExecutionOutput :key="latestRun.workflow_id" preview :workflow-id="latestRun.workflow_id"
        :result="latestRun.result" :app="latestRun.app" :app-diagnostic="latestRun.app_diagnostic" />
    </div>
    <div v-if="visibleRows.length" class="runs-table">
      <div class="runs-row runs-row--head"><span>Outcome</span><span>{{ workflow ? 'Started' : 'Workflow / started' }}</span><span>Trigger</span><span>Duration</span><span /></div>
      <RouterLink v-for="row in visibleRows" :key="row.workflow_id" class="runs-row" :to="{ path: runLocation(row.workflow, row.workflow_id), query: { ...route.query, tab: 'Execution' } }">
        <span class="chip" :class="RUN_TONE[row.status] && `chip--${RUN_TONE[row.status]}`">{{ runStatusLabel(row.status) }}</span>
        <span class="run-name"><strong v-if="!workflow">{{ store.workflows.find(item => item.name === row.workflow)?.title || row.workflow }}</strong><span>{{ fullTime(row.created_at) }}</span></span>
        <span class="caption dim">{{ runTriggerLabel(row.trigger) }}</span><span class="caption dim">{{ duration(row) }}</span><span class="material-icons dim" aria-hidden="true">chevron_right</span>
      </RouterLink>
    </div>
    <div v-if="!visibleRows.length && !showLatestResult && !loading && !error" class="runs-empty">
      <h3>{{ hasFilters ? 'No runs match these filters' : 'No runs yet' }}</h3>
      <p v-if="hasFilters">Clear the filters to see all runs.</p>
      <p v-else-if="canRun">Run this workflow to start its history.</p>
      <button v-if="hasFilters" type="button" class="btn btn--outline btn--sm" @click="clearFilters">Clear filters</button>
      <button v-else-if="canRun && !preview" type="button" class="btn btn--outline btn--sm" @click="$emit('run')">Configure a run</button>
    </div>
    <div v-if="loading || rows.length || showLatestResult" class="runs-footer">
      <span class="caption dim" role="status">{{ loading ? 'Loading runs…' : preview ? '' : `${rows.length} ${rows.length === 1 ? 'run' : 'runs'} shown` }}</span>
      <RouterLink v-if="preview && (rows.length || showLatestResult)" class="btn btn--outline btn--sm" :to="`/workflows/${encodeURIComponent(workflow)}?tab=Runs`">View all runs</RouterLink>
      <button v-else-if="!preview && cursor" class="btn btn--outline btn--sm" :disabled="loading" @click="load(true)">Load older runs</button>
    </div>
  </section>
</template>
<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import { onLiveEvent, store } from '../store'
import { RUN_TONE, fullTime, runStatusLabel, runTriggerLabel } from '../format'
import { runLocation } from '../workflow-inputs'
import ExecutionOutput from './ExecutionOutput.vue'
import WorkspaceSearchButton from './WorkspaceSearchButton.vue'
const props = defineProps({ workflow: { type: String, default: '' }, preview: Boolean, latestRun: Object, canRun: Boolean })
defineEmits(['run'])
const route = useRoute(), router = useRouter(), rows = ref([]), cursor = ref(''), loading = ref(false), error = ref('')
let version = 0, controller, eventTimer
const hasFilters = computed(() => !props.preview && Boolean(route.query.runStatus || route.query.runTrigger || route.query.runSearch))
const showLatestResult = computed(() => {
  const run = props.latestRun
  return props.preview && run && (run.app || run.app_diagnostic || (typeof run.result === 'string' ? run.result.trim() : run.result != null))
})
const visibleRows = computed(() => showLatestResult.value
  ? rows.value.filter(row => row.workflow_id !== props.latestRun.workflow_id)
  : rows.value)
const searchOptions = computed(() => ({
  query: typeof route.query.runSearch === 'string' ? route.query.runSearch : '',
  runFilters: (props.workflow || route.query.runStatus || route.query.runTrigger) ? {
    workflow: props.workflow, status: route.query.runStatus, trigger: route.query.runTrigger
  } : null
}))
function filter (key, value) { router.replace({ query: { ...route.query, [key]: value || undefined } }) }
function clearFilters () { router.replace({ query: { ...route.query, runStatus: undefined, runTrigger: undefined, runSearch: undefined } }) }
function duration (row) {
  if (row.status === 'running' || !row.updated_at) return '—'
  const seconds = Math.max(0, Math.round(row.updated_at - row.created_at))
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`
}
async function load (more, preserve = false) {
  const token = ++version
  controller?.abort(); controller = new AbortController(); loading.value = true; error.value = ''
  try {
    const data = await api.runs(props.workflow, { compact: true, limit: props.preview ? 3 : more ? 25 : Math.min(100, Math.max(25, rows.value.length)),
      cursor: more ? cursor.value : '', status: props.preview ? '' : route.query.runStatus || '', trigger: props.preview ? '' : route.query.runTrigger || '', q: props.preview ? '' : route.query.runSearch || '' }, controller.signal)
    if (version !== token) return
    const tail = preserve && rows.value.length > 100 ? rows.value.slice(100).filter(item => !data.runs.some(row => row.workflow_id === item.workflow_id)) : []
    rows.value = more ? [...rows.value, ...data.runs.filter(item => !rows.value.some(row => row.workflow_id === item.workflow_id))] : [...data.runs, ...tail]
    if (!tail.length) cursor.value = data.next_cursor || ''
  } catch (failure) { if (version === token && failure.name !== 'AbortError') error.value = failure.message }
  finally { if (version === token) loading.value = false }
}
watch(() => [props.workflow, props.preview, route.query.runStatus, route.query.runTrigger, route.query.runSearch], () => { rows.value = []; cursor.value = ''; load(false) }, { immediate: true })
const off = onLiveEvent(event => {
  if (event.kind?.startsWith('run.') && (!props.workflow || !event.workflow || event.workflow === props.workflow)) {
    clearTimeout(eventTimer); eventTimer = setTimeout(() => { if (!document.hidden) load(false, true) }, 300)
  }
})
onUnmounted(() => { version++; controller?.abort(); off(); clearTimeout(eventTimer) })
</script>
<style scoped>
.workflow-runs { min-width: 0; container-type: inline-size; }
.latest-result { min-width: 0; padding: 16px; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-panel); }
.latest-result + .runs-table { margin-top: 12px; }
.latest-result__head { display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.latest-result__head h3 { margin: 0 0 6px; font-size: 0.875rem; }
.latest-result__meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.runs-filters { display: grid; grid-template-columns: minmax(180px, 1.8fr) minmax(0, 1fr) minmax(0, 1fr); gap: 10px; margin-bottom: 16px; }
.runs-filters > .field { min-width: 0; }
.runs-table { border: 1px solid var(--border); border-radius: var(--radius-md); overflow: hidden; background: var(--surface-panel); }
.runs-row { display: grid; grid-template-columns: 110px minmax(0, 1fr) 88px 82px 20px; gap: 12px; align-items: center; padding: 14px; color: var(--text); text-decoration: none; border-bottom: 1px solid var(--border); }
.runs-row:last-child { border-bottom: 0; }
.runs-row .chip { justify-self: start; }
.runs-row--head { font-size: 0.6875rem; background: var(--surface-raised); color: var(--text-muted); }
.run-name { display: grid; gap: 4px; font-size: 0.8125rem; overflow-wrap: anywhere; }
.runs-row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.runs-footer { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-2) var(--space-3); margin-top: var(--space-3); }
.runs-footer a, .latest-result__head a { text-decoration: none; }
.runs-empty { padding: 16px; border: 1px dashed var(--border-strong); border-radius: var(--radius-md); }
.workflow-runs--preview .runs-empty { padding: var(--space-3) 0 0; border: 0; border-top: 1px solid var(--border); border-radius: 0; }
.runs-empty h3 { margin: 0; font: var(--type-label); }
.runs-empty p { margin: 6px 0 0; color: var(--text-muted); font-size: 0.875rem; }
.runs-empty .btn { margin-top: 12px; }
.runs-error { color: var(--danger); font-size: 0.8125rem; }
@media (hover: hover) and (pointer: fine) { a.runs-row:hover { background: var(--surface-hover); } }
.runs-filters .btn.runs-search { grid-column: 1 / -1; white-space: normal; overflow-wrap: anywhere; }
@container (max-width: 520px) {
  .runs-filters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .runs-search { grid-column: 1 / -1; }
  .runs-row { grid-template-columns: 100px minmax(0, 1fr) 18px; padding: 12px; gap: 4px 8px; }
  .runs-row > :nth-child(3) { grid-column: 2; grid-row: 2; }
  .runs-row > :nth-child(4) { grid-column: 1; grid-row: 2; }
  .runs-row > :nth-child(5) { grid-column: 3; grid-row: 1 / 3; }
  .runs-row--head { display: none; }
}
</style>
