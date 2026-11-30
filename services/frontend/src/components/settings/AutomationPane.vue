<template>
  <h2 class="settings__title">Automation</h2>
  <p class="settings__intro">Workflows are repeatable processes. Set schedules, inputs and delivery on each workflow; inspect past executions within the same workflow.</p>
  <section id="workflow-settings" class="setting">
    <div class="row">
      <h3 class="setting__group-title grow">Workflows</h3>
      <RouterLink class="btn btn--sm btn--outline" to="/workflows">Open workflows<span class="material-icons" aria-hidden="true">arrow_outward</span></RouterLink>
    </div>
    <p v-if="store.workflowsLoading" class="caption muted" role="status">{{ store.workflowsLoaded ? 'Refreshing workflows…' : 'Loading workflows…' }}</p>
    <p v-if="store.workflowsError" class="settings-state settings-state--error" role="alert">{{ store.workflowsError }} <span v-if="store.workflowsLoaded">Previously loaded workflows are still shown.</span> <button class="btn btn--sm" :disabled="store.workflowsLoading" @click="actions.loadWorkflows()">Retry workflows</button></p>
    <p v-if="!store.workflows.length && store.workflowsLoaded && !store.workflowsError && !store.workflowsLoading" class="automation-empty caption muted">No workflows yet. Start a chat to create one.</p>
    <RouterLink v-for="workflow in store.workflows" :key="workflow.name" class="automation-row"
      :to="{ path: `/workflows/${workflow.name}`, query: { tab: 'Settings' } }">
      <div class="avatar avatar--square" :style="avatarStyle(workflow.name)"><span class="material-icons" aria-hidden="true">account_tree</span></div>
      <div class="grow"><strong>{{ workflow.title || workflow.name }}</strong><p class="caption muted">{{ scheduleSummary(workflow) }}</p></div>
      <span v-if="workflow.settings?.disabled" class="chip chip--warning">Paused</span>
      <span v-else class="chip chip--success">Enabled</span>
      <span class="material-icons dim" aria-hidden="true">chevron_right</span>
    </RouterLink>
  </section>
</template>

<script setup>
import { actions, store } from '../../store'
import { avatarStyle } from '../../format'
import { workflowSchedules } from '../../workflow-schedules'

function scheduleSummary (workflow) {
  const schedules = workflowSchedules(workflow)
  if (!schedules.length) return 'On demand'
  if (schedules.length === 1) return `${schedules[0].description} (${schedules[0].timezone})`
  return `${schedules.length} schedules`
}
</script>

<style scoped>
.automation-row { display: flex; align-items: center; gap: 14px; padding: 16px 0; border-bottom: 1px solid var(--border); text-decoration: none; color: var(--text); }
@media (hover: hover) and (pointer: fine) {
  .automation-row:hover { background: var(--surface-hover); }
}
.automation-row strong { font-size: 0.8125rem; overflow-wrap: anywhere; }
.automation-row p { margin: 4px 0 0; }
.automation-row > .grow { min-width: 0; overflow-wrap: anywhere; }
@media (max-width: 600px) { .automation-row { flex-wrap: wrap; gap: 10px; } .automation-row > .grow { flex-basis: calc(100% - 80px); } }
.automation-empty { padding: 24px 0; }
.btn .material-icons { font-size: 1rem; }
</style>
