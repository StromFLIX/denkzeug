<template>
  <SettingsPageHeader title="Automation" description="Open a workflow to manage its schedules, inputs and delivery or inspect past runs." :scope="false" />
  <section v-if="account.user?.role === 'admin'" id="system-workflow-settings" class="setting">
    <h2 class="setting__group-title">System workflows</h2>
    <p class="caption muted">Shared workspace</p>
    <label class="automation-toggle">
      <input v-model="showSystem" type="checkbox" :disabled="settingsLoading || settingsSaving" aria-describedby="system-workflows-help" @change="toggleSystemWorkflows" />
      <span>Show system workflows</span>
    </label>
    <p id="system-workflows-help" class="caption muted">Show Denkzeug’s built-in Temporal workflows (such as agent dreaming) in Workflows and All runs to inspect failures and rerun them. Hidden by default.</p>
    <p v-if="settingsError" class="settings-state settings-state--error" role="alert">{{ settingsError }}</p>
  </section>
  <section id="workflow-settings" class="setting">
    <div class="row">
      <h2 class="setting__group-title grow">Workflows</h2>
      <RouterLink class="btn btn--sm btn--outline" to="/workflows">Open workflows<span class="material-icons" aria-hidden="true">arrow_outward</span></RouterLink>
    </div>
    <p v-if="store.workflowsLoading" class="caption muted" role="status">{{ store.workflowsLoaded ? 'Refreshing workflows…' : 'Loading workflows…' }}</p>
    <p v-if="store.workflowsError" class="settings-state settings-state--error" role="alert">{{ store.workflowsError }} <span v-if="store.workflowsLoaded">Previously loaded workflows are still shown.</span> <button class="btn btn--sm" :disabled="store.workflowsLoading" @click="actions.loadWorkflows()">Retry workflows</button></p>
    <p v-if="!store.workflows.length && store.workflowsLoaded && !store.workflowsError && !store.workflowsLoading" class="automation-empty caption muted">No workflows yet. Start a chat to create one.</p>
    <RouterLink v-for="workflow in store.workflows" :key="workflow.name" class="automation-row"
      :to="{ path: `/workflows/${workflow.name}`, query: { tab: 'Settings' } }">
      <div class="avatar avatar--square" :style="avatarStyle(workflow.name)"><span class="material-icons" aria-hidden="true">{{ workflow.system ? 'settings_suggest' : 'account_tree' }}</span></div>
      <div class="grow">
        <div class="automation-row__title"><strong>{{ workflow.title || workflow.name }}</strong><span v-if="workflow.system" class="chip">System</span></div>
        <p class="caption muted">{{ scheduleSummary(workflow) }}</p>
      </div>
      <span v-if="workflow.settings?.disabled" class="chip chip--warning">Paused</span>
      <span v-else class="chip chip--success">Enabled</span>
      <span class="material-icons dim" aria-hidden="true">chevron_right</span>
    </RouterLink>
  </section>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import SettingsPageHeader from './SettingsPageHeader.vue'
import { account } from '../../auth-session.js'
import { api } from '../../api'
import { actions, store } from '../../store'
import { avatarStyle } from '../../format'
import { workflowSchedules } from '../../workflow-schedules'

const showSystem = ref(false)
const settingsLoading = ref(false)
const settingsSaving = ref(false)
const settingsError = ref('')

async function loadSystemSetting () {
  if (account.user?.role !== 'admin') return
  settingsLoading.value = true
  settingsError.value = ''
  try {
    const data = await api.settings()
    showSystem.value = Boolean(data?.settings?.show_system_workflows)
  } catch (failure) {
    settingsError.value = failure.message
  } finally {
    settingsLoading.value = false
  }
}

async function toggleSystemWorkflows () {
  if (settingsSaving.value) return
  const next = showSystem.value
  settingsSaving.value = true
  settingsError.value = ''
  try {
    const saved = await api.saveSettings({ show_system_workflows: next })
    showSystem.value = Boolean(saved?.settings?.show_system_workflows)
    await Promise.allSettled([actions.loadWorkflows(), actions.loadRuns()])
  } catch (failure) {
    showSystem.value = !next
    settingsError.value = failure.message
  } finally {
    settingsSaving.value = false
  }
}

onMounted(loadSystemSetting)

function scheduleSummary (workflow) {
  const schedules = workflowSchedules(workflow)
  if (!schedules.length) return 'On demand'
  if (schedules.length === 1) return `${schedules[0].description} (${schedules[0].timezone})`
  return `${schedules.length} schedules`
}
</script>

<style scoped>
.automation-toggle { display: inline-flex; align-items: center; gap: 8px; min-height: 36px; font-size: 0.875rem; font-weight: 500; cursor: pointer; }
.automation-toggle input { margin: 0; }
.automation-row { display: flex; align-items: center; gap: 14px; padding: 16px 0; border-bottom: 1px solid var(--border); text-decoration: none; color: var(--text); }
.automation-row__title { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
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
