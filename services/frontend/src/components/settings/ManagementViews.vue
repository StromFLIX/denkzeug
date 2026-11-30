<template>
  <nav class="management-views" :aria-label="label">
    <button v-for="view in views" :key="view.id" type="button" class="btn btn--sm" :class="{ 'management-views__current': modelValue === view.id }" :aria-current="modelValue === view.id ? 'page' : undefined" @click="$emit('update:modelValue', view.id)">{{ view.label }}</button>
  </nav>
</template>

<script setup>
defineProps({ modelValue: String, label: String, views: Array })
defineEmits(['update:modelValue'])
</script>

<style scoped>
.management-views { display: flex; flex-wrap: wrap; gap: 6px; padding-bottom: 12px; margin-bottom: 20px; border-bottom: 1px solid var(--border); }
.management-views .btn { white-space: normal; min-height: 36px; }
.management-views__current { background: var(--accent-soft); color: var(--accent); }
.management-views .btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
@media (pointer: coarse) { .management-views .btn { min-height: 44px; } }
</style>
