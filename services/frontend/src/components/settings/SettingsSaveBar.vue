<template>
  <div v-if="dirty || saving || status || error || always" class="settings-savebar" :class="{ 'settings-savebar--active': dirty || saving || error }">
    <p v-if="error" class="caption field-hint--bad" role="alert">{{ error }}</p>
    <div class="settings-savebar__line">
      <span class="settings-savebar__status caption" :class="{ 'settings-savebar__status--dirty': dirty && !saving }" role="status">{{ saving ? 'Saving…' : dirty ? dirtyLabel : status }}</span>
      <div v-if="(dirty || saving || always) && $slots.actions" class="settings-savebar__actions"><slot name="actions" /></div>
    </div>
  </div>
</template>

<script setup>
defineProps({ dirty: Boolean, saving: Boolean, status: String, error: String, always: Boolean, dirtyLabel: { type: String, default: 'Unsaved changes' } })
</script>
