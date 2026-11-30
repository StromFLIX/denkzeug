<template>
  <section class="settings-pane-fallback" :role="error ? 'alert' : 'status'">
    <h2 class="settings__title">{{ error ? 'Settings page unavailable' : 'Opening settings…' }}</h2>
    <p class="caption muted">{{ error ? 'This page could not be opened. Check your connection and reload to try again.' : 'Loading the settings controls.' }}</p>
    <button v-if="error" class="btn btn--outline" type="button" @click="reload">Reload settings</button>
  </section>
</template>
<script setup>
defineProps({ error: Object })
function reload () { window.location.reload() }
</script>
<style scoped>
.settings-pane-fallback { padding: 24px 0; }
.settings-pane-fallback p { margin: 12px 0 18px; }
</style>
