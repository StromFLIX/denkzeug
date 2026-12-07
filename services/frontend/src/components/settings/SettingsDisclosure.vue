<template>
  <details class="settings-disclosure" :open="open" @toggle="$emit('toggle', $event)">
    <summary>
      <span class="settings-disclosure__label"><slot name="label">{{ title }}</slot></span>
      <span v-if="meta" class="settings-disclosure__meta">{{ meta }}</span>
      <span class="settings-disclosure__arrow material-icons" aria-hidden="true">expand_more</span>
    </summary>
    <div class="settings-disclosure__body"><slot /></div>
  </details>
</template>

<script setup>
defineProps({ title: String, meta: [String, Number], open: { type: Boolean, default: undefined } })
defineEmits(['toggle'])
</script>
