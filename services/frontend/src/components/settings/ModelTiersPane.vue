<template>
  <section id="model-tiers-overview" class="tiers">
    <header class="tiers__head">
      <div>
        <h2 class="settings__title">Model tiers</h2>
        <p class="tiers__intro">
          Daily OpenRouter intelligence benchmarks clustered into four tiers using your usage-weighted composite price.
          Each provider maps onto these global tiers and routes along the Pareto frontier with automatic same-provider fallback.
        </p>
      </div>
      <div class="tiers__actions">
        <button class="btn btn--outline btn--sm" :disabled="refreshing || loading" @click="refreshNow">
          <span class="material-icons" aria-hidden="true">refresh</span>
          {{ refreshing ? 'Refreshing…' : 'Refresh now' }}
        </button>
      </div>
    </header>

    <div v-if="error" class="tiers__error" role="alert">
      <span>{{ error }}</span>
      <button class="btn btn--sm btn--outline" @click="load">Retry</button>
    </div>

    <div v-if="data?.last_error" class="tiers__notice" role="status">
      Last scheduled refresh failed ({{ data.last_error }}). Showing the previous snapshot.
    </div>

    <p v-if="loading && !data" class="caption dim tiers__loading" role="status">Loading model tier analysis…</p>

    <div v-else-if="data && !data.ready" class="tiers__empty">
      <p>No OpenRouter benchmark snapshot has been fetched yet.</p>
      <button class="btn btn--primary btn--sm" :disabled="refreshing" @click="refreshNow">
        {{ refreshing ? 'Fetching benchmarks…' : 'Fetch OpenRouter benchmarks' }}
      </button>
    </div>

    <template v-else-if="data">
      <!-- Top strip: composite price formula, token mix & daily schedule -->
      <div class="tiers__summary">
        <div class="tiers__card">
          <span class="tiers__eyebrow">Composite price formula</span>
          <strong class="tiers__formula">
            {{ formatPercent(weights.input) }} in
            + {{ formatPercent(weights.output) }} out
            <template v-if="data.usage?.uses_cache_pricing">
              + {{ formatPercent(weights.cache_read) }} cache read
              + {{ formatPercent(weights.cache_write) }} cache write
            </template>
          </strong>
          <p class="caption dim">
            <template v-if="data.usage?.source === 'usage'">
              Adapted from {{ compact(data.usage.tokens.total) }} reported tokens across {{ data.usage.responses.toLocaleString() }} model responses (last {{ data.usage.days }} days).
            </template>
            <template v-else>
              Using default 90% input / 10% output mix until token usage is recorded.
            </template>
          </p>
        </div>
        <div class="tiers__card">
          <span class="tiers__eyebrow">Daily benchmark refresh</span>
          <strong>{{ refreshedLabel }}</strong>
          <p class="caption dim">
            {{ data.stats?.scored_models }} scored non-batch models
            · {{ data.stats?.excluded_batch }} batch &amp; {{ data.stats?.excluded_unscored }} unscored omitted.
            Next check {{ nextRefreshLabel }}.
          </p>
        </div>
      </div>

      <!-- Scatter plot section -->
      <section id="model-tiers-chart" class="tiers__section" aria-label="Intelligence vs composite price scatter plot">
        <div class="tiers__section-head">
          <div>
            <h3>Intelligence vs. composite price</h3>
            <p class="caption dim">
              Upper-left is smarter and cheaper. Diamonds mark k-means centroids; ringed dots lie on the Pareto frontier.
            </p>
          </div>
          <label class="tiers__scope">
            View
            <select v-model="selectedProvider" class="field" aria-label="Filter scatter plot by provider">
              <option value="__all__">All OpenRouter reference models ({{ data.models.length }})</option>
              <option v-for="prov in providerList" :key="prov.integration" :value="prov.integration">
                {{ prov.label }} ({{ prov.matched_models }} mapped)
              </option>
            </select>
          </label>
        </div>

        <div class="tiers__plot-wrap">
          <svg
            :viewBox="`0 0 ${layout.width} ${layout.height}`"
            class="tiers__svg"
            role="img"
            aria-label="Scatter plot of model intelligence index against usage-weighted composite price per million tokens"
          >
            <!-- Grid lines -->
            <g class="tiers__grid">
              <line
                v-for="tick in layout.yTicks" :key="`y-${tick.value}`"
                :x1="layout.pad.left" :x2="layout.plotRight" :y1="tick.y" :y2="tick.y"
              />
              <line
                v-for="tick in layout.xTicks" :key="`x-${tick.value}`"
                :x1="tick.x" :x2="tick.x" :y1="layout.pad.top" :y2="layout.plotBottom"
              />
              <line
                :x1="layout.dividerX" :x2="layout.dividerX" :y1="layout.pad.top" :y2="layout.plotBottom"
                stroke-dasharray="4 4" class="tiers__divider"
              />
            </g>

            <!-- Cluster envelopes (observed global hulls) -->
            <g v-for="hull in envelopes" :key="`hull-${hull.tier}`">
              <polygon
                v-if="hull.points.length >= 3"
                :points="hull.points.map(p => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(' ')"
                :fill="hull.color"
                fill-opacity="0.07"
                :stroke="hull.color"
                stroke-opacity="0.28"
                stroke-width="1"
              />
            </g>

            <!-- Background OpenRouter dots dimmed when viewing a single provider -->
            <g v-if="selectedProvider !== '__all__'" class="tiers__bg-dots">
              <circle
                v-for="m in data.models" :key="`bg-${m.id}`"
                :cx="layout.px(m.composite_usd_per_million)"
                :cy="layout.py(m.intelligence_index)"
                r="3.2"
                :fill="TIER_META[m.tier]?.hex || '#888'"
                fill-opacity="0.18"
              />
            </g>

            <!-- Active dots (global or provider-mapped) -->
            <g>
              <g
                v-for="m in activePlotModels" :key="`pt-${m.id}`"
                class="tiers__point"
                tabindex="0"
                role="button"
                :aria-label="`${m.name}, ${TIER_META[m.tier]?.label} tier, intelligence ${formatScore(m.intelligence_index)}, composite ${formatUsdPerMillion(m.composite_usd_per_million)} per million`"
                @mouseenter="hovered = m"
                @mouseleave="hovered = null"
                @focus="hovered = m"
                @blur="hovered = null"
                @click="pinned = pinned?.id === m.id ? null : m"
              >
                <circle
                  v-if="m.pareto_frontier"
                  :cx="layout.px(m.composite_usd_per_million)"
                  :cy="layout.py(m.intelligence_index)"
                  r="8.2"
                  fill="none"
                  :stroke="TIER_META[m.tier]?.hex"
                  stroke-width="1.6"
                  stroke-opacity="0.7"
                />
                <circle
                  :cx="layout.px(m.composite_usd_per_million)"
                  :cy="layout.py(m.intelligence_index)"
                  :r="hovered?.id === m.id || pinned?.id === m.id ? 6.5 : 4.8"
                  :fill="TIER_META[m.tier]?.hex"
                  stroke="var(--surface, #fff)"
                  stroke-width="1.3"
                />
              </g>
            </g>

            <!-- Global k-means centroids -->
            <g class="tiers__centroids">
              <path
                v-for="cl in data.clusters" :key="`c-${cl.tier}`"
                :d="diamondPath(layout.px(cl.centroid_composite_usd_per_million), layout.py(cl.centroid_intelligence), 7)"
                fill="var(--surface, #fff)"
                :stroke="TIER_META[cl.tier]?.hex"
                stroke-width="2.2"
              />
            </g>

            <!-- Axis labels -->
            <g class="tiers__axes">
              <text
                v-for="tick in layout.yTicks" :key="`yl-${tick.value}`"
                :x="layout.pad.left - 10" :y="tick.y + 4" text-anchor="end"
              >{{ tick.value }}</text>
              <text :x="layout.freeX" :y="layout.plotBottom + 18" text-anchor="middle">Free</text>
              <text
                v-for="tick in layout.xTicks" :key="`xl-${tick.value}`"
                :x="tick.x" :y="layout.plotBottom + 18" text-anchor="middle"
              >{{ tick.label }}</text>
              <text :x="layout.pad.left" :y="14" class="tiers__axis-title">Intelligence index ↑</text>
              <text :x="(layout.logLeft + layout.plotRight) / 2" :y="layout.height - 6" text-anchor="middle" class="tiers__axis-title">
                Composite price (USD / 1M tokens, log scale)
              </text>
            </g>
          </svg>

          <!-- Inspector bar below plot -->
          <div class="tiers__inspector" role="status" aria-live="polite">
            <template v-if="inspected">
              <span class="tiers__badge" :style="{ '--tier-color': TIER_META[inspected.tier]?.hex }">
                {{ TIER_META[inspected.tier]?.label }}
              </span>
              <strong>{{ inspected.name }}</strong>
              <span class="mono caption dim">{{ inspected.id }}</span>
              <span class="tiers__stat">Intelligence <strong>{{ formatScore(inspected.intelligence_index) }}</strong></span>
              <span class="tiers__stat">Composite <strong>{{ formatUsdPerMillion(inspected.composite_usd_per_million) }}</strong>/1M</span>
              <span class="tiers__stat caption dim">
                In {{ formatUsdPerMillion(inspected.input_usd_per_million) }} · Out {{ formatUsdPerMillion(inspected.output_usd_per_million) }}
                <template v-if="inspected.cache_read_usd_per_million != null">
                  · Cache read {{ formatUsdPerMillion(inspected.cache_read_usd_per_million) }}
                </template>
              </span>
              <span v-if="inspected.pareto_frontier" class="chip chip--success">Pareto frontier</span>
              <span v-else-if="inspected.pareto_rank" class="caption dim">Pareto rank #{{ inspected.pareto_rank }}</span>
            </template>
            <span v-else class="caption dim">
              Hover or click any model dot to inspect its intelligence index, composite price, and Pareto rank.
            </span>
          </div>
        </div>

        <!-- Four cluster cards -->
        <div class="tiers__clusters">
          <div v-for="cl in data.clusters" :key="cl.tier" class="tiers__cluster" :style="{ '--tier-color': TIER_META[cl.tier]?.hex }">
            <div class="tiers__cluster-head">
              <strong>{{ cl.label }}</strong>
              <span class="caption dim">{{ cl.count }} models</span>
            </div>
            <div class="tiers__cluster-metrics">
              <div><span class="caption dim">Centroid score</span><strong>{{ formatScore(cl.centroid_intelligence) }}</strong></div>
              <div><span class="caption dim">Mean composite</span><strong>{{ formatUsdPerMillion(cl.mean_composite_usd_per_million) }}</strong></div>
            </div>
            <p class="caption dim">
              Score {{ formatScore(cl.score_range[0]) }}–{{ formatScore(cl.score_range[1]) }}
              · {{ cl.frontier_count }} on frontier
            </p>
          </div>
        </div>
      </section>

      <!-- Per-provider Pareto fallback mapping -->
      <section id="model-tiers-providers" class="tiers__section" aria-label="Per-provider tier mapping and fallback order">
        <div class="tiers__section-head">
          <div>
            <h3>Per-provider Pareto routing &amp; fallback order</h3>
            <p class="caption dim">
              Providers inherit the global tiers above without re-clustering. Selecting a tier for an agent starts with rank #1
              and automatically retries the next same-provider model on transient or unavailability errors.
            </p>
          </div>
        </div>

        <p v-if="!providerList.length" class="caption dim">
          No configured model integrations have discovered models yet. Add a provider under <strong>Agents &amp; models</strong>.
        </p>

        <div v-for="prov in providerList" :key="prov.integration" class="tiers__provider">
          <header class="tiers__provider-head">
            <div>
              <h4>{{ prov.label }}</h4>
              <span class="caption dim">
                {{ prov.matched_models }} of {{ prov.total_models }} models mapped to OpenRouter benchmarks
                · {{ prov.available_tiers.length }}/4 tiers available
              </span>
            </div>
            <button
              class="btn btn--sm btn--outline"
              type="button"
              @click="selectedProvider = selectedProvider === prov.integration ? '__all__' : prov.integration"
            >
              {{ selectedProvider === prov.integration ? 'Show all on chart' : 'Highlight on chart' }}
            </button>
          </header>

          <div class="tiers__provider-grid">
            <div
              v-for="tierKey in TIER_ORDER"
              :key="`${prov.integration}-${tierKey}`"
              class="tiers__tier-box"
              :class="{ 'tiers__tier-box--empty': !prov.tiers[tierKey]?.available }"
              :style="{ '--tier-color': TIER_META[tierKey]?.hex }"
            >
              <div class="tiers__tier-box-head">
                <strong>{{ TIER_META[tierKey].label }}</strong>
                <span v-if="prov.tiers[tierKey]?.available" class="caption dim">
                  {{ prov.tiers[tierKey].count }} model{{ prov.tiers[tierKey].count === 1 ? '' : 's' }}
                </span>
                <span v-else class="caption dim">Unavailable</span>
              </div>

              <template v-if="prov.tiers[tierKey]?.available">
                <ol class="tiers__chain">
                  <li v-for="(m, idx) in prov.tiers[tierKey].models" :key="m.id" class="tiers__chain-item">
                    <span class="tiers__rank" :class="{ 'tiers__rank--primary': idx === 0 }">
                      {{ idx === 0 ? 'Primary' : `Retry ${idx}` }}
                    </span>
                    <div class="tiers__chain-body">
                      <span class="truncate" :title="m.id">{{ m.name }}</span>
                      <span class="caption dim mono">
                        score {{ formatScore(m.intelligence_index) }} · {{ formatUsdPerMillion(m.composite_usd_per_million) }}/1M
                        <template v-if="m.pareto_frontier"> · frontier</template>
                      </span>
                    </div>
                  </li>
                </ol>
              </template>
              <p v-else class="caption dim tiers__tier-empty-note">
                No {{ TIER_META[tierKey].label.toLowerCase() }}-tier models mapped for {{ prov.label }}.
              </p>
            </div>
          </div>
        </div>
      </section>
    </template>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../../api'
import { actions } from '../../store'
import { compactTokens } from '../../usage'
import {
  TIER_META,
  TIER_ORDER,
  convexHull,
  formatPercent,
  formatScore,
  formatUsdPerMillion,
  scatterLayout
} from '../../model-tiers'

const data = ref(null)
const loading = ref(false)
const refreshing = ref(false)
const error = ref('')
const selectedProvider = ref('__all__')
const hovered = ref(null)
const pinned = ref(null)

const compact = value => compactTokens(value)
const weights = computed(() => data.value?.usage?.weights || { input: 0.9, output: 0.1, cache_read: 0, cache_write: 0 })
const providerList = computed(() => Object.values(data.value?.providers || {}))
const inspected = computed(() => hovered.value || pinned.value)

const layout = computed(() => scatterLayout(data.value?.models || []))

const envelopes = computed(() => {
  const models = data.value?.models || []
  return TIER_ORDER.map(tier => {
    const pts = models
      .filter(m => m.tier === tier)
      .map(m => [layout.value.px(m.composite_usd_per_million), layout.value.py(m.intelligence_index)])
    return { tier, color: TIER_META[tier].hex, points: convexHull(pts) }
  })
})

const activePlotModels = computed(() => {
  if (!data.value?.ready) return []
  if (selectedProvider.value === '__all__') return data.value.models || []
  const prov = data.value.providers?.[selectedProvider.value]
  if (!prov) return []
  return TIER_ORDER.flatMap(tier => prov.tiers[tier]?.models || [])
})

const formatRelative = (epoch) => {
  if (!epoch) return '—'
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(epoch * 1000))
}
const refreshedLabel = computed(() => formatRelative(data.value?.fetched_at))
const nextRefreshLabel = computed(() => formatRelative(data.value?.next_refresh_at))

function diamondPath (x, y, r) {
  return `M ${x} ${y - r} L ${x + r} ${y} L ${x} ${y + r} L ${x - r} ${y} Z`
}

async function load () {
  loading.value = true
  error.value = ''
  try {
    data.value = await api.modelTiers()
  } catch (err) {
    error.value = err.message || 'Could not load model tiers.'
  } finally {
    loading.value = false
  }
}

async function refreshNow () {
  refreshing.value = true
  error.value = ''
  try {
    data.value = await api.refreshModelTiers()
    await actions.loadCatalog(true)
  } catch (err) {
    error.value = err.message || 'Could not refresh OpenRouter benchmarks.'
  } finally {
    refreshing.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.tiers { display: flex; flex-direction: column; gap: 24px; }
.tiers__head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.tiers__intro { margin: 6px 0 0; color: var(--text-dim); max-width: 68ch; font-size: 0.875rem; line-height: 1.5; }
.tiers__actions { display: flex; gap: 8px; flex: none; }
.tiers__actions .material-icons { font-size: 1rem; margin-right: 4px; }
.tiers__error { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 14px; border-radius: 8px; border: 1px solid var(--danger, #c43e3e); background: color-mix(in srgb, var(--danger, #c43e3e) 10%, transparent); font-size: 0.875rem; }
.tiers__notice { padding: 10px 14px; border-radius: 8px; border: 1px solid var(--border); background: var(--surface-alt, var(--surface)); font-size: 0.8125rem; color: var(--text-dim); }
.tiers__empty { padding: 28px; border: 1px dashed var(--border); border-radius: 10px; display: flex; flex-direction: column; align-items: flex-start; gap: 12px; }
.tiers__summary { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.tiers__card { padding: 14px 16px; border: 1px solid var(--border); border-radius: 10px; background: var(--surface); display: flex; flex-direction: column; gap: 4px; }
.tiers__card p { margin: 2px 0 0; }
.tiers__eyebrow { font-size: 0.6875rem; font-weight: 700; letter-spacing: 0.05em; text-transform: uppercase; color: var(--text-dim); }
.tiers__formula { font-variant-numeric: tabular-nums; font-size: 0.9375rem; }

.tiers__section { display: flex; flex-direction: column; gap: 14px; padding-top: 8px; border-top: 1px solid var(--border); }
.tiers__section-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; flex-wrap: wrap; }
.tiers__section-head h3 { margin: 0; font-size: 1rem; font-weight: 600; }
.tiers__section-head p { margin: 4px 0 0; }
.tiers__scope { display: flex; align-items: center; gap: 8px; font-size: 0.8125rem; color: var(--text-dim); }
.tiers__scope .field { min-width: 220px; }

.tiers__plot-wrap { border: 1px solid var(--border); border-radius: 10px; background: var(--surface); overflow: hidden; }
.tiers__svg { display: block; width: 100%; height: auto; max-height: 440px; }
.tiers__grid line { stroke: var(--border); stroke-width: 1; opacity: 0.6; }
.tiers__divider { stroke: var(--text-dim); opacity: 0.45; }
.tiers__axes text { fill: var(--text-dim); font-size: 11px; font-variant-numeric: tabular-nums; }
.tiers__axis-title { font-weight: 600; font-size: 11px; fill: var(--text); }
.tiers__point { cursor: pointer; outline: none; }
.tiers__point:focus-visible circle { stroke: var(--accent); stroke-width: 2.4; }
.tiers__inspector { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; padding: 10px 14px; border-top: 1px solid var(--border); background: var(--bg); font-size: 0.8125rem; min-height: 42px; }
.tiers__badge { padding: 2px 8px; border-radius: 999px; font-size: 0.75rem; font-weight: 600; color: #fff; background: var(--tier-color); }
.tiers__stat { font-variant-numeric: tabular-nums; }

.tiers__clusters { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.tiers__cluster { padding: 12px 14px; border: 1px solid var(--border); border-left: 3px solid var(--tier-color); border-radius: 8px; background: var(--surface); display: flex; flex-direction: column; gap: 6px; }
.tiers__cluster p { margin: 0; }
.tiers__cluster-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.tiers__cluster-head strong { color: var(--tier-color); font-size: 0.9375rem; }
.tiers__cluster-metrics { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; font-variant-numeric: tabular-nums; }
.tiers__cluster-metrics div { display: flex; flex-direction: column; gap: 2px; }

.tiers__provider { border: 1px solid var(--border); border-radius: 10px; background: var(--surface); padding: 16px; display: flex; flex-direction: column; gap: 14px; }
.tiers__provider-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.tiers__provider-head h4 { margin: 0 0 2px; font-size: 0.9375rem; font-weight: 600; }
.tiers__provider-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.tiers__tier-box { border: 1px solid var(--border); border-top: 2px solid var(--tier-color); border-radius: 8px; padding: 12px; background: var(--bg); display: flex; flex-direction: column; gap: 10px; }
.tiers__tier-box--empty { opacity: 0.65; }
.tiers__tier-box-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.tiers__tier-box-head strong { color: var(--tier-color); font-size: 0.875rem; }
.tiers__tier-empty-note { margin: 0; }
.tiers__chain { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 8px; }
.tiers__chain-item { display: flex; align-items: flex-start; gap: 8px; min-width: 0; }
.tiers__rank { flex: none; font-size: 0.6875rem; font-weight: 600; padding: 2px 6px; border-radius: 4px; border: 1px solid var(--border); color: var(--text-dim); margin-top: 1px; }
.tiers__rank--primary { background: var(--tier-color); border-color: var(--tier-color); color: #fff; }
.tiers__chain-body { display: flex; flex-direction: column; min-width: 0; font-size: 0.8125rem; }

@media (max-width: 900px) {
  .tiers__summary, .tiers__provider-grid { grid-template-columns: minmax(0, 1fr); }
  .tiers__clusters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 560px) {
  .tiers__clusters { grid-template-columns: minmax(0, 1fr); }
}
</style>
