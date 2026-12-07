<template>
  <aside class="step-inspector" aria-label="Step details">
    <header class="step-inspector__head">
      <button class="btn btn--sm btn--outline" :aria-label="compact ? 'Back to steps' : 'Close step details'" @click="emit('close')">
        <span class="material-icons" aria-hidden="true">{{ compact ? 'arrow_back' : 'close' }}</span>{{ compact ? 'Back to steps' : 'Close' }}
      </button>
      <p class="caption muted">{{ node.category || node.kind }}<template v-if="node.event_id"> · Event {{ node.event_id }}</template></p>
      <h2 ref="heading" tabindex="-1">{{ node.title || node.label }}</h2>
      <div class="step-inspector__badges">
        <span class="chip" :class="`chip--${RUN_TONE[node.status] || ''}`">{{ status }}</span>
        <span v-if="node.reported_outcome" class="chip chip--warning">Report {{ node.reported_outcome }}</span>
        <span v-if="timing.elapsed !== null" class="caption muted">{{ elapsed(timing.elapsed) }} elapsed</span>
      </div>
    </header>
    <nav class="step-inspector__tabs" aria-label="Step data">
      <button v-for="item in sections" :key="item" class="tab" :class="{ 'tab--active': section === item }" :aria-pressed="section === item" @click="section = item">{{ item }}</button>
    </nav>
    <div class="step-inspector__body">
      <template v-if="section === 'Timing'">
        <dl v-if="facts.length" class="step-inspector__facts">
          <template v-for="[label, value] in facts" :key="label"><dt>{{ label }}</dt><dd>{{ value }}</dd></template>
        </dl>
        <p v-else class="caption muted">No timestamps were retained for this step.</p>
        <p v-if="timing.beforeKind === 'unclassified' && timing.before > 0" class="caption muted">The interval before the recorded start can include queue time, earlier work and retry delay. History does not separate them.</p>
      </template>
      <template v-else>
        <template v-if="section === 'Attempts'">
          <p v-if="node.kind !== 'activity'" class="caption muted">This step is not an activity and has no activity attempts.</p>
          <p v-else-if="!node.attempt" class="caption muted">No attempt number was recorded.</p>
          <template v-else>
            <h3>{{ node.status === 'retrying' ? 'Next reported attempt' : 'Recorded attempt' }} {{ node.attempt }}</h3>
            <p v-if="node.attempt > 1" class="caption muted">History does not provide individual timings for the earlier attempts.</p>
            <dl v-if="Number.isFinite(timing.started)" class="step-inspector__facts"><dt>Started</dt><dd>{{ utc(timing.started) }}</dd><template v-if="timing.execution !== null"><dt>Execution</dt><dd>{{ elapsed(timing.execution) }}</dd></template></dl>
          </template>
        </template>
        <p v-if="loadError" role="status" class="caption">{{ loadError }} <button v-if="canRetry" class="btn btn--outline btn--sm" @click="retry++">Retry step details</button></p>
        <p v-else-if="loading" role="status" class="caption muted">Loading recorded values…</p>
        <template v-else-if="panels.length">
          <section v-for="[key, label, data] in panels" :key="key" class="step-inspector__payload">
            <div class="step-inspector__payload-head"><h3>{{ label }}</h3><button v-if="Object.hasOwn(data, 'value')" class="btn btn--outline btn--sm" @click="copy(pretty(data), label)">Copy {{ data.state === 'truncated' ? 'excerpt' : label.toLowerCase() }}</button></div>
            <p v-if="data.state === 'truncated'" class="caption muted">Excerpt only · {{ data.characters?.toLocaleString() }} characters in retained value.</p>
            <p v-if="data.state === 'redacted' || data.redacted" class="caption muted">Sensitive fields were masked.</p>
            <p v-if="data.state === 'undecodable'" class="caption muted">The recorded value could not be decoded.</p>
            <pre v-if="Object.hasOwn(data, 'value')" class="code">{{ pretty(data) }}</pre>
          </section>
          <span role="status" class="caption muted">{{ copyStatus }}</span>
        </template>
        <p v-else-if="section !== 'Attempts'" class="caption muted">{{ emptyMessage }}</p>
        <p v-else-if="node.attempt > 1" class="caption muted">No earlier failure details were retained.</p>
      </template>
      <RouterLink v-if="chatId" class="btn btn--outline btn--sm step-inspector__link" :to="`/chats/${encodeURIComponent(chatId)}`">Open agent chat</RouterLink>
      <RouterLink v-if="node.kind === 'child' && node.workflow_id && node.run_id" class="btn btn--outline btn--sm step-inspector__link" :to="`/runs/${encodeURIComponent(node.workflow_id)}`">Open child workflow</RouterLink>
    </div>
  </aside>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import { RUN_TONE } from '../format'
import { activeExecution, elapsed } from '../run-timing'
import { useCopyStatus } from '../use-copy-status'

const props = defineProps({ node: { type: Object, required: true }, timing: { type: Object, required: true }, workflowId: String, runId: String, compact: Boolean })
const emit = defineEmits(['close'])
const heading = ref(null)
const sections = ['Input', 'Output', 'Timing', 'Attempts']
const section = ref(props.node.kind === 'workflow' ? 'Input' : 'Output')
const data = ref(null)
const loadError = ref('')
const loading = ref(false)
const canRetry = ref(false)
const retry = ref(0)
const { copy, copyStatus } = useCopyStatus()
const status = computed(() => (props.node.status || 'unknown').replaceAll('_', ' '))
const chatId = computed(() => {
  const id = data.value?.result?.value?.chat_id
  return props.node.activity_type === 'agent_call' && typeof id === 'string' && /^[a-f0-9]{12}$/.test(id) ? id : null
})
const utc = ms => new Date(ms).toISOString().replace('T', ' ').replace('Z', ' UTC')
const facts = computed(() => {
  const t = props.timing
  return [
    ['Scheduled', Number.isFinite(t.scheduled) ? utc(t.scheduled) : null],
    ['Recorded start', Number.isFinite(t.started) && !t.point ? utc(t.started) : null],
    [t.point ? 'Event time' : 'Finished', Number.isFinite(t.finished) || (t.point && Number.isFinite(t.earliest)) ? utc(Number.isFinite(t.finished) ? t.finished : t.earliest) : null],
    ['Observed through', !t.point && !Number.isFinite(t.finished) && Number.isFinite(t.end) ? utc(t.end) : null],
    [t.beforeKind === 'queue' ? 'Queue' : 'Unclassified interval', !t.point && t.before > 0 && t.started !== t.scheduled ? elapsed(t.before) : null],
    ['Recorded execution', !['workflow', 'timer'].includes(props.node.kind) && !t.point && t.execution !== null ? elapsed(t.execution) : null],
    [props.node.kind === 'timer' ? 'Wait' : 'Elapsed', t.elapsed !== null ? elapsed(t.elapsed) : null]
  ].filter(([, value]) => value !== null)
})
const panels = computed(() => {
  const keys = { Input: [['input', 'Input']], Output: [['error', 'Error'], ['result', 'Output'], ['details', 'Event details']], Attempts: [['previous_failure', 'Previous attempt failure']] }[section.value] || []
  return keys.filter(([key]) => data.value?.[key]).map(([key, label]) => [key, label, data.value[key]])
})
const emptyMessage = computed(() => section.value === 'Output' && activeExecution(props.node.status) ? 'No output or error has been recorded yet.' : `No ${section.value.toLowerCase()} was retained for this step.`)
const pretty = entry => typeof entry.value === 'string' ? entry.value : JSON.stringify(entry.value, null, 2)

watch(() => [props.workflowId, props.runId, props.node.id, props.node.status, props.node.attempt, props.node.finished_event_id, retry.value], async (_, __, onCleanup) => {
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  loadError.value = ''
  canRetry.value = false
  if (!props.runId) { loading.value = false; data.value = null; loadError.value = 'The execution segment is unavailable.'; return }
  loading.value = true
  try {
    const result = await api.runStep(props.workflowId, props.runId, props.node.id, controller.signal)
    if (!controller.signal.aborted) data.value = result
  } catch (error) {
    if (!controller.signal.aborted) {
      data.value = null
      loadError.value = error.message
      canRetry.value = !error.status || error.status >= 500
    }
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}, { immediate: true })
onMounted(() => heading.value?.focus({ preventScroll: true }))
</script>

<style scoped>
.step-inspector { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; background: var(--surface-panel); }
.step-inspector__head { padding: 16px 18px 12px; display: grid; gap: 7px; }
.step-inspector__head > button { justify-self: start; }
.step-inspector h2, .step-inspector h3, .step-inspector p { margin: 0; overflow-wrap: anywhere; }
.step-inspector h2 { font-size: 1.05rem; line-height: 1.25; }
.step-inspector h3 { font-size: .8rem; }
.step-inspector__badges, .step-inspector__payload-head { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.step-inspector__tabs { display: flex; gap: 6px; padding-inline: 10px; border-bottom: 1px solid var(--border); overflow-x: auto; }
.step-inspector__tabs .tab { padding-inline: 8px; min-height: 44px; white-space: nowrap; }
.step-inspector__body { overflow: auto; padding: 14px 18px max(20px, env(safe-area-inset-bottom)); flex: 1; }
.step-inspector__payload { margin-bottom: 14px; }
.step-inspector__payload-head { justify-content: space-between; }
.step-inspector__payload .code { margin: 8px 0 0; font-size: .7rem; white-space: pre-wrap; overflow-wrap: anywhere; user-select: text; }
.step-inspector__facts { display: grid; grid-template-columns: minmax(0, .8fr) minmax(0, 1.2fr); font-size: .7rem; column-gap: 12px; margin: 0 0 12px; }
.step-inspector__facts > * { margin: 0; padding-block: 7px; border-bottom: 1px solid var(--border); overflow-wrap: anywhere; }
.step-inspector__facts dt { color: var(--text-muted); }
.step-inspector__facts dd { font-variant-numeric: tabular-nums; }
.step-inspector__link { margin: 8px 8px 0 0; }
</style>
