<template>
  <section ref="workspace" class="run-workspace" aria-label="Run execution">
    <div v-if="!compact || !selected" class="run-workspace__tools">
      <div v-if="!compact" class="run-workspace__switch" role="group" aria-label="Execution view">
        <button v-for="option in ['Timings', 'Graph']" :key="option" class="btn btn--sm" :class="{ 'run-workspace__pressed': view === option }" :aria-pressed="view === option" @click="view = option">{{ option }}</button>
      </div>
      <strong v-else>Steps</strong>
      <span v-if="livePaused || activeExecution(graph.status)" class="caption muted">{{ livePaused ? 'Updates paused' : 'Live' }}</span>
      <button v-if="failure" class="btn btn--sm btn--outline run-workspace__jump" @click="jump">Jump to failure</button>
    </div>
    <div v-if="!compact || !selected" v-for="warning in graph.warnings || []" :key="warning" class="run-workspace__warning" role="status">{{ warning }}</div>
    <div class="run-workspace__body" :class="{ 'run-workspace__body--split': selected && !compact }">
      <div v-show="!compact || !selected" class="run-workspace__main">
        <WorkflowGraph v-if="!compact && view === 'Graph'" :graph="graph" :live-paused="livePaused" :inspection-selection="selectedId" @inspect="select" />
        <template v-else>
          <div class="run-workspace__filter">
            <input v-model="search" type="search" class="field" aria-label="Filter recorded steps" placeholder="Filter steps…" />
            <label v-if="!compact" class="run-workspace__failed"><input v-model="failuresOnly" type="checkbox" /> Failures only</label>
            <button v-if="!compact && selected && (zoom || selected.timing.elapsed > 0)" class="btn btn--sm btn--outline" @click="toggleZoom">{{ zoom ? 'Reset time range' : 'Zoom to step' }}</button>
          </div>
          <div v-if="!compact && hasTimes" class="run-workspace__legend caption muted" aria-label="Timing legend">
            <span v-for="[kind, text] in legend" :key="kind"><i :class="`run-mark--${kind}`" />{{ text }}</span>
          </div>
          <div class="run-workspace__list" ref="list">
            <div v-if="!compact && hasTimes && filtered.length" class="run-workspace__axis">
              <span>Step</span><span class="run-workspace__ticks" :aria-label="fromStart ? 'Time since run start' : 'Time since first recorded event'"><span v-for="(tick, i) in ticks" :key="i" :title="tick">{{ tick }}</span></span><span>Duration / offset</span>
            </div>
            <p v-if="!filtered.length" class="run-workspace__empty muted">{{ rows.length ? 'No matching steps.' : 'No execution steps were retained.' }}</p>
            <button v-for="row in filtered" :key="row.node.id" :data-step="row.node.id" type="button" class="run-workspace__row" :aria-pressed="selectedId === row.node.id" @click="select(row.node.id)">
              <span class="run-workspace__step">
                <strong>{{ row.node.kind === 'workflow' ? 'Workflow run' : row.node.title || row.node.label }}</strong>
                <small>{{ row.node.category || row.node.kind }}<template v-if="row.node.event_id"> · #{{ row.node.event_id }}</template> · <span :class="{ 'run-workspace__error': failedExecution(row.node.status) }">{{ (row.node.status || 'unknown').replaceAll('_', ' ') }}</span><template v-if="row.node.reported_outcome"> · report {{ row.node.reported_outcome }}</template></small>
              </span>
              <span v-if="!compact" class="run-workspace__track" aria-hidden="true"><i v-for="(mark, i) in marks(row)" :key="i" class="run-mark" :class="[`run-mark--${mark.kind}`, { 'run-mark--point': mark.to === undefined }]" :style="mark.style" /></span>
              <span class="run-workspace__duration">{{ row.timing.point && Number.isFinite(row.timing.end) && hasTimes ? `+${elapsed(row.timing.end - model.origin)}` : elapsed(row.timing.elapsed) }}</span>
            </button>
          </div>
          <footer class="run-workspace__foot caption muted">{{ filtered.length }} of {{ rows.length }} recorded steps<span v-if="!compact && hasTimes"> · {{ fromStart ? 'Relative to run start' : 'Relative to first recorded event' }}</span></footer>
        </template>
      </div>
      <RunStepInspector v-if="selected" :key="selected.node.id" :node="selected.node" :timing="selected.timing" :workflow-id="workflowId" :run-id="runId" :compact="compact" @close="close" />
    </div>
  </section>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { activeExecution, elapsed, failedExecution, timingMarks, waterfall } from '../run-timing'
import RunStepInspector from './RunStepInspector.vue'
import WorkflowGraph from './WorkflowGraph.vue'

const props = defineProps({ graph: { type: Object, required: true }, workflowId: { type: String, required: true }, livePaused: Boolean, initialView: String })
const view = ref(props.initialView === 'Graph' ? 'Graph' : 'Timings')
const compact = ref(false)
const workspace = ref(null)
const list = ref(null)
const selectedId = ref(null)
const search = ref('')
const failuresOnly = ref(false)
const zoom = ref(null)
let observer
let listScroll = 0
const fallbackNow = ref(Date.now())
const legend = [['work', 'Execution'], ['queue', 'Queue'], ['wait', 'Wait'], ['unclassified', 'Unclassified'], ['failure', 'Failure']]
const model = computed(() => waterfall(props.graph, fallbackNow.value))
const runId = computed(() => props.graph.nodes.find(node => node.kind === 'workflow')?.run_id)
const rows = computed(() => model.value.rows)
const fromStart = computed(() => model.value.fromStart)
const bounds = computed(() => zoom.value || [model.value.origin, model.value.end])
const hasTimes = computed(() => bounds.value.every(Number.isFinite))
const ticks = computed(() => Array.from({ length: 5 }, (_, i) => {
  const [start, end] = bounds.value
  return elapsed(Math.round(start - model.value.origin + (end - start) * i / 4))
}))
const matchesFailure = node => failedExecution(node.status) || Boolean(node.reported_outcome)
const failure = computed(() => rows.value.find(({ node }) => node.kind === 'return' && matchesFailure(node)) || rows.value.find(({ node }) => node.kind !== 'workflow' && matchesFailure(node)))
const selected = computed(() => rows.value.find(({ node }) => node.id === selectedId.value))
const filtered = computed(() => {
  const term = search.value.trim().toLowerCase()
  return rows.value.filter(({ node }) => (!failuresOnly.value || compact.value || matchesFailure(node)) &&
    (!term || [node.label, node.title, node.category, node.status, node.activity_type, node.event_id].some(value => String(value ?? '').toLowerCase().includes(term))))
})

function marks ({ node, timing }) {
  if (!hasTimes.value) return []
  const [start, end] = bounds.value
  const pct = time => 100 * (Math.min(end, Math.max(start, time)) - start) / (end - start)
  return timingMarks(node, timing).flatMap(mark => {
    const finish = mark.to ?? mark.from
    if (!Number.isFinite(mark.from) || mark.from > end || finish < start || finish < mark.from) return []
    const position = pct(mark.from)
    return [{ ...mark, style: { left: `${position}%`, width: `${pct(finish) - position}%` } }]
  })
}

function select (id) {
  if (id && !selectedId.value) listScroll = list.value?.scrollTop || 0
  selectedId.value = id
  if (zoom.value) zoom.value = null
}

async function close () {
  const id = selectedId.value
  select(null)
  await nextTick()
  if (compact.value && list.value) list.value.scrollTop = listScroll
  const row = Array.from(list.value?.querySelectorAll('[data-step]') || []).find(el => el.dataset.step === id)
  row?.focus({ preventScroll: true })
}

async function jump () {
  if (!failure.value) return
  search.value = ''
  failuresOnly.value = false
  view.value = 'Timings'
  select(failure.value.node.id)
  await nextTick()
  if (!compact.value) list.value?.querySelector('[aria-pressed=true]')?.scrollIntoView({ block: 'nearest' })
}

function toggleZoom () {
  if (zoom.value) { zoom.value = null; return }
  const { earliest, end, elapsed: duration } = selected.value.timing
  const pad = Math.max(1, duration * .1)
  zoom.value = [Math.max(model.value.origin, earliest - pad), Math.min(model.value.end, end + pad)]
}

onMounted(() => {
  const resize = width => { compact.value = window.matchMedia('(max-width: 750px)').matches || width < 650 }
  resize(workspace.value.clientWidth)
  observer = new ResizeObserver(([entry]) => resize(entry.contentRect.width))
  observer.observe(workspace.value)
})
onUnmounted(() => observer?.disconnect())
</script>

<style scoped>
.run-workspace { flex: 1; display: flex; flex-direction: column; min-width: 0; min-height: 0; --run-work: var(--accent); --run-queue: color-mix(in srgb, var(--accent) 30%, var(--surface-panel)); --run-wait: var(--flow-signal); }
.run-workspace__tools, .run-workspace__filter { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; padding: 8px 14px; border-bottom: 1px solid var(--border); }
.run-workspace__jump { margin-inline-start: auto; }
.run-workspace__switch { display: inline-flex; gap: 3px; padding: 3px; background: var(--surface-raised); border-radius: var(--radius-sm); }
.run-workspace__pressed { background: var(--surface-panel); color: var(--accent); font-weight: 650; }
.run-workspace__body { flex: 1; display: grid; grid-template-columns: minmax(0, 1fr); min-height: 0; }
.run-workspace__body--split { grid-template-columns: minmax(0, 1.65fr) minmax(260px, 1fr); }
.run-workspace__body--split > :last-child { border-inline-start: 1px solid var(--border); }
.run-workspace__main { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.run-workspace__list { overflow: auto; flex: 1; min-height: 0; }
.run-workspace__filter > input { flex: 1; min-width: min(125px, 100%); }
.run-workspace__failed { font-size: .65rem; color: var(--text-muted); display: flex; align-items: center; gap: 5px; }
.run-workspace__empty, .run-workspace__foot, .run-workspace__warning, .run-workspace__legend { padding: 8px 14px; }
.run-workspace__foot { border-top: 1px solid var(--border); }
.run-workspace__warning { background: var(--warning-soft); color: var(--warning); font-size: .7rem; overflow-wrap: anywhere; }
.run-workspace__legend { display: flex; gap: 4px 12px; flex-wrap: wrap; }
.run-workspace__legend i { display: inline-block; width: 9px; height: 7px; margin-inline-end: 5px; border-radius: 2px; }
.run-workspace__row, .run-workspace__axis { display: grid; grid-template-columns: minmax(105px, 35%) minmax(0, 1fr) minmax(53px, max-content); gap: 8px; align-items: center; padding: 7px 14px; }
.run-workspace__axis { position: sticky; top: 0; background: var(--surface-app); color: var(--text-muted); z-index: 1; font-size: .58rem; }
.run-workspace__axis > :last-child { text-align: end; }
.run-workspace__ticks { display: flex; justify-content: space-between; gap: 3px; white-space: nowrap; font-variant-numeric: tabular-nums; min-width: 0; }
.run-workspace__ticks > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.run-workspace__row { width: 100%; min-height: 49px; appearance: none; font: inherit; text-align: start; color: var(--text); background: none; border: 0; border-top: 1px solid var(--border); cursor: pointer; }
.run-workspace__row:hover { background: var(--surface-hover); }
.run-workspace__row:focus-visible { outline-offset: -3px; }
.run-workspace__row[aria-pressed=true] { background: var(--accent-soft); box-shadow: inset 3px 0 var(--accent); }
.run-workspace__step { min-width: 0; font-size: .72rem; overflow-wrap: anywhere; }
.run-workspace__step small { display: block; color: var(--text-muted); line-height: 1.35; }
.run-workspace__error { color: var(--danger); }
.run-workspace__duration { text-align: end; font-size: .65rem; white-space: nowrap; font-variant-numeric: tabular-nums; }
.run-workspace__track { display: block; position: relative; height: 25px; background: repeating-linear-gradient(90deg, var(--border) 0 1px, transparent 1px 25%); border-inline-end: 1px solid var(--border); }
.run-mark { position: absolute; top: 8px; height: 9px; border-radius: 2px; min-width: 2px; }
.run-mark--work, .run-mark--point { background: var(--run-work); }
.run-mark--queue { background: var(--run-queue); }
.run-mark--wait { background: var(--run-wait); }
.run-mark--unclassified { background: repeating-linear-gradient(135deg, var(--warning) 0 1px, var(--warning-soft) 1px 4px); }
.run-mark--point { min-width: 7px; height: 7px; transform: translateX(-3.5px) rotate(45deg); }
.run-mark--failure { background: var(--danger); }
.run-workspace__body:not(.run-workspace__body--split) .run-workspace__row:not(:has(.run-workspace__track)) { grid-template-columns: minmax(0, 1fr) auto; }
.run-workspace__body--split .run-workspace__ticks > :nth-child(even) { visibility: hidden; flex: 0; }
@media (max-width: 1050px) { .run-workspace__ticks > :nth-child(even) { visibility: hidden; flex: 0; } }
@media (max-width: 750px) { .run-workspace__tools { min-height: 52px; } .run-workspace__jump { min-height: 40px; } }
</style>
