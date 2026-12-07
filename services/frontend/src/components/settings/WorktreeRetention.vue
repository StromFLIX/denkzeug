<template>
  <section id="worktree-retention" class="setting">
    <p v-if="!loaded && error" role="alert" class="retention-error">{{ error }} <button class="btn btn--sm" :disabled="loading" @click="load">Retry retention</button></p>
    <p v-else-if="loading" class="caption dim" role="status">Loading worktree retention…</p>
    <template v-if="loaded">
      <form class="retention-form" @submit.prevent="save">
        <div class="retention-heading">
          <h2 class="retention-title">Cleanup policy</h2>
          <label class="retention-check"><input v-model="form.worktree_cleanup_enabled" type="checkbox" :disabled="busy" /> Enable automatic cleanup</label>
        </div>
        <p class="caption dim">Days count from last use. Shared repository clones are kept so worktrees can be recreated.</p>
        <div class="retention-rules">
          <fieldset class="retention-rule" :disabled="busy">
            <legend>Clean and pushed</legend>
            <label class="settings-field-row">Delete after (days)
              <input v-model.number="form.worktree_cleanup_clean_days" class="field" type="number" min="1" max="36500" step="1" required />
            </label>
            <label class="retention-check"><input v-model="form.worktree_cleanup_clean_enabled" type="checkbox" aria-describedby="retention-clean-warning" /> Delete clean, pushed worktrees</label>
            <p id="retention-clean-warning" class="caption rule-note">Ignored files are deleted too.</p>
          </fieldset>
          <fieldset class="retention-rule retention-unpublished" :disabled="busy">
            <legend>Unpublished changes</legend>
            <label class="settings-field-row">Delete after (days)
              <input v-model.number="form.worktree_cleanup_changed_days" class="field" type="number" min="1" max="36500" step="1" required />
            </label>
            <label class="retention-check"><input v-model="form.worktree_cleanup_changed_enabled" type="checkbox" aria-describedby="retention-changed-warning" /> Delete worktrees with uncommitted or unpushed changes</label>
            <p id="retention-changed-warning" class="caption rule-note"><strong>Permanently discards local edits and unpushed commits.</strong></p>
          </fieldset>
        </div>
        <SettingsDisclosure title="Schedule and safeguards" :meta="scheduleSummary" class="retention-schedule">
          <div class="retention-schedule__fields">
            <label class="settings-field-row">Check interval (hours)
              <input v-model.number="form.worktree_cleanup_interval_hours" :disabled="busy" class="field" type="number" min="1" max="168" step="1" required @invalid="revealSchedule" />
            </label>
            <label class="settings-field-row">Maximum worktrees checked per pass
              <input v-model.number="form.worktree_cleanup_batch_size" :disabled="busy" class="field" type="number" min="1" max="1000" step="1" required @invalid="revealSchedule" />
            </label>
          </div>
          <p class="caption dim">Checks rotate through worktrees and skip active agents, queued turns and branch snapshots. Publication is checked against local origin tracking refs.</p>
        </SettingsDisclosure>
        <SettingsSaveBar :dirty="dirty" :saving="saving" :status="saved ? 'Worktree retention saved.' : ''" :error="error">
          <template #actions>
            <button type="button" class="btn btn--outline" :disabled="busy" @click="discard">Discard</button>
            <button type="submit" class="btn btn--primary" :disabled="busy || !dirty">Save worktree retention</button>
          </template>
        </SettingsSaveBar>
      </form>
      <section class="retention-review" aria-labelledby="retention-review-title">
        <div class="settings-section-heading">
          <h2 id="retention-review-title" class="retention-title">Preview cleanup</h2>
          <button type="button" class="btn btn--outline" :disabled="busy" @click="preview">{{ previewing ? 'Checking…' : 'Preview saved policy' }}</button>
        </div>
        <p class="caption dim">Scans one batch using the saved policy. No files are deleted.{{ dirty ? ' Unsaved edits are not included.' : '' }}</p>
        <p v-if="previewError" class="retention-error" role="alert">{{ previewError }}</p>
        <p v-if="report" class="caption retention-report" role="status">{{ report.disabled ? 'Automatic cleanup is disabled in the saved policy.' : `Preview: ${report.checked} checked, ${report.eligible} eligible, ${report.active} active, ${report.errors} errors.` }}</p>
        <p v-if="lastRun" class="caption" :class="{ 'retention-error': lastRun.error, dim: !lastRun.error }" :role="lastRun.error ? 'alert' : 'status'">Last check: {{ new Date(lastRun.at * 1000).toLocaleString() }}. {{ lastRun.error || `${lastRun.checked || 0} checked, ${lastRun.deleted || 0} deleted, ${lastRun.active || 0} active, ${lastRun.errors || 0} errors.` }}</p>
        <p v-else class="caption dim">No automatic checks recorded yet.</p>
      </section>
    </template>
  </section>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { api } from '../../api'
import SettingsSaveBar from './SettingsSaveBar.vue'
import SettingsDisclosure from './SettingsDisclosure.vue'

const form = reactive({})
const loaded = ref(false)
const busy = ref(false), saving = ref(false)
const error = ref('')
const previewError = ref(''), previewing = ref(false)
const saved = ref(false)
const lastRun = ref(null)
const report = ref(null)
const loading = ref(true), baseline = ref('')
const dirty = computed(() => loaded.value && JSON.stringify(form) !== baseline.value)
const scheduleSummary = computed(() => {
  if (!form.worktree_cleanup_enabled) return 'Paused'
  const hours = form.worktree_cleanup_interval_hours
  return hours >= 1 && hours <= 168 ? `Every ${hours} h` : undefined
})
defineExpose({ dirty, saving })
let disposed = false

async function load () {
  loading.value = true
  error.value = ''
  try {
    const data = await api.worktreeRetention()
    if (disposed) return
    Object.assign(form, data.policy)
    baseline.value = JSON.stringify(form)
    lastRun.value = data.last_run
    loaded.value = true
  } catch (failure) { if (!disposed) error.value = failure.message }
  finally { loading.value = false }
}
onMounted(load)
onUnmounted(() => { disposed = true })

function discard () {
  Object.assign(form, JSON.parse(baseline.value)); error.value = ''; saved.value = false
}
async function save () {
  if (busy.value || !dirty.value) return
  busy.value = saving.value = true
  error.value = ''
  saved.value = false
  try {
    const data = await api.saveSettings({ ...form })
    for (const key of Object.keys(form)) form[key] = data.settings[key]
    baseline.value = JSON.stringify(form)
    saved.value = true
    report.value = null
    previewError.value = ''
  } catch (failure) { error.value = failure.message }
  finally { busy.value = saving.value = false }
}

function revealSchedule (event) {
  const disclosure = event.target.closest('details')
  if (disclosure) disclosure.open = true
}

async function preview () {
  if (busy.value) return
  busy.value = previewing.value = true
  previewError.value = ''
  report.value = null
  try { report.value = await api.previewWorktreeCleanup() }
  catch (failure) { previewError.value = failure.message }
  finally { busy.value = previewing.value = false }
}
</script>

<style scoped>
.retention-form, .retention-review { display: grid; gap: 12px; }
.retention-heading { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 4px 12px; }
.retention-title, .retention-rule legend { margin: 0; font-size: .9375rem; font-weight: 650; line-height: 1.4; }
.retention-check { display: flex; align-items: center; gap: 8px; min-height: 44px; font-size: .8125rem; }
.retention-check input { flex: none; margin: 0; }
.retention-rules { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
.retention-rule { display: grid; align-content: start; gap: 4px; margin: 0; padding: 10px 16px 14px; min-width: 0; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-panel); }
@container settings-content (width >= 38rem) {
  .retention-rule .retention-check { min-height: 3em; }
}
.retention-rule legend { padding: 0 6px; }
.rule-note { color: var(--text-muted); }
.retention-unpublished .rule-note { color: var(--text); border-inline-start: 2px solid var(--warning); padding-inline-start: 8px; }
.retention-schedule__fields { display: grid; margin-bottom: 8px; max-width: 30rem; }
.retention-schedule p { max-width: 64ch; }
.retention-review { margin-top: 20px; padding-top: 12px; border-top: 1px solid var(--border); }
.retention-review .btn { min-height: 44px; white-space: normal; }
.retention-report { padding: 10px 12px; background: var(--surface-panel); border: 1px solid var(--border); border-radius: var(--radius-sm); }
.retention-error { color: var(--danger); overflow-wrap: anywhere; }
@container settings-content (width < 38rem) {
  .retention-rules { grid-template-columns: minmax(0, 1fr); }
}
</style>
