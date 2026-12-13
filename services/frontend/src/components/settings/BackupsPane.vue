<template>
  <SettingsPageHeader title="Backups" description="Create, verify and restore backups of this instance.">
    <template v-if="status?.available" #actions>
      <button type="button" class="btn btn--primary" :disabled="!canChange" @click="openCreate">
        {{ pending === 'create' ? 'Starting backup…' : 'Create backup' }}
      </button>
    </template>
  </SettingsPageHeader>

  <p v-if="!status && loading" class="caption muted" role="status">Loading backups…</p>
  <div v-if="loadError" class="settings-state settings-state--error" role="alert">
    {{ loadError }}
    <button class="btn btn--sm btn--outline" type="button" :disabled="loading" @click="load">Retry loading backups</button>
  </div>
  <p v-if="jobError" class="settings-state settings-state--error" role="alert">{{ jobError }}</p>

  <template v-if="status">
    <div v-if="!status.available" class="settings-state settings-state--warning">
      <strong>Backups are unavailable.</strong> A host operator must configure backup support and a private backup destination on the server.
      <a href="https://github.com/StromFLIX/denkzeug/blob/main/docs/backups.md" target="_blank" rel="noopener noreferrer">Setup instructions</a>
    </div>
    <div v-else class="backup-destination caption muted">
      <p>Backups are stored privately on the server’s filesystem. Keep a separate copy to recover if this server is lost.</p>
      <p v-if="status.destination">Destination: <code>{{ status.destination }}</code></p>
    </div>

    <div v-if="status.job" class="settings-state" :class="{
      'settings-state--warning': status.job.status === 'awaiting_resume',
      'settings-state--error': status.job.status === 'failed'
    }" role="status">
      <strong>{{ jobActions[status.job.action] }}: {{ jobStatuses[status.job.status] }}</strong>
      <p v-if="status.job.backup_id" class="backup-id">Backup: {{ status.job.backup_id }}</p>
      <p v-if="status.job.message">{{ status.job.message }}</p>
      <p v-if="status.job.status === 'awaiting_resume'">
        The instance stays offline. A host operator must reconcile external activity before explicitly resuming it on the host.
      </p>
    </div>

    <section id="backups-saved" class="backup-section" aria-labelledby="backups-saved-title">
      <div class="backup-section__head">
        <h2 id="backups-saved-title" class="setting__group-title">Saved backups</h2>
        <button v-if="!loadError" type="button" class="btn btn--sm btn--outline" :disabled="loading || !!pending" @click="load">Refresh backups</button>
      </div>
      <p class="caption muted backup-note">Verification checks file integrity using checksums. It is not a full restore drill.</p>
      <p class="caption muted backup-note">
        <template v-if="status.last_verified_at">Last checksum verification: <time :datetime="status.last_verified_at">{{ date(status.last_verified_at) }}</time></template>
        <template v-else>No checksum verification recorded.</template>
      </p>
      <ul v-if="backups.length" class="backup-list" role="list">
        <li v-for="backup in backups" :key="backup.id" class="backup-row">
          <div>
            <strong><time :datetime="backup.created_at">{{ date(backup.created_at) }}</time></strong>
            <p class="caption muted backup-id">{{ size(backup.bytes) }} · Release {{ backup.release }} · {{ backup.id }}</p>
          </div>
          <SettingsActionsMenu :label="`Actions for backup ${backup.id}`" :disabled="!canChange">
            <q-item v-close-popup role="menuitem" clickable :disable="!canChange" @click="startJob('verify', backup.id)">
              <q-item-section>Verify</q-item-section>
            </q-item>
            <q-item v-close-popup role="menuitem" clickable class="settings-action--danger" :disable="!canChange" @click="openRestore(backup)">
              <q-item-section>Restore</q-item-section>
            </q-item>
          </SettingsActionsMenu>
        </li>
      </ul>
      <p v-else class="settings-state">No saved backups. <template v-if="status.available">Create a backup now or set a schedule below.</template></p>
    </section>

    <form v-if="status.available" id="backups-policy" class="backup-section" aria-labelledby="backups-policy-title" @submit.prevent="savePolicy">
      <h2 id="backups-policy-title" class="setting__group-title">Backup schedule and retention</h2>
      <div class="backup-policy-fields">
        <div class="settings-field-row">
          <div>
            <label for="backup-interval">Backup interval <small class="muted">(hours)</small></label>
            <p id="backup-interval-hint" class="caption muted">Enter 1–720 hours, or 0 to turn off automatic backups.</p>
          </div>
          <input id="backup-interval" v-model.number="draft.interval_hours" class="field" type="number" min="0" max="720" step="1" required aria-describedby="backup-interval-hint" :disabled="!!pending" />
        </div>
        <div class="settings-field-row">
          <div>
            <label for="backup-keep">Number of backups to keep</label>
            <p id="backup-keep-hint" class="caption muted">Keep 1–90 backups. Safety backups made before a restore are kept separately.</p>
          </div>
          <input id="backup-keep" v-model.number="draft.keep" class="field" type="number" min="1" max="90" step="1" required aria-describedby="backup-keep-hint" :disabled="!!pending" />
        </div>
      </div>
      <SettingsSaveBar :dirty="dirty" :saving="pending === 'policy'" :status="policyNotice" :error="policyError" :discard="resetPolicy"
        :discard-disabled="!!pending">
        <template #secondary>
          <button type="submit" class="btn btn--outline" :disabled="!canChange || !dirty || !validPolicy">Save backup policy</button>
        </template>
      </SettingsSaveBar>
    </form>
  </template>

  <q-dialog v-model="createOpen" aria-labelledby="backup-create-title" @hide="stopEstimate">
    <q-card class="backup-dialog">
      <h2 id="backup-create-title" class="setting__group-title">Create backup</h2>
      <p>This backup is saved to <code>{{ status?.destination }}</code>. Denkzeug goes offline briefly during capture.</p>
      <p v-if="estimating" class="caption muted" role="status">Estimating backup size and checking available space…</p>
      <p v-if="estimateError" class="settings-state settings-state--error" role="alert">{{ estimateError }}</p>
      <template v-if="capacity">
        <dl class="backup-capacity" aria-label="Estimated size by dataset">
          <template v-for="dataset in capacity.datasets" :key="dataset.name">
            <dt>{{ datasetNames[dataset.name] || dataset.name }}</dt><dd>{{ size(dataset.bytes) }}</dd>
          </template>
          <dt class="backup-capacity__total">Estimated backup size</dt><dd class="backup-capacity__total">{{ size(capacity.estimated_bytes) }}</dd>
          <dt>Space needed with reserve</dt><dd>{{ size(capacity.required_bytes) }}</dd>
          <dt>Free space at destination</dt><dd>{{ size(capacity.available_bytes) }}</dd>
        </dl>
        <p v-if="!fits" class="settings-state settings-state--warning" role="alert">Not enough space. Free up space on the backup destination and check again.</p>
        <p class="caption muted">The server rechecks space before capture. Host configuration and external secrets are not included.</p>
      </template>
      <div class="backup-dialog__actions">
        <button type="button" class="btn btn--outline" autofocus @click="createOpen = false">Cancel</button>
        <button v-if="!estimating" type="button" class="btn btn--outline" :disabled="!canChange" @click="measure">Check again</button>
        <button type="button" class="btn btn--primary" :disabled="!canChange || !fits" @click="confirmCreate">Create backup</button>
      </div>
    </q-card>
  </q-dialog>

  <q-dialog v-model="restoreOpen" :persistent="pending === 'restore'" aria-labelledby="backup-restore-title">
    <q-card v-if="restoreTarget" class="backup-dialog">
      <h2 id="backup-restore-title" class="setting__group-title">Restore this backup?</h2>
      <p><time :datetime="restoreTarget.created_at">{{ date(restoreTarget.created_at) }}</time> · Release {{ restoreTarget.release }}</p>
      <p class="caption muted backup-id">{{ restoreTarget.id }}</p>
      <p class="settings-state settings-state--warning">
        This replaces the instance’s data and requires the same release and storage configuration. Changes made since the backup will be lost. The instance stays offline until a host operator reconciles external activity and explicitly resumes it on the host.
      </p>
      <form @submit.prevent="confirmRestore">
        <label for="backup-restore-confirmation">Type <strong>RESTORE</strong> to confirm</label>
        <input id="backup-restore-confirmation" v-model="confirmation" class="field" autocomplete="off" autocapitalize="off" spellcheck="false" autofocus :disabled="pending === 'restore'" />
        <p v-if="restoreError" class="caption field-hint--bad" role="alert">{{ restoreError }}</p>
        <div class="backup-dialog__actions">
          <button type="button" class="btn btn--outline" :disabled="pending === 'restore'" @click="restoreOpen = false">Cancel</button>
          <button type="submit" class="btn btn--danger" :disabled="!canChange || confirmation !== 'RESTORE'">
            {{ pending === 'restore' ? 'Starting restore…' : 'Restore backup' }}
          </button>
        </div>
      </form>
    </q-card>
  </q-dialog>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, ApiError } from '../../api.js'
import { useSettingsLeaveGuard } from '../../settings-leave-guard.js'
import SettingsActionsMenu from './SettingsActionsMenu.vue'
import SettingsPageHeader from './SettingsPageHeader.vue'
import SettingsSaveBar from './SettingsSaveBar.vue'

const datasetNames = {
  'agentgateway-data': 'Model gateway and credentials',
  'backend-data': 'Settings and application database',
  'postgres-data': 'Workflow engine and run history',
  workflows: 'Workflow definitions',
  artifacts: 'Workflow artifacts',
  projects: 'Projects and worktrees',
  'chat-sessions': 'Chat sessions',
  'maxio-data': 'Workspace files and attachments',
  'extension-and-creative-apps': 'Extensions and creative apps'
}
const jobActions = { create: 'Backup creation', verify: 'Checksum verification', restore: 'Restore' }
const jobStatuses = { queued: 'Queued', running: 'Running', succeeded: 'Succeeded', failed: 'Failed', awaiting_resume: 'Awaiting host resume' }
const timestamp = new Intl.DateTimeFormat(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' })
const date = value => timestamp.format(new Date(value))
function size (bytes) {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  const unit = bytes > 0 ? Math.min(Math.floor(Math.log2(bytes) / 10), units.length - 1) : 0
  return `${(bytes / 1024 ** unit).toLocaleString(undefined, { maximumFractionDigits: 2 })} ${units[unit]}`
}

const status = ref(null), loading = ref(false), pending = ref('')
const loadError = ref(''), jobError = ref(''), policyError = ref(''), policyNotice = ref('')
const createOpen = ref(false), estimating = ref(false), capacity = ref(null), estimateError = ref('')
const fits = computed(() => !!capacity.value && capacity.value.available_bytes >= capacity.value.required_bytes)
const draft = ref({}), restoreOpen = ref(false), restoreTarget = ref(null), confirmation = ref(''), restoreError = ref('')
const backups = computed(() => [...(status.value?.backups || [])].sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at)))
const jobActive = computed(() => ['queued', 'running'].includes(status.value?.job?.status))
const canChange = computed(() => !!status.value?.available && !loading.value && !loadError.value && !pending.value && !jobActive.value && status.value.job?.status !== 'awaiting_resume')
const dirty = computed(() => !!status.value && (draft.value.interval_hours !== status.value.policy.interval_hours || draft.value.keep !== status.value.policy.keep))
const validPolicy = computed(() => {
  const { interval_hours, keep } = draft.value
  return Number.isInteger(interval_hours) && interval_hours >= 0 && interval_hours <= 720 && Number.isInteger(keep) && keep >= 1 && keep <= 90
})
useSettingsLeaveGuard(dirty, 'Discard unsaved backup policy changes and leave this page?', pending)
watch(dirty, value => { if (value) policyNotice.value = '' })

let timer, estimateTimer, estimateRequest
const lifetime = new AbortController()
function poll () {
  clearTimeout(timer)
  if (jobActive.value && !lifetime.signal.aborted) timer = setTimeout(load, loadError.value ? 8000 : 2500)
}
async function load () {
  if (loading.value || pending.value || lifetime.signal.aborted) return
  clearTimeout(timer)
  loading.value = true
  try {
    const next = await api.backups(AbortSignal.any([lifetime.signal, AbortSignal.timeout(10000)]))
    if (lifetime.signal.aborted) return
    if (!dirty.value) draft.value = { ...next.policy }
    status.value = next
    loadError.value = ''
  } catch (error) {
    if (lifetime.signal.aborted) return
    loadError.value = jobActive.value && status.value.job.action === 'restore'
      ? 'Can’t check restore progress. The instance may be offline. Ask the host operator to check the restore before retrying.'
      : `Couldn’t load backups. ${error.message}`
  } finally {
    loading.value = false
    poll()
  }
}
function resetPolicy () {
  draft.value = { ...status.value.policy }
  policyError.value = ''
}
async function savePolicy () {
  if (!canChange.value || !dirty.value || !validPolicy.value) return
  pending.value = 'policy'
  policyError.value = policyNotice.value = ''
  const policy = { interval_hours: draft.value.interval_hours, keep: draft.value.keep }
  try {
    await api.saveBackupPolicy(policy)
    status.value = { ...status.value, policy }
    policyNotice.value = 'Backup policy saved.'
  } catch (error) {
    policyError.value = error.message
  } finally {
    pending.value = ''
    await load()
  }
}
function stopEstimate () {
  clearTimeout(estimateTimer)
  estimateRequest?.abort()
  estimateRequest = null
  estimating.value = false
}
function openCreate () {
  if (!canChange.value) return
  if (!status.value.supports_estimates) {
    startJob('create')
    return
  }
  createOpen.value = true
  measure()
}
function measure () {
  stopEstimate()
  estimating.value = true
  capacity.value = null
  estimateError.value = ''
  estimateRequest = new AbortController()
  readEstimate(estimateRequest.signal, true)
}
async function readEstimate (signal, start = false) {
  try {
    const fetchEstimate = start ? api.measureBackup : api.backupEstimate
    const estimate = await fetchEstimate(AbortSignal.any([signal, AbortSignal.timeout(10000)]))
    if (signal.aborted || !createOpen.value) return
    if (estimate.status === 'running') {
      estimateTimer = setTimeout(() => readEstimate(signal), 1500)
      return
    }
    if (estimate.status === 'ready' && estimate.capacity) capacity.value = estimate.capacity
    else estimateError.value = estimate.message || 'The estimate is no longer available. Check again.'
  } catch (error) {
    if (!signal.aborted) estimateError.value = `Couldn’t check backup size. ${error.message}`
  }
  if (!signal.aborted) estimating.value = false
}
function confirmCreate () {
  if (!createOpen.value || !fits.value || !canChange.value) return
  createOpen.value = false
  startJob('create')
}
function openRestore (backup) {
  if (!canChange.value) return
  restoreTarget.value = backup
  confirmation.value = restoreError.value = ''
  restoreOpen.value = true
}
function confirmRestore () {
  if (restoreOpen.value && restoreTarget.value && confirmation.value === 'RESTORE') startJob('restore', restoreTarget.value.id)
}
async function startJob (action, backupId) {
  if (!canChange.value) return
  pending.value = action
  jobError.value = restoreError.value = ''
  try {
    const job = await api.startBackupJob({ action, ...(backupId ? { backup_id: backupId } : {}), ...(action === 'restore' ? { confirmation: confirmation.value } : {}) })
    status.value = { ...status.value, job }
    if (action === 'restore') restoreOpen.value = false
  } catch (error) {
    // A lost response does not prove that the server rejected the job, especially during restore.
    const uncertain = error instanceof ApiError ? error.status >= 500 : error.message !== 'Change cancelled.'
    if (uncertain) {
      jobError.value = action === 'restore'
        ? 'Couldn’t confirm that the restore was accepted. The instance may be offline. Ask the host operator to check before starting another restore.'
        : 'Couldn’t confirm that the job was accepted. Check the latest backup status before retrying.'
      restoreOpen.value = false
    } else if (action === 'restore') {
      restoreError.value = error.message
    } else {
      jobError.value = error.message
    }
  } finally {
    pending.value = ''
    await load()
  }
}

onMounted(load)
onBeforeUnmount(() => { clearTimeout(timer); stopEstimate(); lifetime.abort() })
</script>

<style scoped>
.backup-destination, .backup-id, .settings-state { overflow-wrap: anywhere; }
.backup-section { margin-block: var(--space-5); }
.backup-section__head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: var(--space-2); }
.backup-destination p, .backup-row p, .settings-state > p, .backup-policy-fields p { margin: var(--space-1) 0 0; }
.backup-note { margin: var(--space-1) 0 0; }
.backup-policy-fields { max-width: 36rem; margin-bottom: var(--space-3); }
.backup-policy-fields .settings-field-row + .settings-field-row { margin-top: var(--space-2); }
.backup-list { list-style: none; margin: var(--space-3) 0 0; padding: 0; }
.backup-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: var(--space-3); padding: var(--space-2) 0; border-block-start: 1px solid var(--border); }
.backup-row:last-child { border-block-end: 1px solid var(--border); }
.backup-dialog { width: min(30rem, 94vw); padding: var(--space-4); color: var(--text); background: var(--surface-panel); overflow-wrap: anywhere; }
.backup-dialog .field { display: block; width: 100%; margin-block: var(--space-2); }
.backup-dialog__actions { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: var(--space-2); margin-top: var(--space-3); }
.backup-capacity { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: var(--space-1) var(--space-3); }
.backup-capacity dd { margin: 0; text-align: end; font-variant-numeric: tabular-nums; }
.backup-capacity__total { border-block-start: 1px solid var(--border); padding-top: var(--space-2); font-weight: 600; }
</style>
