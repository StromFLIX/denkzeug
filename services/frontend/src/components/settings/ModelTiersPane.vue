<template>
  <section :id="`model-tiers-${destination}`" class="tiers">
    <SettingsPageHeader :title="destination === 'levels' ? 'Intelligence levels' : destination === 'failover' ? 'Session failover' : 'Model tiers overview'">
<template #actions>
      <div v-if="isAdmin && destination === 'overview' && data?.ready && !error" class="tiers__actions">
        <button class="btn btn--outline btn--sm" :disabled="refreshing || loading" @click="refreshNow">
          <span class="material-icons" aria-hidden="true">refresh</span>
          {{ refreshing ? 'Refreshing…' : 'Refresh now' }}
        </button>
      </div>
    </template></SettingsPageHeader>

    <div v-if="error" class="tiers__error" role="alert">
      <span>{{ error }}</span>
      <button class="btn btn--sm btn--outline" @click="load">Retry</button>
    </div>

    <section v-if="data && destination === 'overview'" id="model-tiers-benchmark" class="tiers__benchmark" aria-labelledby="benchmark-routing-title">
      <h3 id="benchmark-routing-title">Benchmark routing</h3>
      <p class="caption dim">{{ data.benchmark ? `On · Artificial Analysis · Updated ${refreshedLabel}` : data.ready ? 'Off · Using OpenRouter estimates.' : 'Off · No ranking feed connected.' }}</p>
      <form v-if="isAdmin && (!data.benchmark || replacingKey)" :aria-busy="savingBenchmark" @submit.prevent="connectBenchmark">
        <label for="tier-api-key" class="caption">Artificial Analysis API key</label>
        <div class="tiers__key-row">
          <input id="tier-api-key" v-model.trim="benchmarkKey" class="field" type="password" required maxlength="512"
            autocomplete="off" autocapitalize="none" spellcheck="false" :disabled="savingBenchmark" aria-describedby="tier-api-key-help" />
          <button type="submit" class="btn btn--primary" :disabled="!benchmarkKey || savingBenchmark || refreshing">
            {{ savingBenchmark ? 'Checking key…' : replacingKey ? 'Save new key' : 'Enable routing' }}
          </button>
          <button v-if="replacingKey" type="button" class="btn btn--outline" :disabled="savingBenchmark" @click="cancelReplacement">Cancel</button>
        </div>
        <p id="tier-api-key-help" class="caption dim"><a href="https://artificialanalysis.ai/data-api#access" target="_blank" rel="noopener noreferrer">Get a free API key</a> for internal use. This also uses OpenRouter reference data to match models. Use a key licensed for your deployment.</p>
      </form>
      <div v-else-if="isAdmin" class="tiers__key-row">
        <button type="button" class="btn btn--outline btn--sm" :disabled="savingBenchmark || refreshing" @click="replaceKey">Replace key</button>
        <button type="button" class="btn btn--outline btn--sm" :disabled="savingBenchmark || refreshing" @click="disconnectBenchmark">{{ savingBenchmark ? 'Disconnecting…' : 'Disconnect' }}</button>
      </div>
      <div v-if="isAdmin && data.ready" class="tiers__key-row">
        <button type="button" class="btn btn--outline btn--sm" :disabled="refreshing || loading || savingBenchmark" @click="disableRanking">Turn off ranking feeds</button>
        <p class="caption dim">Automatic tiers stop resolving without a feed. Manual groups still work.</p>
      </div>
      <p v-if="benchmarkError" role="alert" class="caption field-hint--bad">{{ benchmarkError }}</p>
    </section>

    <SettingsDisclosure v-if="data && isAdmin && destination === 'overview'" title="Manual model groups" :meta="`${Object.keys(manualDraft).length} groups`">
      <form class="tiers__level-form" @submit.prevent="saveManualGroups">
        <p class="caption dim">Choose a primary model and ordered fallbacks from the same provider. Manual groups override rankings for that provider and level and work without an external feed.</p>
        <div v-for="(ids, group) in manualDraft" :key="group" class="tiers__level-form">
          <strong>{{ manualLabel(group) }}</strong>
          <label v-for="(id, index) in ids" :key="index">{{ index === 0 ? 'Primary model' : `Fallback ${index}` }}
            <select v-model="ids[index]" class="field" required>
              <option value="" disabled>Choose model</option>
              <option v-if="id && !modelsFor(group).some(model => model.id === id)" :value="id">{{ id }} (not connected)</option>
              <option v-for="model in modelsFor(group)" :key="model.id" :value="model.id" :disabled="model.id !== id && ids.includes(model.id)">{{ model.name || model.id }}</option>
            </select>
            <button v-if="index > 0" type="button" class="btn btn--sm btn--outline" @click="ids.splice(index, 1)">Remove fallback {{ index }}</button>
          </label>
          <div class="tiers__key-row">
            <button type="button" class="btn btn--sm btn--outline" :disabled="ids.length >= Math.min(10, modelsFor(group).length)" @click="ids.push('')">Add fallback</button>
            <button type="button" class="btn btn--sm btn--outline" @click="delete manualDraft[group]">Remove group</button>
          </div>
        </div>
        <label v-if="availableGroups.length">Add a group
          <select class="field" value="" @change="addManualGroup">
            <option value="">Choose a provider and level</option>
            <option v-for="group in availableGroups" :key="group" :value="group">{{ manualLabel(group) }}</option>
          </select>
        </label>
        <p v-if="!availableGroups.length && !Object.keys(manualDraft).length" class="caption dim">Connect a model provider before creating a group.</p>
        <SettingsSaveBar save-label="Save groups" :dirty="manualDirty" :discard="resetManualDraft" :saving="savingManual" :error="manualError" />
      </form>
    </SettingsDisclosure>

    <div v-if="data?.last_error" class="tiers__notice" role="status">
      {{ data.benchmark ? 'Benchmark refresh failed' : 'Last scheduled refresh failed' }} ({{ data.last_error }}). Using the previous snapshot.
    </div>

    <p v-if="loading && !data" class="caption dim tiers__loading" role="status">Loading model tier analysis…</p>

    <div v-else-if="data && !data.ready && destination === 'overview'" class="tiers__empty">
      <p>Ranking feeds are off. You can still select individual models or use manual groups.</p>
      <button v-if="isAdmin" class="btn btn--primary btn--sm" :disabled="refreshing" @click="refreshNow">
        {{ refreshing ? 'Fetching benchmarks…' : 'Enable OpenRouter benchmarks' }}
      </button>
    </div>

    <template v-else-if="data">
      <section v-if="destination === 'levels'" id="model-level-settings">
        <form class="tiers__level-form" @submit.prevent="saveLevels">
          <p class="caption dim">A minimum, not a ceiling. Higher-scoring models also qualify for lower levels.</p>
          <div v-for="(level, i) in levelDraft" :key="level.key" class="tiers__level-inputs">
            <label :for="`level-name-${i}`">Name<input :id="`level-name-${i}`" v-model="level.name" class="field" required maxlength="32" :disabled="savingLevels" /></label>
            <label :for="`level-score-${i}`">Minimum intelligence<input :id="`level-score-${i}`" v-model.number="level.min_score" class="field" type="number" min="0" max="100" step="0.1" required :disabled="savingLevels" /></label>
          </div>
          <SettingsSaveBar save-label="Save levels" :discard="resetLevels" :dirty="levelsDirty" :saving="savingLevels"
            :status="levelsSaved ? 'Levels saved' : ''" :error="saveError" />
        </form>
      </section>
      <section v-else-if="destination === 'failover'" id="model-failover-settings">
        <p class="caption dim">Current policy: {{ failoverSummary }}</p>
        <form class="tiers__level-form" @submit.prevent="saveFailover">
          <p class="caption dim">When a tier fails over to a working fallback model in a chat, start follow-up turns from that working model instead of retrying the failing primary first.</p>
          <div class="tiers__failover-fields">
            <label class="tiers__check" for="failover-sticky-enabled">
              <input id="failover-sticky-enabled" v-model="failoverDraft.sticky_enabled" type="checkbox" :disabled="savingFailover" />
              <span>Resume from the working fallback model in the same chat</span>
            </label>
            <label class="tiers__minutes" for="failover-sticky-minutes">
              Keep while last agent reply is within (minutes)
              <input id="failover-sticky-minutes" v-model.number="failoverDraft.sticky_minutes" class="field" type="number" min="1" max="10080" step="1" required :disabled="savingFailover || !failoverDraft.sticky_enabled" />
            </label>
          </div>
          <SettingsSaveBar save-label="Save failover" :discard="resetFailover" :dirty="failoverDirty" :saving="savingFailover"
            :status="failoverSaved ? 'Failover settings saved' : ''" :error="saveError" />
        </form>
      </section>
      <template v-else>
      <BenchmarkTierChart v-if="data.benchmark" :benchmark="data.benchmark" :levels="data.levels" :providers="providerList" :source-url="data.source_url" />
      <template v-else>
      <SettingsDisclosure title="How selection works" :meta="`Updated ${refreshedLabel}`">
        <div class="tiers__method-body">
          <p>Each level sets a minimum intelligence score. Start with the lowest-cost qualifying model per 100 requests; fallback moves to the next price on the same provider. Dot colors show the highest minimum each model meets.</p>
          <p v-if="costBasis === 'workspace_and_openrouter_tokens'">
            100-request estimate: {{ compact(Math.round(promptPer100.total)) }} workspace prompt tokens/100 requests
            ({{ formatPercent(weights.input) }} input<template v-if="data.usage?.uses_cache_pricing"> · {{ formatPercent(weights.cache_read) }} cache read · {{ formatPercent(weights.cache_write) }} cache write</template>
            from {{ compact(data.usage.tokens.total) }} reported tokens across {{ compact(data.usage.requests || data.usage.responses) }} requests over {{ data.usage.days }} days)
            plus each model’s OpenRouter output &amp; reasoning tokens/100 requests.
          </p>
          <p v-else-if="costBasis === 'openrouter_tokens'">
            100-request estimate: OpenRouter median prompt &amp; cache volume ({{ compact(Math.round(promptPer100.total)) }} tokens/100 requests) plus each model’s observed output &amp; reasoning tokens/100 requests until workspace usage is reported.
          </p>
          <p v-else-if="costBasis === 'openrouter_requests'">
            100-request estimate: OpenRouter average billed cost per 100 requests.
          </p>
          <p v-else>
            100-request estimate from token rates: {{ formatPercent(weights.input) }} input + {{ formatPercent(weights.output) }} output
            <template v-if="data.usage?.uses_cache_pricing"> + {{ formatPercent(weights.cache_read) }} cache read + {{ formatPercent(weights.cache_write) }} cache write</template>.
            <template v-if="data.usage?.source === 'usage'">From {{ compact(data.usage.tokens.total) }} reported tokens over {{ data.usage.days }} days.</template>
            <template v-else>Default mix until usage is reported.</template>
          </p>
          <p>OpenRouter reference rates and request telemetry, not provider bills. Verbose or heavy-reasoning models move right even when per-token rates look low. Missing cache rates use input price. {{ data.stats?.excluded_batch }} batch and {{ data.stats?.excluded_unscored }} unscored entries omitted. Next daily check {{ nextRefreshLabel }}.</p>
          <p>New tier selections use the primary model’s benchmarked effort when supported, otherwise the provider default. These estimates are not specific to a reasoning effort.</p>
          <p>Fallback stays in the same provider and level. Authentication, billing and safety errors stop the request; completed tools are not replayed.</p>
        </div>
      </SettingsDisclosure>

      <!-- Scatter plot section -->
      <section id="model-tiers-chart" class="tiers__section" aria-label="Intelligence vs cost per 100 requests scatter plot">
        <div class="tiers__section-head">
          <div>
            <h3>Intelligence vs. cost per 100 requests</h3>
            <p class="caption dim">
              Smarter and cheaper toward the upper-left. Verbose models move right.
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
            aria-label="Scatter plot of model intelligence index against estimated cost per 100 requests"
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

            <g v-for="level in data.levels || []" :key="level.key">
              <line :x1="layout.pad.left" :x2="layout.plotRight" :y1="layout.py(level.min_score)" :y2="layout.py(level.min_score)"
                :stroke="TIER_META[level.key].color" stroke-opacity="0.4" stroke-dasharray="5 5" />
              <text :x="layout.plotRight - 4" :y="layout.py(level.min_score) - 5" text-anchor="end" class="tiers__breakpoint"
                :fill="TIER_META[level.key].color">{{ level.name }} ≥ {{ level.min_score }}</text>
            </g>

            <!-- Background OpenRouter dots dimmed when viewing a single provider -->
            <g v-if="selectedProvider !== '__all__'" class="tiers__bg-dots">
              <circle
                v-for="m in data.models" :key="`bg-${m.id}`"
                :cx="layout.px(modelCostPer100(m))"
                :cy="layout.py(m.intelligence_index)"
                r="3.2"
                :fill="TIER_META[m.tier]?.color || 'var(--text-dim)'"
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
                :opacity="m.tier_disabled ? 0.3 : 1"
                @keydown.enter.prevent="pinned = pinned?.id === m.id ? null : m"
                @keydown.space.prevent="pinned = pinned?.id === m.id ? null : m"
                :aria-label="`${m.name}, ${TIER_META[m.tier]?.label || 'Below minimum'} level, intelligence ${formatScore(m.intelligence_index)}, ${formatUsd(modelCostPer100(m))} per 100 requests`"
                @mouseenter="hovered = m"
                @mouseleave="hovered = null"
                @focus="hovered = m"
                @blur="hovered = null"
                @click="pinned = pinned?.id === m.id ? null : m"
              >
                <circle
                  v-if="m.pareto_frontier"
                  :cx="layout.px(modelCostPer100(m))"
                  :cy="layout.py(m.intelligence_index)"
                  r="8.2"
                  fill="none"
                  :stroke="TIER_META[m.tier]?.color"
                  stroke-width="1.6"
                  stroke-opacity="0.7"
                />
                <circle
                  :cx="layout.px(modelCostPer100(m))"
                  :cy="layout.py(m.intelligence_index)"
                  :r="hovered?.id === m.id || pinned?.id === m.id ? 6.5 : 4.8"
                  :fill="TIER_META[m.tier]?.color || 'var(--text-dim)'"
                  stroke="var(--surface, #fff)"
                  stroke-width="1.3"
                />
              </g>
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
                Estimated cost (USD / 100 requests, log scale)
              </text>
            </g>
          </svg>

          <!-- Inspector bar below plot -->
          <div class="tiers__inspector" role="status" aria-live="polite">
            <template v-if="inspected">
              <span class="tiers__badge" :style="{ '--tier-color': TIER_META[inspected.tier]?.color }">
                {{ TIER_META[inspected.tier]?.label || 'Below minimum' }}
              </span>
              <strong>{{ inspected.name }}</strong>
              <span v-if="inspected.tier_disabled" class="caption dim">Level disabled for this provider</span>
              <span class="tiers__stat">Intelligence <strong>{{ formatScore(inspected.intelligence_index) }}</strong></span>
              <span v-if="inspected.benchmark_reasoning_effort" class="tiers__stat">Benchmarked at <strong>{{ effortLabel(inspected.benchmark_reasoning_effort) }}</strong></span>
              <span class="tiers__stat">100 req <strong>{{ formatUsd(modelCostPer100(inspected)) }}</strong></span>
              <span v-if="modelOutputTokensPerRequest(inspected) != null" class="tiers__stat">
                Avg output <strong>{{ compact(modelOutputTokensPerRequest(inspected)) }}</strong>/req
              </span>
              <span v-if="inspected.openrouter_usd_per_100_requests != null && inspected.cost_source !== 'openrouter_requests'" class="tiers__stat caption dim">
                OpenRouter <strong>{{ formatUsd(inspected.openrouter_usd_per_100_requests) }}</strong>/100
              </span>
              <span class="tiers__stat caption dim">Rate <strong>{{ formatUsdPerMillion(inspected.composite_usd_per_million) }}</strong>/1M</span>

              <span v-if="inspected.pareto_frontier" class="chip chip--success">Pareto frontier</span>
              <span v-else-if="inspected.pareto_rank" class="caption dim">Pareto rank #{{ inspected.pareto_rank }}</span>
            </template>
            <span v-else class="caption dim">
              Select a dot to inspect a model. Horizontal lines mark intelligence minimums.
            </span>
          </div>
        </div>

        <!-- Four cluster cards -->
        <div class="tiers__clusters">
          <div v-for="cl in data.clusters" :key="cl.tier" class="tiers__cluster" :style="{ '--tier-color': TIER_META[cl.tier]?.color }">
            <div class="tiers__cluster-head">
              <strong>{{ cl.label }}</strong>
              <span class="caption dim">{{ cl.count }} qualify</span>
            </div>
            <div class="tiers__cluster-metrics">
              <div><span class="caption dim">Minimum intelligence</span><strong>≥ {{ formatScore(cl.min_score) }}</strong></div>
            </div>

          </div>
        </div>
      </section>

      </template>

      <!-- Per-provider fallback mapping -->
      <section id="model-tiers-providers" class="tiers__section" aria-label="Per-provider tier mapping and fallback order">
        <div class="tiers__section-head">
          <div>
            <h3>Provider levels</h3>
            <p class="caption dim">See each level’s primary model and open its fallback order.</p>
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
                {{ prov.available_tiers.length }} available levels
              </span>
            </div>
            <button v-if="!data.benchmark"
              class="btn btn--sm btn--outline"
              type="button"
              @click="selectedProvider = selectedProvider === prov.integration ? '__all__' : prov.integration"
            >
              {{ selectedProvider === prov.integration ? 'Show all' : 'Show on chart' }}
            </button>
          </header>

          <div class="tiers__provider-grid">
            <div v-for="tierKey in TIER_ORDER" :key="`${prov.integration}-${tierKey}`" class="tiers__level"
              :class="{ 'tiers__level--disabled': !prov.tiers[tierKey]?.available }">
              <button
                v-if="prov.tiers[tierKey]?.available"
                class="tiers__level-summary tiers__level-trigger"
                type="button"
                aria-haspopup="dialog"
                :aria-label="`${prov.label}, ${TIER_META[tierKey].label}: Primary ${prov.tiers[tierKey].primary.name}, ${fallbackLabel(prov.tiers[tierKey])}. View fallback order.`"
                @click="openChain($event.currentTarget, prov.integration, tierKey)"
              >
                <span class="tiers__level-heading"><i :style="{ background: TIER_META[tierKey].color }" aria-hidden="true" />{{ TIER_META[tierKey].label }}</span>
                <span class="tiers__level-model" :title="prov.tiers[tierKey].primary.name"><span class="caption dim">Primary:</span> {{ prov.tiers[tierKey].primary.name }}</span>
                <span class="tiers__level-action">
                  <span>{{ fallbackLabel(prov.tiers[tierKey]) }}</span>
                  <span class="material-icons" aria-hidden="true">chevron_right</span>
                </span>
              </button>
              <div v-else class="tiers__level-summary" aria-disabled="true">
                <span class="tiers__level-heading">{{ TIER_META[tierKey].label }}</span>
                <span v-if="prov.tiers[tierKey]?.disabled_reason === 'dominated'" class="caption dim">Better value in {{ prov.tiers[tierKey].dominated_by.map(t => TIER_META[t].label).join(', ') }}</span>
                <span v-else class="caption dim">{{ data.benchmark ? 'No qualifying pair' : 'No matched models' }}</span>
              </div>
            </div>
          </div>
        </div>
      </section>

      <q-dialog v-model="chainOpen" aria-labelledby="model-tier-chain-title" aria-describedby="model-tier-chain-context">
        <q-card v-if="activeChain" class="tiers__chain-dialog">
          <header class="tiers__chain-head">
            <div>
              <h2 id="model-tier-chain-title">Fallback order</h2>
              <p id="model-tier-chain-context" class="tiers__chain-context caption dim">
                {{ activeChain.provider.label }} / {{ activeChain.level.label }} · {{ fallbackLabel(activeChain.tier) }}
              </p>
            </div>
            <button type="button" class="btn btn--icon tiers__chain-close" aria-label="Close fallback order" data-autofocus @click="chainOpen = false">
              <span class="material-icons" aria-hidden="true">close</span>
            </button>
          </header>
          <div class="tiers__chain-scroll" role="region" aria-label="Model attempts in order" tabindex="0">
            <ol class="tiers__chain" role="list">
              <li v-for="(m, idx) in activeChain.tier.models" :key="m.id" class="tiers__chain-item">
                <span class="tiers__rank">{{ idx === 0 ? 'Primary' : `Retry ${idx}` }}</span>
                <div class="tiers__chain-model">
                  <strong>{{ m.name }}</strong>
                  <span class="caption dim">{{ m.id }}</span>
                  <span class="caption dim">Index {{ formatScore(m.intelligence_index) }}<template v-if="m.benchmark_reasoning_effort"> at {{ effortLabel(m.benchmark_reasoning_effort) }}</template><template v-if="modelOutputTokensPerRequest(m) != null"> · {{ compact(modelOutputTokensPerRequest(m)) }} out/req</template></span>
                </div>
                <span class="tiers__chain-cost"><strong>{{ formatUsd(m.usd_per_100_tasks ?? modelCostPer100(m)) }}</strong><span class="caption dim">{{ data.benchmark ? '/100 tasks' : '/100 req' }}</span></span>
              </li>
            </ol>
          </div>
        </q-card>
      </q-dialog>
      </template>
    </template>
  </section>
</template>

<script setup>
import BenchmarkTierChart from './BenchmarkTierChart.vue'
import SettingsPageHeader from './SettingsPageHeader.vue'
import SettingsDisclosure from './SettingsDisclosure.vue'
import SettingsSaveBar from './SettingsSaveBar.vue'
import { guardManagementDrafts } from './destination-pane-drafts.js'
import { useSettingsDestination } from '../../settings-destination.js'
const destination = useSettingsDestination()

import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from '../../api'
import { account } from '../../auth-session'
import { actions, onLiveEvent, store } from '../../store'
import { compactTokens } from '../../usage'
import { effortLabel } from '../../reasoning'
import {
  TIER_META as DEFAULT_TIER_META,
  TIER_ORDER,
  formatPercent,
  formatScore,
  formatUsd,
  formatUsdPerMillion,
  modelCostPer100,
  modelOutputTokensPerRequest,
  scatterLayout
} from '../../model-tiers'

const data = ref(null)
const loading = ref(false)
const refreshing = ref(false)
const isAdmin = computed(() => account.user?.role === 'admin')
const benchmarkKey = ref(''), benchmarkError = ref('')
const replacingKey = ref(false), savingBenchmark = ref(false)
const error = ref(''), saveError = ref('')
const selectedProvider = ref('__all__')
const hovered = ref(null)
const pinned = ref(null)
const levelDraft = ref([])
const savingLevels = ref(false)
const levelsSaved = ref(false)
const levelsDirty = computed(() => JSON.stringify(levelDraft.value) !== JSON.stringify(data.value?.levels || []))
const defaultFailover = () => ({ sticky_enabled: true, sticky_minutes: 60 })
const savedFailover = computed(() => ({
  sticky_enabled: data.value?.failover?.sticky_enabled ?? true,
  sticky_minutes: data.value?.failover?.sticky_minutes ?? 60
}))
const failoverDraft = ref(defaultFailover())
const savingFailover = ref(false)
const failoverSaved = ref(false)
const failoverDirty = computed(() => (
  failoverDraft.value.sticky_enabled !== savedFailover.value.sticky_enabled ||
  Number(failoverDraft.value.sticky_minutes) !== savedFailover.value.sticky_minutes
))
const manualDraft = ref({}), savedManual = ref({}), savingManual = ref(false), manualError = ref('')
const manualDirty = computed(() => JSON.stringify(manualDraft.value) !== JSON.stringify(savedManual.value))
const providerIds = computed(() => [...new Set(store.catalog.models.map(model => model.integration).filter(Boolean))].sort())
const availableGroups = computed(() => providerIds.value.flatMap(provider => TIER_ORDER.map(tier => `tier:${provider}:${tier}`)).filter(id => !(id in manualDraft.value)))
function modelsFor (group) { return store.catalog.models.filter(model => model.integration === group.split(':')[1]) }
function manualLabel (group) {
  const [, provider, tier] = group.split(':')
  return `${modelsFor(group)[0]?.gateway || provider} · ${data.value?.tier_labels?.[tier] || tier}`
}
function resetManualDraft () { manualDraft.value = Object.fromEntries(Object.entries(savedManual.value).map(([id, models]) => [id, [...models]])) }
function addManualGroup (event) {
  const id = event.target.value
  if (id && availableGroups.value.includes(id)) manualDraft.value[id] = ['']
  event.target.value = ''
}
async function saveManualGroups () {
  savingManual.value = true
  manualError.value = ''
  try {
    savedManual.value = await api.saveManualModelGroups(manualDraft.value)
    resetManualDraft()
    await actions.loadCatalog(true)
  } catch (e) { manualError.value = e.message } finally { savingManual.value = false }
}
guardManagementDrafts(computed(() => levelsDirty.value || failoverDirty.value || manualDirty.value), '/settings/model-tiers', computed(() => savingLevels.value || savingFailover.value || savingManual.value))
const failoverSummary = computed(() => {
  if (!savedFailover.value.sticky_enabled) return 'Always start from primary'
  const minutes = savedFailover.value.sticky_minutes
  if (minutes === 60) return 'Resume working fallback for 1 hour'
  if (minutes % 60 === 0) return `Resume working fallback for ${minutes / 60} hours`
  return `Resume working fallback for ${minutes} min`
})
const TIER_META = computed(() => Object.fromEntries(TIER_ORDER.map(key => [key, {
  ...DEFAULT_TIER_META[key], label: data.value?.tier_labels?.[key] || DEFAULT_TIER_META[key].label
}])))

const compact = value => compactTokens(value)
const weights = computed(() => data.value?.usage?.weights || { input: 0.9, output: 0.1, cache_read: 0, cache_write: 0 })
const costBasis = computed(() => data.value?.usage?.cost_basis || '')
const promptPer100 = computed(() => data.value?.usage?.prompt_per_100_requests || { total: 0 })
const providerList = computed(() => Object.values(data.value?.providers || {}))
const inspected = computed(() => hovered.value || pinned.value)

const chainOpen = ref(false)
const chainSelection = ref(null)
const activeChain = computed(() => {
  const selection = chainSelection.value
  if (!selection || !data.value?.ready || destination.value !== 'overview') return null
  const provider = data.value.providers?.[selection.integration]
  const tier = provider?.tiers[selection.tierKey]
  return tier?.available ? { provider, tier, level: TIER_META.value[selection.tierKey] } : null
})
watch(activeChain, chain => { if (!chain) chainOpen.value = false })

function openChain (trigger, integration, tierKey) {
  // Quasar restores the previous focus; some browsers don't focus clicked buttons.
  trigger.focus({ preventScroll: true })
  chainSelection.value = { integration, tierKey }
  chainOpen.value = true
}

function fallbackLabel (tier) {
  const count = tier.models.length - 1
  return count > 0 ? `${count} fallback${count === 1 ? '' : 's'}` : 'No fallbacks'
}

const layout = computed(() => scatterLayout([
  ...(data.value?.models || []),
  ...(data.value?.levels || []).map(level => ({ intelligence_index: level.min_score, usd_per_100_requests: 0, composite_usd_per_million: 0 }))
]))

const activePlotModels = computed(() => {
  if (!data.value?.ready) return []
  if (selectedProvider.value === '__all__') return data.value.models || []
  const prov = data.value.providers?.[selectedProvider.value]
  if (!prov) return []
  const unique = new Map()
  for (const tier of TIER_ORDER) for (const model of prov.tiers[tier]?.models || []) {
    unique.set(model.id, { ...model, tier, tier_disabled: !prov.tiers[tier].available })
  }
  return [...unique.values()]
})

const formatRelative = (epoch) => {
  if (!epoch) return '—'
  return new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(epoch * 1000))
}
const refreshedLabel = computed(() => formatRelative(data.value?.fetched_at))
const nextRefreshLabel = computed(() => formatRelative(data.value?.next_refresh_at))

function cancelReplacement () {
  replacingKey.value = false
  benchmarkKey.value = benchmarkError.value = ''
}
function replaceKey () {
  benchmarkError.value = ''
  replacingKey.value = true
  nextTick(() => document.getElementById('tier-api-key')?.focus())
}
watch(destination, () => { if (!savingBenchmark.value) cancelReplacement() })
async function connectBenchmark () {
  if (!benchmarkKey.value || savingBenchmark.value || refreshing.value) return
  savingBenchmark.value = true
  benchmarkError.value = ''
  const key = benchmarkKey.value
  benchmarkKey.value = ''
  try {
    data.value = await api.connectTierBenchmarks(key)
    cancelReplacement()
    hovered.value = pinned.value = null
    actions.loadCatalog(true).catch(() => {})
  } catch (failure) {
    benchmarkError.value = failure.message || 'Could not connect Artificial Analysis.'
  } finally { savingBenchmark.value = false }
}
async function disconnectBenchmark () {
  if (savingBenchmark.value || refreshing.value) return
  savingBenchmark.value = true
  benchmarkError.value = ''
  try {
    await api.disconnectTierBenchmarks()
    await load()
    actions.loadCatalog(true).catch(() => {})
  } catch (failure) { benchmarkError.value = failure.message || 'Could not disconnect Artificial Analysis.' }
  finally { savingBenchmark.value = false }
}

function resetLevels () { levelDraft.value = (data.value?.levels || []).map(level => ({ ...level })); levelsSaved.value = false; saveError.value = '' }
function resetFailover () { failoverDraft.value = { ...savedFailover.value }; failoverSaved.value = false; saveError.value = '' }
async function saveLevels () {
  if (savingLevels.value || !levelsDirty.value) return
  savingLevels.value = true; saveError.value = ''; levelsSaved.value = false
  try {
    data.value = await api.saveModelLevels(levelDraft.value)
    resetLevels(); levelsSaved.value = true
    hovered.value = pinned.value = null
    await actions.loadCatalog(true)
  } catch (failure) { saveError.value = failure.message || 'Could not save levels.' }
  finally { savingLevels.value = false }
}

async function saveFailover () {
  if (savingFailover.value || !failoverDirty.value) return
  savingFailover.value = true; saveError.value = ''; failoverSaved.value = false
  try {
    data.value = await api.saveModelFailover({
      sticky_enabled: Boolean(failoverDraft.value.sticky_enabled),
      sticky_minutes: Math.trunc(Number(failoverDraft.value.sticky_minutes))
    })
    resetFailover(); failoverSaved.value = true
  } catch (failure) { saveError.value = failure.message || 'Could not save failover settings.' }
  finally { savingFailover.value = false }
}

async function load () {
  loading.value = true
  error.value = ''
  const keepDraft = levelsDirty.value
  const keepFailoverDraft = failoverDirty.value
  try {
    const keepManual = manualDirty.value
    data.value = await api.modelTiers()
    savedManual.value = data.value.manual_groups || {}
    if (!keepManual) resetManualDraft()
    if (!keepDraft) resetLevels()
    if (!keepFailoverDraft) resetFailover()
  } catch (err) {
    error.value = err.message || 'Could not load model tiers.'
  } finally {
    loading.value = false
  }
}

async function disableRanking () {
  refreshing.value = true
  try {
    await api.disconnectModelTierFeed()
    await load()
  } catch (e) { error.value = e.message } finally { refreshing.value = false }
}

async function refreshNow () {
  refreshing.value = true
  error.value = ''
  const keepDraft = levelsDirty.value
  const keepFailoverDraft = failoverDirty.value
  try {
    data.value = await api.refreshModelTiers()
    if (!keepDraft && !levelsDirty.value) resetLevels()
    if (!keepFailoverDraft && !failoverDirty.value) resetFailover()
    await actions.loadCatalog(true)
  } catch (err) {
    error.value = err.message || 'Could not refresh benchmarks.'
  } finally {
    refreshing.value = false
  }
}

onMounted(load)
const unsubscribe = onLiveEvent(event => { if (event.kind === 'model_tiers.changed' && !savingLevels.value && !savingFailover.value && !refreshing.value && !savingBenchmark.value) load() })
onUnmounted(unsubscribe)
</script>

<style scoped>
.tiers { display: flex; flex-direction: column; gap: 24px; }
.tiers__head { display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap; }
.tiers__intro { margin: 6px 0 0; color: var(--text-dim); max-width: 68ch; font-size: 0.875rem; line-height: 1.5; }
.tiers__actions { display: flex; gap: 8px; flex: none; }
.tiers__actions .material-icons { font-size: 1rem; margin-right: 4px; }
.tiers__error { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 14px; border-radius: 8px; border: 1px solid var(--danger, #c43e3e); background: color-mix(in srgb, var(--danger, #c43e3e) 10%, transparent); font-size: 0.875rem; }
.tiers__benchmark { border-bottom: 1px solid var(--border); padding-bottom: 14px; }
.tiers__benchmark h3 { margin: 0 0 4px; font-size: 1rem; }
.tiers__benchmark p { margin: 4px 0 0; }
.tiers__benchmark form { margin-top: 10px; }
.tiers__key-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: stretch; margin-top: 6px; }
.tiers__key-row input { flex: 0 1 270px; min-width: 0; }
.tiers__benchmark a { color: var(--accent); }
@container settings-content (max-width: 420px) { .tiers__key-row input { flex-basis: 100%; } }
.tiers__notice { padding: 10px 14px; border-radius: 8px; border: 1px solid var(--border); background: var(--surface-alt, var(--surface)); font-size: 0.8125rem; color: var(--text-dim); }
.tiers__empty { padding: 28px; border: 1px dashed var(--border); border-radius: 10px; display: flex; flex-direction: column; align-items: flex-start; gap: 12px; }
.tiers__method { margin: 0; }
.tiers__method-body { padding: 0 16px 12px; color: var(--text-dim); font-size: 0.8125rem; line-height: 1.6; max-width: 80ch; }
.tiers__method summary { flex-wrap: wrap; gap: 8px; }
.tiers__level-form { padding: 0 16px 16px; }
.tiers__level-inputs { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 12px; }
.tiers__level-inputs label { min-width: 0; display: grid; gap: 5px; font-size: 0.8125rem; color: var(--text-dim); }
.tiers__failover-fields { display: flex; flex-direction: column; gap: 12px; margin-bottom: 14px; }
.tiers__check { display: flex; align-items: center; gap: 8px; font-size: 0.875rem; color: var(--text); cursor: pointer; }
.tiers__check input { width: 16px; height: 16px; accent-color: var(--accent); flex: none; }
.tiers__minutes { display: grid; gap: 5px; max-width: 280px; font-size: 0.8125rem; color: var(--text-dim); }
.tiers__form-actions { display: flex; align-items: center; gap: 12px; }
.tiers__breakpoint { font-size: 11px; font-weight: 600; }

.tiers__section { display: flex; flex-direction: column; gap: 14px; padding-top: 8px; border-top: 1px solid var(--border); }
.tiers__section-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 14px; flex-wrap: wrap; }
.tiers__section-head h3 { margin: 0; font-size: 1rem; font-weight: 600; }
.tiers__section-head p { margin: 4px 0 0; }
.tiers__scope { display: flex; align-items: center; gap: 8px; font-size: 0.8125rem; color: var(--text-dim); }
.tiers__scope .field { min-width: 0; max-width: 100%; }
.tiers__scope { max-width: 100%; }

.tiers__plot-wrap { border: 1px solid var(--border); border-radius: var(--radius-lg); background: var(--surface-panel); overflow: hidden; }
.tiers__svg { display: block; width: 100%; height: auto; max-height: 440px; }
.tiers__grid line { stroke: var(--border); stroke-width: 1; opacity: 0.6; }
.tiers__divider { stroke: var(--text-dim); opacity: 0.45; }
.tiers__axes text { fill: var(--text-dim); font-size: 11px; font-variant-numeric: tabular-nums; }
.tiers__axis-title { font-weight: 600; font-size: 11px; fill: var(--text); }
.tiers__point { cursor: pointer; outline: none; }
.tiers__point:focus-visible circle { stroke: var(--accent); stroke-width: 2.4; }
.tiers__inspector { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; padding: 10px 14px; border-top: 1px solid var(--border); background: var(--bg); font-size: 0.8125rem; min-height: 42px; }
.tiers__badge { font-size: 0.75rem; font-weight: 600; color: var(--text); }
.tiers__badge::before { content: ''; display: inline-block; width: 7px; height: 7px; border-radius: 50%; margin-right: 6px; background: var(--tier-color); }
.tiers__stat { font-variant-numeric: tabular-nums; }

.tiers__clusters { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; }
.tiers__cluster { padding: 12px 0; display: flex; flex-direction: column; gap: 8px; min-width: 0; }
.tiers__cluster-head strong::before { content: ''; display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: var(--tier-color); margin-right: 7px; }
.tiers__cluster p { margin: 0; }
.tiers__cluster-head { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.tiers__cluster-head strong { color: var(--text); font-size: 0.875rem; }
.tiers__cluster-metrics { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px; font-variant-numeric: tabular-nums; }
.tiers__cluster-metrics div { display: flex; flex-direction: column; gap: 2px; }

.tiers__provider { padding: 16px 0; display: flex; flex-direction: column; gap: 12px; }
.tiers__provider + .tiers__provider { border-top: 1px solid var(--border); }
.tiers__provider-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
.tiers__provider-head h4 { margin: 0 0 2px; font-size: 0.9375rem; font-weight: 600; }
.tiers__provider-grid { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 8px; }
.tiers__level { display: flex; min-width: 0; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-input); }
.tiers__level--disabled { background: transparent; color: var(--text-dim); }
.tiers__level-summary { width: 100%; min-width: 0; padding: var(--space-3); display: flex; flex-direction: column; gap: var(--space-1); font-size: 0.8125rem; }
.tiers__level-trigger { border: 0; border-radius: inherit; background: transparent; color: inherit; font-family: inherit; text-align: left; cursor: pointer; }
.tiers__level-trigger:hover { background: var(--surface-hover); }
.tiers__level-trigger:focus-visible, .tiers__chain-scroll:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.tiers__level-heading { font-weight: 600; display: flex; align-items: center; gap: 6px; overflow-wrap: anywhere; }
.tiers__level-heading i { width: 7px; height: 7px; border-radius: 50%; flex: none; }
.tiers__level-model { max-width: 100%; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.tiers__level-action { display: flex; align-items: center; justify-content: space-between; gap: var(--space-1); width: 100%; margin-top: auto; font-size: 0.75rem; color: var(--accent); }
.tiers__level-action .material-icons { font-size: 1rem; }

.tiers__chain-dialog.q-card { display: flex; flex-direction: column; width: 34rem; max-width: 100%; max-height: min(32rem, 76dvh, calc(var(--app-height) - 48px)); overflow: hidden; }
.tiers__chain-head { flex: none; display: flex; align-items: flex-start; justify-content: space-between; gap: var(--space-2); padding: var(--space-3) var(--space-4); border-bottom: 1px solid var(--border); }
.tiers__chain-head h2 { margin: 0; font-size: 1rem; font-weight: 600; line-height: 1.4; }
.tiers__chain-context { margin: var(--space-1) 0 0; overflow-wrap: anywhere; }
.tiers__chain-close { flex: none; min-height: 44px; min-width: 44px; }
.tiers__chain-scroll { min-height: 0; overflow: auto; overscroll-behavior: contain; }
.tiers__chain { list-style: none; margin: 0; padding: 0; }
.tiers__chain-item { display: grid; grid-template-columns: 4.5rem minmax(0, 1fr) max-content; align-items: start; gap: var(--space-2); padding: var(--space-3) var(--space-4); font-size: 0.8125rem; }
.tiers__chain-item:first-child { background: var(--surface-raised); }
.tiers__chain-item + .tiers__chain-item { border-top: 1px solid var(--border); }
.tiers__rank { color: var(--text-dim); font-size: 0.75rem; font-variant-numeric: tabular-nums; }
.tiers__chain-model { display: flex; flex-direction: column; gap: 2px; overflow-wrap: anywhere; }
.tiers__chain-cost { display: grid; text-align: right; font-variant-numeric: tabular-nums; }

@media (max-width: 900px) {
  .tiers__provider-grid, .tiers__clusters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 560px) {
  .tiers__scope { width: 100%; }
  .tiers__scope .field { width: 100%; }
  .tiers__chain-item { grid-template-columns: minmax(0, 1fr) max-content; }
  .tiers__rank { grid-column: 1 / -1; }
  .tiers__method summary .caption { width: 100%; }
  .tiers__plot-wrap { overflow-x: auto; }
  .tiers__svg { min-width: 560px; }
  .tiers__inspector { position: sticky; left: 0; }
}
</style>
