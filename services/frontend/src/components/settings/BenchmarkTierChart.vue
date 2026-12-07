<template>
  <section id="model-tiers-chart" class="benchmark" aria-labelledby="benchmark-chart-title">
    <header class="benchmark__intro">
      <h3 id="benchmark-chart-title">Intelligence vs. cost by reasoning effort</h3>
      <p class="caption dim">Each dot is a benchmarked model and effort. The tier picks the lowest-cost supported pair that meets its minimum.</p>
    </header>
    <div class="benchmark__board">
      <div class="benchmark__controls">
        <div class="benchmark__tiers" role="group" aria-label="Preview an intelligence tier">
          <button v-for="item in levels" :key="item.key" type="button" class="btn btn--sm"
            :aria-pressed="tier === item.key" @click="tier = item.key">
            {{ item.name }} <span>{{ item.min_score }}+</span>
          </button>
        </div>
        <label v-if="providers.length" class="benchmark__select caption">Provider
          <select v-model="providerId" class="field" aria-label="Benchmark provider">
            <option v-for="choice in providers" :key="choice.integration" :value="choice.integration">{{ choice.label }}</option>
          </select>
        </label>
      </div>
      <div class="benchmark__body">
        <aside class="benchmark__pick" aria-label="Automatic pick">
          <template v-if="winner">
            <div><p class="caption benchmark__pick-label">Automatic pick</p>
              <h4>{{ winner.name }}</h4><p class="caption dim">{{ describeEffort(winner) }}</p>
            </div>
            <dl class="benchmark__stats">
              <div><dt>Intelligence</dt><dd>{{ formatScore(winner.intelligence_index) }}</dd></div>
              <div><dt>Per 100 tasks</dt><dd>{{ formatUsd(winner.usd_per_100_tasks) }}</dd></div>
            </dl>
          </template>
          <p v-else class="caption" role="status">No supported pair meets {{ level?.name || 'this tier' }}’s minimum.</p>
          <div class="benchmark__desktop-options">
            <label class="benchmark__select caption">Highlight model
              <select v-model="highlight" class="field" aria-label="Highlight a model">
                <option value="">None</option>
                <option v-for="item in modelChoices" :key="item.model_key" :value="item.model_key">{{ item.name }}</option>
              </select>
            </label>
            <div v-if="alternatives.length" class="benchmark__alternatives">
              <h5>Next-cheapest fallbacks</h5>
              <button v-for="pair in alternatives" :key="pair.id" type="button" @click="inspect(pair)">
                <span><strong>{{ pair.name }}</strong><small>{{ describeEffort(pair) }} · {{ formatScore(pair.intelligence_index) }}</small></span>
                <span>{{ formatUsd(pair.usd_per_100_tasks) }}</span>
              </button>
            </div>
          </div>
        </aside>
        <div class="benchmark__plot">
          <div ref="plot" class="benchmark__svg-wrap">
            <svg :viewBox="`0 0 ${layout.width} ${layout.height}`" aria-label="Benchmark scatter plot" role="group">
              <rect class="benchmark__zone" :x="layout.pad.left" :y="layout.pad.top" :width="layout.plotRight - layout.pad.left" :height="floorY - layout.pad.top" />
              <g class="benchmark__grid">
                <line v-for="tick in layout.yTicks" :key="`y${tick.value}`" :x1="layout.pad.left" :x2="layout.plotRight" :y1="tick.y" :y2="tick.y" />
                <line v-for="tick in xTicks" :key="`x${tick.value}`" :x1="tick.x" :x2="tick.x" :y1="layout.pad.top" :y2="layout.plotBottom" />
              </g>
              <line class="benchmark__floor" :x1="layout.pad.left" :x2="layout.plotRight" :y1="floorY" :y2="floorY" />
              <text class="benchmark__floor-label" :x="layout.pad.left + 5" :y="floorY - 5">{{ level?.name }} ≥ {{ level?.min_score }}</text>
              <polyline v-if="trace.length > 1" class="benchmark__trace" :points="trace.map(point => `${x(point)},${y(point)}`).join(' ')" />
              <g v-for="point in orderedPoints" :key="point.pair_id" class="benchmark__point"
                :class="{ 'benchmark__point--eligible': eligible(point), 'benchmark__point--reference': !supported.has(point.pair_id), 'benchmark__point--highlight': highlight === point.model_key }">
                <circle v-if="winner?.pair_id === point.pair_id || inspected?.pair_id === point.pair_id" class="benchmark__ring" :cx="x(point)" :cy="y(point)" r="8" />
                <circle class="benchmark__dot" :cx="x(point)" :cy="y(point)" :r="winner?.pair_id === point.pair_id ? 5 : 3.5" />
                <circle class="benchmark__hit" :cx="x(point)" :cy="y(point)" r="8" tabindex="0" role="button"
                  :aria-label="pointLabel(point)" @click="inspect(point)" @focus="inspected = point"
                  @keydown.enter.prevent="inspect(point)" @keydown.space.prevent="inspect(point)">
                  <title>{{ pointLabel(point) }}</title>
                </circle>
              </g>
              <g class="benchmark__axis">
                <text :x="layout.pad.left" y="14">Intelligence index ↑</text>
                <text v-for="tick in layout.yTicks" :key="tick.value" :x="layout.pad.left - 7" :y="tick.y + 4" text-anchor="end">{{ tick.value }}</text>
                <text v-if="hasZero" :x="layout.freeX" :y="layout.plotBottom + 17" text-anchor="middle">$0</text>
                <text v-for="tick in xTicks" :key="tick.value" :x="tick.x" :y="layout.plotBottom + 17" text-anchor="middle">{{ tick.label }}</text>
                <text :x="(layout.pad.left + layout.plotRight) / 2" :y="layout.height - 5" text-anchor="middle">USD per 100 benchmark tasks</text>
              </g>
            </svg>
          </div>
          <div class="benchmark__legend caption dim">
            <span><i class="benchmark__legend-eligible" /> Meets minimum</span>
            <span><i /> Below minimum</span>
            <span><i class="benchmark__legend-reference" /> Reference only</span>
          </div>
          <p class="benchmark__inspect caption" aria-live="polite">
            <template v-if="inspected"><strong>{{ inspected.name }}</strong> · {{ describeEffort(inspected) }} · {{ formatScore(inspected.intelligence_index) }} index · {{ formatUsd(inspected.usd_per_100_tasks) }} / 100 tasks<span v-if="!supported.has(inspected.pair_id)"> · Reference only</span></template>
            <span v-else class="dim">Select a dot to inspect its benchmark.</span>
          </p>
        </div>
      </div>
      <div class="benchmark__mobile-options">
        <details><summary>Compare model efforts</summary>
          <label class="benchmark__select caption">Highlight model
            <select v-model="highlight" class="field" aria-label="Highlight a model">
              <option value="">None</option>
              <option v-for="item in modelChoices" :key="item.model_key" :value="item.model_key">{{ item.name }}</option>
            </select>
          </label>
        </details>
        <details v-if="alternatives.length" class="benchmark__alternatives"><summary>Other qualifying models</summary>
          <button v-for="pair in alternatives" :key="pair.id" type="button" @click="inspect(pair)">
            <span><strong>{{ pair.name }}</strong><small>{{ describeEffort(pair) }} · {{ formatScore(pair.intelligence_index) }}</small></span>
            <span>{{ formatUsd(pair.usd_per_100_tasks) }}</span>
          </button>
        </details>
      </div>
      <footer class="benchmark__source caption dim">
        <span>{{ points.length }} benchmarks · {{ supported.size }} supported here</span>
        <a :href="sourceUrl" target="_blank" rel="noopener noreferrer">Artificial Analysis · Index v{{ benchmark.version }}</a>
      </footer>
    </div>
    <p class="caption dim benchmark__note">Benchmark costs are not what you pay for chats. Fallbacks stay with the same provider and still meet the minimum. Session failover may reuse a working fallback.</p>
  </section>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { formatScore, formatUsd, scatterLayout } from '../../model-tiers'
import { effortLabel } from '../../reasoning'

const props = defineProps({ benchmark: { type: Object, required: true }, levels: { type: Array, required: true },
  providers: { type: Array, required: true }, sourceUrl: { type: String, required: true } })
const tier = ref('smart')
const providerId = ref('')
const highlight = ref('')
const inspected = ref(null)
const plot = ref(null)
const width = ref(640)
let observer, frame
onMounted(() => {
  observer = new ResizeObserver(([entry]) => {
    const next = Math.floor(entry.contentRect.width)
    cancelAnimationFrame(frame)
    if (next > 0 && next !== width.value) frame = requestAnimationFrame(() => { width.value = next })
  })
  observer.observe(plot.value)
})
onUnmounted(() => { observer?.disconnect(); cancelAnimationFrame(frame) })
watch(() => props.providers, providers => {
  if (!providers.some(provider => provider.integration === providerId.value)) {
    providerId.value = (providers.find(provider => provider.benchmark_pairs?.length) || providers[0])?.integration || ''
  }
}, { immediate: true })
watch(() => props.benchmark, () => { inspected.value = null })
const provider = computed(() => props.providers.find(item => item.integration === providerId.value))
const level = computed(() => props.levels.find(item => item.key === tier.value))
const tierRoute = computed(() => provider.value?.tiers[tier.value])
const winner = computed(() => tierRoute.value?.primary)
const alternatives = computed(() => tierRoute.value?.fallbacks?.slice(0, 3) || [])
const points = computed(() => props.benchmark.points)
const supported = computed(() => new Set((provider.value?.benchmark_pairs || []).map(pair => pair.pair_id)))
const modelChoices = computed(() => [...new Map(points.value.map(p => [p.model_key, p])).values()]
  .sort((a, b) => a.name.localeCompare(b.name) || a.model_key.localeCompare(b.model_key)))
const rank = point => point.pair_id === winner.value?.pair_id ? 3 : highlight.value && point.model_key === highlight.value ? 2 : supported.value.has(point.pair_id) ? 1 : 0
const orderedPoints = computed(() => points.value.slice().sort((a, b) => rank(a) - rank(b)))
const effortOrder = ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max']
const trace = computed(() => points.value.filter(point => point.model_key === highlight.value && point.benchmark_reasoning_effort)
  .sort((a, b) => effortOrder.indexOf(a.benchmark_reasoning_effort) - effortOrder.indexOf(b.benchmark_reasoning_effort)))
const hasZero = computed(() => points.value.some(point => point.usd_per_100_tasks === 0))
const layout = computed(() => scatterLayout([
  ...points.value.map(point => ({ ...point, usd_per_100_requests: point.usd_per_100_tasks })),
  ...props.levels.map(item => ({ intelligence_index: item.min_score }))
], { width: Math.max(230, width.value), height: width.value < 400 ? 310 : 380, reserveZeroLane: hasZero.value }))
const xTicks = computed(() => layout.value.xTicks.filter((_, i) => width.value >= 540 || i % 2 === 0))
const x = point => layout.value.px(point.usd_per_100_tasks)
const y = point => layout.value.py(point.intelligence_index)
const floorY = computed(() => layout.value.py(level.value?.min_score))
const eligible = point => supported.value.has(point.pair_id) && point.intelligence_index >= (level.value?.min_score ?? 0)
const describeEffort = point => point.benchmark_reasoning_effort === 'none' ? 'No reasoning' : point.benchmark_reasoning_effort ? `${effortLabel(point.benchmark_reasoning_effort)} reasoning` : 'Effort not reported'
const pointLabel = point => `${point.name}, ${describeEffort(point)}, index ${formatScore(point.intelligence_index)}, ${formatUsd(point.usd_per_100_tasks)} per 100 benchmark tasks${supported.value.has(point.pair_id) ? '' : ', reference only'}`
function inspect (point) { inspected.value = point; highlight.value = point.model_key }
</script>

<style scoped>
.benchmark__intro h3 { margin: 0 0 5px; font-size: 1.125rem; letter-spacing: -.025em; }
.benchmark__intro p, .benchmark__note { margin: 0; }
.benchmark__board { border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface); margin-block: 12px 9px; container: benchmark / inline-size; }
.benchmark__controls, .benchmark__source { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; padding: 10px 12px; }
.benchmark__controls { border-bottom: 1px solid var(--border); }
.benchmark__tiers { display: flex; flex-wrap: wrap; gap: 3px; }
.benchmark__tiers .btn { min-width: 0; white-space: normal; }
.benchmark__tiers .btn span { color: var(--text-muted); }
.benchmark__tiers [aria-pressed=true] { border-color: var(--accent); background: var(--accent-soft); color: var(--accent); }
.benchmark__tiers [aria-pressed=true] span { color: inherit; }
.benchmark__select { display: flex; align-items: center; gap: 6px; min-width: 0; white-space: nowrap; }
.benchmark__select select { min-width: 0; max-width: 100%; width: auto; }
.benchmark__body { display: grid; grid-template-columns: minmax(0, 1fr) minmax(190px, 24%); }
.benchmark__pick { grid-column: 2; grid-row: 1; padding: 14px; min-width: 0; border-left: 1px solid var(--border); }
.benchmark__pick h4 { font-size: 1.125rem; line-height: 1.25; margin: 4px 0; overflow-wrap: anywhere; }
.benchmark__pick p { margin: 0; }
.benchmark__pick-label { color: var(--accent); font-weight: 600; }
.benchmark__stats { display: flex; flex-wrap: wrap; gap: 8px 18px; margin: 10px 0 0; }
.benchmark__stats div { display: flex; flex-direction: column-reverse; }
.benchmark__stats dt, .benchmark__alternatives small { color: var(--text-muted); font-size: .6875rem; }
.benchmark__stats dd { margin: 0; font-size: 1.1rem; font-weight: 600; font-variant-numeric: tabular-nums; }
.benchmark__desktop-options { border-top: 1px solid var(--border); padding-top: 10px; margin-top: 12px; }
.benchmark__desktop-options label { align-items: stretch; flex-direction: column; }
.benchmark__alternatives h5 { margin: 12px 0 4px; font-size: .75rem; }
.benchmark__alternatives button { display: flex; justify-content: space-between; gap: 8px; width: 100%; border: 0; border-bottom: 1px solid var(--border); padding: 6px 0; background: none; color: var(--text); font: inherit; font-size: .75rem; text-align: left; cursor: pointer; }
.benchmark__alternatives small { display: block; }
.benchmark__plot { grid-column: 1; grid-row: 1; min-width: 0; padding: 8px 10px 0; }
.benchmark__svg-wrap svg { display: block; width: 100%; touch-action: pan-y pinch-zoom; }
.benchmark__zone { fill: var(--accent-soft); opacity: .63; }
.benchmark__grid { stroke: var(--border); }
.benchmark__floor { stroke: var(--accent); stroke-dasharray: 4 4; }
.benchmark__axis, .benchmark__floor-label { fill: var(--text-muted); font-size: 11px; font-variant-numeric: tabular-nums; }
.benchmark__floor-label { fill: var(--accent); font-weight: 600; }
.benchmark__trace { fill: none; stroke: var(--accent); stroke-width: 2; }
.benchmark__dot, .benchmark__legend i { fill: var(--text-muted); background: var(--text-muted); }
.benchmark__point--eligible .benchmark__dot, .benchmark__legend .benchmark__legend-eligible { fill: var(--accent); background: var(--accent); }
.benchmark__point--reference .benchmark__dot { fill: var(--surface); stroke: var(--text-muted); opacity: .6; }
.benchmark__point--highlight .benchmark__dot { stroke: var(--accent); stroke-width: 1.5; }
.benchmark__ring { fill: none; stroke: var(--accent); stroke-width: 1.5; }
.benchmark__hit { fill: transparent; cursor: pointer; }
.benchmark__hit:hover, .benchmark__hit:focus-visible { stroke: var(--accent); outline: none; }
.benchmark__legend { display: flex; flex-wrap: wrap; gap: 3px 12px; justify-content: center; }
.benchmark__legend i { display: inline-block; width: 7px; height: 7px; border-radius: 50%; }
.benchmark__legend .benchmark__legend-reference { background: transparent; border: 1px solid var(--text-muted); }
.benchmark__inspect { margin: 8px 0 0; min-height: 38px; padding: 8px 2px; border-top: 1px solid var(--border); overflow-wrap: anywhere; }
.benchmark__source { border-top: 1px solid var(--border); }
.benchmark__source a { color: var(--accent); }
.benchmark__floor-label { paint-order: stroke; stroke: var(--surface); stroke-width: 3px; }
.benchmark__alternatives button > span:last-child { white-space: nowrap; }
.benchmark__mobile-options { display: none; }
@container benchmark (max-width: 630px) {
  .benchmark__controls { flex-direction: column; align-items: stretch; }
  .benchmark__tiers { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); }
  .benchmark__tiers .btn { display: grid; justify-items: center; padding: 3px; min-height: 44px; overflow-wrap: anywhere; line-height: 1.2; }
  .benchmark__select select { flex: 1; }
  .benchmark__body { display: flex; flex-direction: column; }
  .benchmark__pick { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; background: var(--accent-soft); padding: 10px 12px; border-left: 0; }
  .benchmark__stats { margin: 0; gap: 10px; }
  .benchmark__desktop-options { display: none; }
  .benchmark__mobile-options { display: block; }
  .benchmark__mobile-options details { padding: 0 12px 6px; border-top: 1px solid var(--border); }
  .benchmark__mobile-options summary { cursor: pointer; padding: 10px 0 4px; font-size: .8125rem; }
}
</style>
