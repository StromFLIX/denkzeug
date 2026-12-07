<template>
  <button class="pick" type="button" :aria-label="ariaLabel" :disabled="busy || isTier || (!efforts.length && !modelValue)">
    <span aria-hidden="true" class="material-icons pick__icon">psychology</span>
    <span class="truncate">{{ shownEffort ? effortLabel(shownEffort) : defaultLabel }}</span>
    <span v-if="!isTier" aria-hidden="true" class="material-icons pick__caret">expand_more</span>
    <q-menu v-if="!isTier" anchor="top left" self="bottom left" class="pick-menu">
      <div class="pick-menu__label section-label">Reasoning effort</div>
      <div role="menu" aria-label="Reasoning effort levels">
        <button v-for="effort in [null, ...efforts]" :key="effort || 'default'" v-close-popup
          class="pick-menu__item" type="button" role="menuitemradio"
          :aria-checked="modelValue === effort" @click="$emit('update:modelValue', effort)">
          <span class="grow">{{ effort ? effortLabel(effort) : defaultLabel }}</span>
          <span v-if="modelValue === effort" aria-hidden="true" class="material-icons pick-menu__check">check</span>
        </button>
      </div>
    </q-menu>
    <q-tooltip>{{ hint }}</q-tooltip>
  </button>
</template>

<script setup>
import { computed } from 'vue'
import { defaultReasoningLabel, effortLabel } from '../reasoning'

const props = defineProps({
  modelValue: { type: String, default: null },
  capabilities: { type: Object, default: null },
  busy: { type: Boolean, default: false },
  ariaLabel: { type: String, default: 'Reasoning effort' }
})
defineEmits(['update:modelValue'])
const efforts = computed(() => props.capabilities?.reasoning_efforts || [])
const isTier = computed(() => Boolean(props.capabilities?.id?.startsWith('tier:')))
const shownEffort = computed(() => props.capabilities?.usd_per_100_tasks != null ? null : props.modelValue)
const defaultLabel = computed(() => defaultReasoningLabel(props.capabilities))
const hint = computed(() => {
  if (isTier.value) return 'The tier chooses reasoning effort. Pick a specific model to set it yourself.'
  if (!efforts.value.length) return 'No selectable effort levels advertised for this model/API route.'
  return 'Reasoning effort for the next message. Higher levels may take longer and cost more. Provider default leaves the choice to the provider.'
})
</script>

<style scoped>
.pick__icon, .pick__caret { font-size: 0.9375rem; }
.pick__caret { opacity: 0.6; }
@media (max-width: 380px) { .pick__caret { display: none; } }
</style>
