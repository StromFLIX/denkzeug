<template>
  <EmptyState v-if="!id" icon="history" title="Inspect an execution" description="Runs are the history of your workflows. Select a run to see its steps, inputs, and outcome, or open a workflow to start one." to="/workflows" action="Open workflows" />

  <div v-else-if="detail" class="stack grow run-pane">
    <header class="pane-head pane-head--unified pane-head--task" data-skin-part="header">
      <button class="btn btn--icon pane-head__back pane-head__back--always" aria-label="Back to workflow runs" @click="backTo(backLocation)">
        <span class="material-icons" aria-hidden="true">arrow_back</span><span>Runs</span>
      </button>
      <div class="pane-head__identity grow">
        <h1 class="pane-head__title">{{ runTitle }}</h1>
        <div class="pane-head__meta">
          <span v-if="isSystem" class="chip">System</span>
          <span class="chip" :class="RUN_TONE[status] && `chip--${RUN_TONE[status]}`">{{ runStatusLabel(status) }}</span>
          <span v-if="startedAt">{{ startedAt }}</span>
        </div>
      </div>
      <div v-if="canRerun || detail.chat_id || canOpenWorkflow || isLive" class="pane-head__actions">
        <RouterLink v-if="canRerun" class="btn btn--sm" :class="isLive ? 'btn--outline' : 'btn--primary'" :to="{ path: `/workflows/${encodeURIComponent(run.workflow)}`, query: { run: 'new' } }" @click="prepareRerun">
          <span class="material-icons" aria-hidden="true">play_arrow</span> Run again…
        </RouterLink>
        <RouterLink v-if="detail.chat_id" class="btn btn--icon" :to="chatLocation(detail.chat_id)" title="Open workflow chat" aria-label="Open workflow chat">
          <span class="material-icons" aria-hidden="true">chat_bubble_outline</span>
        </RouterLink>
        <RouterLink v-if="canOpenWorkflow" class="btn btn--icon" :to="`/workflows/${run.workflow}`" title="Open workflow" aria-label="Open workflow">
          <span class="material-icons" aria-hidden="true">account_tree</span>
        </RouterLink>
        <button v-if="isLive" class="btn btn--danger btn--sm" :disabled="cancelPending" @click="cancel">{{ cancelPending ? 'Cancellation requested' : 'Cancel run' }}</button>
      </div>
    </header>

    <div v-if="detail.history_status === 'expired'" class="run-history-notice" role="status">
      <span class="material-icons" aria-hidden="true">history</span>
      <span>{{ detail.note }}</span>
    </div>
    <nav class="tabs tabs--unified" aria-label="Run views">
      <button v-for="item in ['Execution', 'Details', 'Statistics']" :key="item" class="tab" :class="{ 'tab--active': tab === item }" :aria-pressed="tab === item" @click="tab = item">{{ item }}</button>
    </nav>
    <ExecutionFlow v-if="tab === 'Execution'" :key="id" :workflow-id="id" :initial-view="route.query.tab === 'Flow' ? 'Graph' : 'Timings'" @status="updateStatus" @saved-details="tab = 'Details'" />
    <div v-else-if="tab === 'Statistics'" class="pane-body pane-body--unified scroll-y grow">
      <RunStatistics :statistics="detail.statistics" />
    </div>
    <div v-else class="pane-body pane-body--unified scroll-y grow">
      <section class="pane-section">
        <h2 class="pane-section__title">Timing &amp; trigger</h2>
        <dl class="facts">
          <div>
            <dt>Trigger</dt>
            <dd>{{ runTriggerLabel(run?.trigger) }}</dd>
          </div>
          <div>
            <dt>Started</dt>
            <dd>{{ startedAt || '—' }}</dd>
          </div>
          <div>
            <dt>Finished</dt>
            <dd>{{ fullTime(temporal?.close_time) || (isLive ? 'Still running' : '—') }}</dd>
          </div>
        </dl>
      </section>
      <section v-if="detail.self_healing?.triggered || detail.self_healing?.retried_from" class="pane-section">
        <h2 class="pane-section__title">Self-healing</h2>
        <div v-if="detail.self_healing?.triggered" class="self-heal-banner">
          <span>Attempt {{ detail.self_healing.triggered.attempt }}/{{ detail.self_healing.triggered.max_attempts }} · <strong>{{ detail.self_healing.triggered.status }}</strong></span>
          <span v-if="detail.self_healing.triggered.error" class="caption dim">{{ detail.self_healing.triggered.error }}</span>
          <div class="row self-heal-banner__links">
            <RouterLink v-if="detail.self_healing.triggered.chat_id" class="btn btn--sm btn--outline" :to="`/chats/${detail.self_healing.triggered.chat_id}`">Open self-healing chat</RouterLink>
            <RouterLink v-if="detail.self_healing.triggered.retry_workflow_id" class="btn btn--sm btn--outline" :to="`/runs/${detail.self_healing.triggered.retry_workflow_id}`">Open retry run</RouterLink>
          </div>
        </div>
        <div v-if="detail.self_healing?.retried_from" class="self-heal-banner">
          <span>Automatic retry after self-healing attempt {{ detail.self_healing.retried_from.attempt }}/{{ detail.self_healing.retried_from.max_attempts }}.</span>
          <div class="row self-heal-banner__links">
            <RouterLink class="btn btn--sm btn--outline" :to="`/runs/${detail.self_healing.retried_from.failed_workflow_id}`">Open failed run</RouterLink>
            <RouterLink v-if="detail.self_healing.retried_from.chat_id" class="btn btn--sm btn--outline" :to="`/chats/${detail.self_healing.retried_from.chat_id}`">Open self-healing chat</RouterLink>
          </div>
        </div>
      </section>
      <section class="pane-section">
        <h2 class="pane-section__title">Input</h2>
        <pre class="code">{{ pretty(run?.input) }}</pre>
      </section>

      <section class="pane-section">
        <h2 class="pane-section__title">Result</h2>
        <ExecutionOutput :key="id" :workflow-id="id" :result="run?.result ?? temporal?.result"
          :app="detail.app" :app-diagnostic="detail.app_diagnostic" />
      </section>

      <section v-if="detail.delivery" class="pane-section run-delivery">
        <h2 class="pane-section__title">Delivery</h2>
        <p>{{ { pending: 'Delivery pending. The saved result will be retried without rerunning this workflow.', delivered: 'Result delivered to its conversation.', skipped: 'No reply requested.' }[detail.delivery.state] || 'Delivery status unavailable.' }}</p>
        <RouterLink v-if="detail.delivery.chat_id && detail.delivery.chat_id !== detail.chat_id" class="btn btn--outline btn--sm" :to="chatLocation(detail.delivery.chat_id)">Open conversation</RouterLink>
      </section>
      <details class="pane-section run-diagnostics">
        <summary class="pane-section__title">Technical details</summary>
        <dl class="facts">
          <div>
            <dt>Run ID</dt>
            <dd class="mono">{{ id }}</dd>
          </div>
        </dl>
        <pre v-if="temporal" class="code">{{ pretty(temporal) }}</pre>
      </details>
    </div>
  </div>

  <div v-else class="empty">
    <span>{{ loadError || 'Loading run…' }}</span>
    <button v-if="loadError" class="btn btn--outline" @click="load">Retry</button>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { useRoute } from 'vue-router'
import { RUN_TONE, fullTime, runStatusLabel, runTriggerLabel } from '../format'
import { account } from '../auth-session.js'
import { cloneInputs } from '../workflow-inputs'
import { backTo, chatLocation } from '../router'
import { actions, onLiveEvent, store } from '../store'
import { api } from '../api'
import ExecutionFlow from '../components/ExecutionFlow.vue'
import ExecutionOutput from '../components/ExecutionOutput.vue'
import EmptyState from '../components/EmptyState.vue'
import RunStatistics from '../components/RunStatistics.vue'

const $q = useQuasar()
const route = useRoute()
const detail = ref(null)
const defaultTab = () => ['Flow', 'Execution', 'Timings'].includes(route.query.tab) || route.name === 'runs' ? 'Execution' : 'Details'
const tab = ref(defaultTab())
const cancelPending = ref(false)
const loadError = ref('')
let loadVersion = 0
let off = () => {}
let refreshTimer

const id = computed(() => route.params.id || '')
const run = computed(() => detail.value?.run)
const isSystem = computed(() => Boolean(detail.value?.system || visibleWorkflow.value?.system))
const visibleWorkflow = computed(() => store.workflows.find(item => item.name === run.value?.workflow))
const canOpenWorkflow = computed(() => Boolean(visibleWorkflow.value || (isSystem.value && run.value?.workflow && account.user?.role === 'admin')))
const canRerun = computed(() => Boolean((visibleWorkflow.value && !visibleWorkflow.value.settings?.disabled) || (isSystem.value && run.value?.workflow && account.user?.role === 'admin')))
const workflowTitle = computed(() => visibleWorkflow.value?.title)
const backLocation = computed(() => {
  const all = route.query.view === 'runs' || !visibleWorkflow.value
  return { path: all ? '/workflows' : `/workflows/${encodeURIComponent(run.value.workflow)}`, query: { ...route.query, run: undefined, tab: all ? undefined : 'Runs', view: all ? 'runs' : undefined } }
})
function prepareRerun () { store.workflowInputDraft = { name: run.value.workflow, input: cloneInputs(run.value.input || {}), account: account.user?.id } }
const temporal = computed(() => detail.value?.temporal)
const runTitle = computed(() => {
  const name = workflowTitle.value || run.value?.workflow || temporal.value?.workflow_type
  return name ? `${name} run` : 'Workflow run'
})
const startedAt = computed(() => fullTime(temporal.value?.start_time) || fullTime(run.value?.created_at))
const status = computed(() => (temporal.value?.status || run.value?.status || 'unknown').toLowerCase())
const isLive = computed(() => detail.value?.history_status !== 'expired' && ['running', 'started'].includes(status.value))

async function load () {
  const version = ++loadVersion
  loadError.value = ''
  if (!id.value) return
  try {
    const result = await api.run(id.value)
    if (version === loadVersion) {
      if (route.params.name && result.run?.workflow !== route.params.name) { loadError.value = 'This run does not belong to the selected workflow.'; return }
      const firstLoad = !detail.value
      detail.value = result
      if (firstLoad && result.history_status === 'expired' && tab.value === 'Execution') tab.value = 'Details'
    }
  } catch (error) {
    if (version === loadVersion) loadError.value = error.message
  }
}

function updateStatus (value) {
  if (detail.value?.temporal) detail.value.temporal.status = value.toUpperCase()
}

function pretty (value) {
  return value == null ? '—' : JSON.stringify(value, null, 2)
}

async function cancel () {
  try {
    await api.cancelRun(id.value)
    cancelPending.value = true
    $q.notify({ type: 'positive', message: 'Cancellation requested' })
  } catch (error) {
    $q.notify({ type: 'negative', message: error.message })
  }
  load()
  actions.loadRuns()
}

watch(() => [id.value, route.params.name], () => { detail.value = null; tab.value = defaultTab(); cancelPending.value = false; load() })
onMounted(() => {
  load()
  refreshTimer = setInterval(() => {
    if (tab.value === 'Statistics' && isLive.value && !document.hidden) load()
  }, 5000)
  off = onLiveEvent((event) => {
    if (event.workflow_id && event.workflow_id === id.value) load()
  })
})
onUnmounted(() => { off(); clearInterval(refreshTimer); loadVersion++ })
</script>

<style scoped>
.run-pane { min-width: 0; min-height: 0; }
.run-pane .pane-head__meta { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); }
.run-pane .pane-section > .code { margin: 0; }
.run-delivery p { margin: 0 0 8px; }

.run-history-notice { display: flex; align-items: center; gap: 10px; padding: 12px 22px; background: var(--warning-soft); color: var(--warning); font-size: 0.8125rem; overflow-wrap: anywhere; }
.run-history-notice > .material-icons { font-size: 1.125rem; flex-shrink: 0; }

.run-diagnostics { border-top: 1px solid var(--border); }
.run-diagnostics > summary { padding-block: var(--space-2); min-height: 44px; cursor: pointer; font: var(--type-label); }
.run-diagnostics .facts { margin-bottom: var(--space-3); }
.facts { margin: 0; border-top: 1px solid var(--border); }
.facts > div { display: grid; grid-template-columns: minmax(0, min(32%, 9rem)) minmax(0, 1fr); gap: var(--space-2); padding-block: var(--space-2); border-bottom: 1px solid var(--border); overflow-wrap: anywhere; }
.facts dt { color: var(--text-muted); font: var(--type-label); }
.facts dd { margin: 0; font-variant-numeric: tabular-nums; }

.self-heal-banner { display: grid; gap: 8px; margin-top: 8px; padding: 12px 14px; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-panel); font-size: 0.875rem; }
.self-heal-banner__links { gap: 8px; flex-wrap: wrap; }
</style>
