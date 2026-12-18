<template>
  <div class="output-revisions">
    <label>
      <span class="sr-only">Revision</span>
      <select :value="modelValue ?? ''" @change="$emit('update:modelValue', Number($event.target.value) || null)">
        <option value="">Revision {{ latest }} · Latest</option>
        <option v-if="modelValue !== null && !prior.includes(modelValue)" :value="modelValue">Revision {{ modelValue }}</option>
        <option v-for="revision in prior" :key="revision" :value="revision">Revision {{ revision }}</option>
      </select>
    </label>
    <button v-if="(latest > 1 || modelValue !== null) && (!prior.length || error)" type="button" class="btn btn--sm btn--outline" :disabled="loading" @click="$emit('load')">
      {{ loading ? 'Loading…' : 'Load revision history' }}
    </button>
    <p v-if="error" class="caption" role="alert">{{ error }}</p>
  </div>
</template>

<script setup>
defineProps({
  modelValue: { type: Number, default: null },
  latest: { type: Number, required: true },
  prior: { type: Array, required: true },
  loading: Boolean,
  error: String
})
defineEmits(['update:modelValue', 'load'])
</script>

<style scoped>
.output-revisions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; min-width: 0; }
.output-revisions label { max-width: 100%; }
.output-revisions select { max-width: 100%; min-height: 44px; padding: 6px 10px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface-input); color: var(--text); font: inherit; font-size: max(.7rem, 14px); }
.output-revisions button { min-height: 44px; }
.output-revisions p { flex-basis: 100%; max-width: 48ch; margin: 0; color: var(--text-muted); overflow-wrap: anywhere; }
@media (pointer: coarse) { .output-revisions select { font-size: max(.7rem, 16px); } }
</style>
