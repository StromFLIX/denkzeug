<template>
  <q-menu ref="menu" anchor="top left" self="bottom left" class="picker"
    @before-show="reset" @show="onShow" @keydown.esc.stop.prevent="menu?.hide($event)">
    <div class="picker__search">
      <span class="material-icons">search</span>
      <input
        ref="search" v-model="query" class="picker__search-input"
        placeholder="Search models" @keydown.enter.stop.prevent="chooseFirst"
      />
      <button v-if="query" class="btn btn--icon btn--sm" @click="query = ''">
        <span class="material-icons" style="font-size: 0.9375rem">close</span>
      </button>
    </div>

    <div class="picker__scroll scroll-y">
      <section v-for="provider in tierGroups" :key="provider.integration" class="picker__tiers" :aria-label="`${provider.label} smartness levels`">
        <div class="picker__label section-label">{{ provider.label }}</div>
        <div class="picker__tier-choices">
          <button v-for="tier in provider.options" :key="tier.id" type="button"
            class="picker__tier" :class="{ 'picker__tier--on': tier.id === modelValue }"
            :aria-current="tier.id === modelValue ? 'true' : undefined" :title="tierTooltip(tier)"
            @click="chooseTier(tier, $event)">
            <span>{{ tier.tier_label }}</span>
            <span class="picker__tier-effort">{{ tierEffort(tier) }}</span>
          </button>
        </div>
      </section>

      <template v-if="!query && quick.length">
        <div class="picker__label section-label">Quick select</div>
        <button
          v-for="option in quick" :key="`quick-${option.id}`" class="picker__row"
          :class="{ 'picker__row--on': option.id === modelValue }" @click="choose(option.id)"
        >
          <span class="material-icons picker__tick">
            {{ option.id === modelValue ? 'radio_button_checked' : 'radio_button_unchecked' }}
          </span>
          <span class="grow truncate">{{ option.name }}</span>
          <span class="picker__meta" :title="capabilityTitle(option)">{{ imageLabel(option) }}</span>
          <span v-if="option.alias" class="picker__meta">latest</span>
        </button>
      </template>

      <template v-for="gateway in groups" :key="gateway.name">
        <div class="picker__label section-label">
          <span class="material-icons" style="font-size: 0.8125rem">cloud</span>
          via {{ gateway.name }}
        </div>

        <template v-for="provider in gateway.providers" :key="`${gateway.name}/${provider.name}`">
          <button class="picker__group" @click="toggle(gateway.name, provider.name)">
            <span class="material-icons picker__chevron">
              {{ isOpen(gateway.name, provider.name) ? 'expand_more' : 'chevron_right' }}
            </span>
            <span class="grow truncate">{{ provider.label }}</span>
            <span v-if="provider.holdsCurrent" class="dot dot--ok" />
            <span class="picker__meta">{{ provider.models.length }}</span>
          </button>
          <button
            v-for="option in isOpen(gateway.name, provider.name) ? provider.models : []"
            :key="option.id" class="picker__row picker__row--nested"
            :class="{ 'picker__row--on': option.id === modelValue }" @click="choose(option.id)"
          >
            <span class="material-icons picker__tick">
              {{ option.id === modelValue ? 'radio_button_checked' : 'radio_button_unchecked' }}
            </span>
            <span class="grow truncate">{{ option.short }}</span>
            <span class="picker__meta" :title="capabilityTitle(option)">{{ imageLabel(option) }}</span>
            <span v-if="option.alias" class="picker__meta">latest</span>
            <span v-else-if="option.context_length" class="picker__meta">{{ contextLabel(option) }}</span>
          </button>
        </template>
      </template>

      <p v-if="!groups.length && !tierGroups.length" class="picker__note caption">
        {{ query ? 'No model matches that.' : props.models ? 'The CLI offered no models.' : 'The gateway offered no models.' }}
      </p>
    </div>
  </q-menu>
</template>

<script setup>
import { computed, ref } from 'vue'
import { store } from '../store'
import { formatUsd, groupTierOptions, modelCostPer100 } from '../model-tiers'
import { effortLabel } from '../reasoning'

const RECENT_KEY = 'nautionette.recentModels'
const QUICK_COUNT = 5

const props = defineProps({
  modelValue: { type: String, default: '' },
  models: { type: Array, default: null }
})
const emit = defineEmits(['select'])

const query = ref('')
const menu = ref(null)
const search = ref(null)
const opened = ref(new Set())
const recent = ref(JSON.parse(localStorage.getItem(RECENT_KEY) || '[]'))

const models = computed(() => props.models ?? store.catalog.models ?? [])
const modelTiers = computed(() => props.models ? [] : store.catalog.model_tiers || [])

const tierGroups = computed(() => groupTierOptions(modelTiers.value, query.value))

const filtered = computed(() => {
  const needle = query.value.trim().toLowerCase()
  if (!needle) return models.value
  return models.value.filter((model) =>
    `${model.id} ${model.name}`.toLowerCase().includes(needle))
})

/** Two levels: the gateway that fronts the model, then whoever built it. */
const groups = computed(() => {
  const byGateway = new Map()
  for (const model of filtered.value) {
    const gateway = model.gateway || 'gateway'
    if (!byGateway.has(gateway)) byGateway.set(gateway, new Map())
    const byProvider = byGateway.get(gateway)
    const provider = model.provider || 'other'
    if (!byProvider.has(provider)) byProvider.set(provider, [])
    byProvider.get(provider).push({ ...model, short: shortName(model) })
  }
  return [...byGateway].map(([name, byProvider]) => ({
    name,
    providers: [...byProvider]
      .map(([provider, list]) => ({
        name: provider,
        label: label(provider, list),
        models: list.slice().sort((a, b) => Number(b.alias) - Number(a.alias) || a.short.localeCompare(b.short)),
        holdsCurrent: list.some((model) => model.id === props.modelValue)
      }))
      .sort((a, b) => b.models.length - a.models.length || a.label.localeCompare(b.label))
  }))
})

const quick = computed(() => {
  const preferred = props.models ? [props.modelValue] : [...recent.value, store.catalog.default_model, props.modelValue]
  // Top up with the always-latest aliases, which is what most people want anyway.
  const fallback = models.value
    .filter((model) => model.alias)
    .map((model) => model.id)
  return [...new Set([...preferred, ...fallback])]
    .map((id) => models.value.find((model) => model.id === id))
    .filter(Boolean)
    .slice(0, QUICK_COUNT)
})

function tierTooltip (tier) {
  const taskCost = tier.usd_per_100_tasks
  const cost = taskCost ?? modelCostPer100(tier)
  const pricePart = Number.isFinite(cost) ? ` (${formatUsd(cost)} / 100 ${taskCost != null ? 'benchmark tasks' : 'req'})` : ''
  const benchmark = tier.benchmark_reasoning_effort
  const reasoning = tier.automatic_reasoning_effort
    ? `Automatic uses ${effortLabel(benchmark)} reasoning, as benchmarked.`
    : benchmark
      ? `Benchmarked at ${effortLabel(benchmark)}, which this route doesn’t advertise. Uses the provider default.`
      : 'Benchmark effort not reported.'
  return `Primary: ${tier.primary_name}${pricePart}. ${reasoning} Same-provider fallback.`
}

function tierEffort (tier) {
  const effort = tier.automatic_reasoning_effort
  return effort === 'none' ? 'No reasoning' : effort ? `${effortLabel(effort)} reasoning` : 'Provider default'
}

function chooseTier (tier, event) {
  menu.value?.hide(event)
  emit('select', { model: tier.id, reasoning_effort: null })
}

function shortName (model) {
  // "Anthropic: Claude Sonnet 4" reads as "Claude Sonnet 4" under its own heading.
  const name = model.name || model.id
  if (name.includes(': ')) return name.split(': ').slice(1).join(': ')
  const prefix = `${model.provider}/`
  return name.startsWith(prefix) ? name.slice(prefix.length) : name
}

/** Vendors spell themselves properly in the model name; the slug is a fallback. */
function label (provider, list) {
  const branded = list.find((model) => (model.name || '').includes(': '))
  if (branded) return branded.name.split(': ')[0]
  return provider.replace(/[-_]/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase())
}

function imageLabel (model) {
  return model.supports_images === true ? 'Images' : model.supports_images === false ? 'No images' : 'Images unverified'
}

function capabilityTitle (model) {
  return [model.api, model.image_support_reason || imageLabel(model)].filter(Boolean).join(' · ')
}

function contextLabel (model) {
  const thousands = model.context_length / 1000
  return thousands >= 1000 ? `${Math.round(thousands / 1000)}M` : `${Math.round(thousands)}k`
}

const key = (gateway, provider) => `${gateway}/${provider}`
const isOpen = (gateway, provider) =>
  Boolean(query.value) || opened.value.has(key(gateway, provider))

function toggle (gateway, provider) {
  const set = new Set(opened.value)
  const id = key(gateway, provider)
  if (set.has(id)) set.delete(id)
  else set.add(id)
  opened.value = set
}

function choose (id) {
  if (props.models) menu.value?.hide()
  else {
    recent.value = [id, ...recent.value.filter((item) => item !== id)].slice(0, QUICK_COUNT)
    localStorage.setItem(RECENT_KEY, JSON.stringify(recent.value))
  }
  emit('select', { model: id })
}

function chooseFirst (event) {
  if (tierGroups.value.length) { chooseTier(tierGroups.value[0].options[0], event); return }
  const first = groups.value[0]?.providers[0]?.models[0]
  if (first) choose(first.id)
}

function reset () {
  query.value = ''
  const current = models.value.find((model) => model.id === props.modelValue)
  opened.value = new Set(current ? [key(current.gateway, current.provider)] : [])
}

function onShow () {
  search.value?.focus()
}
</script>

<style scoped>
.picker__tiers { padding-bottom: 10px; border-bottom: 1px solid var(--border); }
.picker__tier-choices { display: flex; gap: 6px; padding: 0 12px; flex-wrap: wrap; }
.picker__tier { flex: 1; display: grid; gap: 2px; align-content: center; min-height: 44px; padding: 6px 8px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface-input); color: var(--text); font: inherit; font-size: 0.8125rem; cursor: pointer; }
.picker__tier-effort { color: var(--text-muted); font-size: 0.6875rem; font-weight: 400; }
.picker__tier:hover, .picker__tier:focus-visible { border-color: var(--accent); background: var(--accent-soft); }
.picker__tier--on { color: var(--accent); border-color: var(--accent); background: var(--accent-soft); font-weight: 600; }
.picker__search {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 6px 4px 10px;
  margin-bottom: 4px;
  border-bottom: 1px solid var(--border);
}

.picker__search .material-icons {
  font-size: 1rem;
  color: var(--text-dim);
}

.picker__search-input {
  flex: 1;
  min-width: 0;
  height: 30px;
  border: none;
  background: none;
  outline: none;
  color: var(--text);
  font: inherit;
  font-size: 0.8125rem;
}

.picker__search-input::placeholder {
  color: var(--text-dim);
}
</style>
