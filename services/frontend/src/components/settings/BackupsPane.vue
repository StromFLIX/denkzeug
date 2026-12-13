<template>
  <SettingsPageHeader title="Backups" description="Create a recovery copy of this Denkzeug instance." />

  <p v-if="!overview && !statusError" class="caption muted" role="status">Loading backup status…</p>
  <div v-if="statusError" class="settings-state settings-state--error backup-status" role="alert">
    <p>{{ statusError }}</p>
    <button type="button" class="btn btn--sm btn--outline" :disabled="loading" @click="load">Retry status check</button>
  </div>

  <template v-if="overview">
    <div class="settings-state backup-status" :class="{
      'settings-state--warning': busy || !operational,
      'settings-state--error': !busy && (phase === 'failed' || job?.status === 'failed')
    }" role="status">
      <div>
        <strong>{{ phaseTitle }}</strong>
        <p v-if="phaseDetail">{{ phaseDetail }}</p>
        <p v-if="canDownload && expiresAt">Available until <time :datetime="new Date(expiresAt).toISOString()">{{ expiryFormat.format(expiresAt) }}</time>.</p>
        <p v-if="job?.message && (busy || job.status === 'failed')">{{ job.message }}</p>
      </div>
      <div v-if="canDownload" class="backup-download-actions">
        <a v-if="!isNative" class="btn btn--sm btn--primary" :href="backupDownloadPath(job.id)">Download encrypted backup</a>
        <button v-else type="button" class="btn btn--sm btn--primary" :disabled="downloading" @click="download">
          {{ downloading ? 'Downloading…' : 'Download encrypted backup' }}
        </button>
        <button type="button" class="btn btn--sm btn--outline" :disabled="downloading" @click="deleteDownload">Delete server copy</button>
      </div>
    </div>
    <p v-if="downloadError" class="settings-state settings-state--error" role="alert">{{ downloadError }}</p>

    <section id="backups-create" class="backup-section" aria-labelledby="backups-create-title">
      <h2 id="backups-create-title" class="setting__group-title">Create a backup</h2>
      <form class="backup-form" @submit.prevent="start">
        <fieldset :disabled="!canConfigure || starting">
          <legend>Destination</legend>
          <label class="backup-option">
            <input v-model="destination" type="radio" name="backup-destination" value="download" aria-describedby="backup-download-hint" />
            <span>
              <strong>Encrypted download</strong>
              <span id="backup-download-hint" class="caption muted">Download the archive once the backup finishes. Keep a copy away from this server.</span>
            </span>
          </label>
          <label v-if="overview.mounted_destination" class="backup-option">
            <input v-model="destination" type="radio" name="backup-destination" value="mount" aria-describedby="backup-mount-hint" />
            <span>
              <strong>Mounted storage</strong>
              <span id="backup-mount-hint" class="caption muted">Save an encrypted archive to the private directory configured by your host operator.</span>
            </span>
          </label>
        </fieldset>

        <div class="backup-recipient">
          <label for="backup-recipient">age public key</label>
          <input id="backup-recipient" v-model.trim="recipient" class="field" type="text" placeholder="age1…"
            autocomplete="off" autocapitalize="off" autocorrect="off" spellcheck="false"
            required :disabled="!canConfigure || starting" :aria-invalid="invalidRecipient || undefined"
            :aria-describedby="invalidRecipient ? 'backup-recipient-hint backup-recipient-error' : 'backup-recipient-hint'" />
          <p id="backup-recipient-hint" class="caption muted">
            Use the public key from age-keygen. Only the matching private key can decrypt the archive.
            Keep the private key somewhere safe and never paste it here.
          </p>
          <p v-if="invalidRecipient" id="backup-recipient-error" class="caption field-hint--bad">Enter an age public key beginning with <code>age1</code>, not a private key.</p>
        </div>

        <div class="backup-estimate">
          <div class="settings-section-heading">
            <h3>Size estimate</h3>
            <button type="button" class="btn btn--sm btn--outline" :disabled="!canConfigure || estimating || starting" @click="measure">Check size</button>
          </div>
          <p v-if="estimating" class="caption muted" role="status">Checking backup size and free space…</p>
          <p v-else-if="estimateError" class="settings-state settings-state--error" role="alert">{{ estimateError }}</p>
          <div v-else-if="capacity" role="status">
            <dl class="backup-capacity" aria-label="Estimated size and server space">
              <template v-for="dataset in capacity.datasets || []" :key="dataset.name">
                <dt>{{ datasetNames[dataset.name] || dataset.name }}</dt><dd>{{ formatBytes(dataset.bytes) }}</dd>
              </template>
              <dt><strong>Estimated backup size</strong></dt><dd><strong>{{ formatBytes(capacity.estimated_bytes) }}</strong></dd>
              <template v-if="capacity.shared_filesystem">
                <dt>Required on the shared filesystem</dt><dd>{{ formatBytes(capacity.target.required_bytes + capacity.scratch.required_bytes) }}</dd>
                <dt>Free on the shared filesystem</dt><dd>{{ formatBytes(Math.min(capacity.target.available_bytes, capacity.scratch.available_bytes)) }}</dd>
              </template>
              <template v-else>
                <dt>Archive space needed</dt><dd>{{ formatBytes(capacity.target.required_bytes) }}</dd>
                <dt>Archive space available</dt><dd>{{ formatBytes(capacity.target.available_bytes) }}</dd>
                <dt>Temporary space needed</dt><dd>{{ formatBytes(capacity.scratch.required_bytes) }}</dd>
                <dt>Temporary space available</dt><dd>{{ formatBytes(capacity.scratch.available_bytes) }}</dd>
              </template>
            </dl>
            <p v-if="!fits" class="settings-state settings-state--warning">Not enough space. Ask your host operator to free up space, then check again.</p>
            <p class="caption muted">The server checks space again before capture. Host configuration and external secrets are not included.</p>
          </div>
          <p v-else class="caption muted">Check how much space the backup will need on the selected destination.</p>
        </div>

        <p v-if="startError && !busy" class="settings-state settings-state--error" role="alert">{{ startError }}</p>
        <div class="backup-submit">
          <p class="caption muted">New work and changes are paused while the backup captures data. You can still browse the instance.</p>
          <button type="submit" class="btn btn--primary" :disabled="!canConfigure || starting || !fits || !recipientValid">
            {{ starting ? 'Starting backup…' : 'Create backup' }}
          </button>
        </div>
      </form>
    </section>
  </template>

  <section id="backups-restore" class="backup-section" aria-labelledby="backups-restore-title">
    <h2 id="backups-restore-title" class="setting__group-title">Offline restore</h2>
    <p>Restores are not available in Settings. A host operator must stop the instance and follow the restore runbook. Keep the backup, the matching private key, and your host configuration and external secrets available separately.</p>
    <a href="https://github.com/StromFLIX/denkzeug/blob/main/docs/backups.md" target="_blank" rel="noopener noreferrer">Read the backup and restore runbook</a>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, backupDownloadPath, isNative } from '../../api.js'
import { saveDownload } from '../../file-download.js'
import SettingsPageHeader from './SettingsPageHeader.vue'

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
const phaseLabels = {
  queued: 'Backup queued', running: 'Backup in progress', preparing: 'Preparing backup',
  draining: 'Waiting for active work to finish', quiescing: 'Pausing writes', frozen: 'Writes paused',
  capturing: 'Capturing data', resuming: 'Reopening writes', verifying: 'Verifying snapshot',
  packaging: 'Packaging archive', encrypting: 'Encrypting archive', finalizing: 'Finalizing backup'
}
const phaseDetails = {
  draining: 'New work can’t start while active agent turns and workflows finish.',
  frozen: 'Changes are temporarily blocked. You can still browse the instance.',
  capturing: 'Changes are temporarily blocked. You can still browse the instance.',
  packaging: 'You can make changes while the archive is prepared.',
  encrypting: 'You can make changes while the archive is encrypted.'
}
const expiryFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })
const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
function formatBytes (bytes) {
  const unit = bytes > 0 ? Math.min(Math.floor(Math.log2(bytes) / 10), units.length - 1) : 0
  return `${(bytes / 1024 ** unit).toLocaleString(undefined, { maximumFractionDigits: 2 })} ${units[unit]}`
}

const lifetime = new AbortController()
const overview = ref(null), loading = ref(false), statusError = ref('')
const destination = ref('download'), recipient = ref('')
const capacity = ref(null), estimating = ref(false), estimateError = ref('')
const starting = ref(false), startError = ref(''), downloading = ref(false), downloadError = ref('')
const job = computed(() => overview.value?.job)
const phase = computed(() => {
  if (overview.value?.phase === 'recovery-required') return 'recovery-required'
  if (!overview.value?.available) return 'unavailable'
  if (overview.value.phase === 'read-only') return 'capturing'
  if (overview.value.phase === 'draining') return 'draining'
  return job.value?.status ?? 'idle'
})
const operational = computed(() => overview.value?.available && phase.value !== 'recovery-required')
const busy = computed(() => Object.hasOwn(phaseLabels, phase.value))
const canConfigure = computed(() => operational.value && !busy.value && !canDownload.value && !statusError.value && !loading.value)
const expiresAt = computed(() => Number.isFinite(job.value?.expires_at) ? job.value.expires_at * 1000 : null)
const expired = ref(false)
const canDownload = computed(() => operational.value && !busy.value && !expired.value && !statusError.value && job.value?.status === 'ready' && job.value.destination === 'download' && !!job.value.id)
const fits = computed(() => capacity.value?.fits === true)
// Full recipient validation (including checksum) belongs to the server. Never send an identity/private key.
const invalidRecipient = computed(() => !!recipient.value && !/^age1[023456789acdefghjklmnpqrstuvwxyz]{58}$/.test(recipient.value))
const recipientValid = computed(() => !invalidRecipient.value && !!recipient.value)
const phaseTitle = computed(() => {
  if (phase.value === 'unavailable') return 'Backups unavailable'
  if (busy.value) return phaseLabels[phase.value]
  if (phase.value === 'recovery-required') return 'Backup recovery required'
  if (!operational.value) return 'Backup status unavailable'
  if (expired.value) return 'Backup download expired'
  if (job.value?.status === 'ready') return job.value.destination === 'mount' ? 'Backup saved to mounted storage' : 'Encrypted backup ready'
  if (phase.value === 'failed' || job.value?.status === 'failed') return 'Backup failed'
  return 'Ready to back up'
})
const phaseDetail = computed(() => {
  if (phase.value === 'unavailable') return 'Ask your host operator to enable the backup service.'
  if (busy.value) return Object.hasOwn(phaseDetails, phase.value) ? phaseDetails[phase.value] : 'Status updates automatically while the backup runs.'
  if (!operational.value) return 'Check with your host operator before starting a backup.'
  if (expired.value) return 'Create another backup if you still need a copy.'
  if (canDownload.value) return 'Save the archive, then delete the server copy to start another backup.'
  return ''
})

let timer, expiryTimer, estimateRequest
function updateExpiry () {
  clearTimeout(expiryTimer)
  const remaining = expiresAt.value === null ? Infinity : expiresAt.value - Date.now()
  expired.value = phase.value === 'expired' || job.value?.status === 'expired' || (job.value?.destination === 'download' && remaining <= 0)
  if (job.value?.destination === 'download' && !expired.value && Number.isFinite(remaining)) {
    expiryTimer = setTimeout(updateExpiry, Math.min(remaining, 2147483647))
  }
}
watch([expiresAt, phase, job], updateExpiry)
async function load () {
  if (loading.value || starting.value || lifetime.signal.aborted) return
  clearTimeout(timer)
  loading.value = true
  try {
    overview.value = await api.backups(AbortSignal.any([lifetime.signal, AbortSignal.timeout(10000)]))
    statusError.value = ''
    if (!overview.value.mounted_destination && destination.value === 'mount') destination.value = 'download'
  } catch {
    if (lifetime.signal.aborted) return
    statusError.value = busy.value
      ? 'Couldn’t check progress. The backup may still be running; don’t restart it.'
      : 'Couldn’t load backup status. Check the connection and try again.'
  } finally {
    loading.value = false
    if ((busy.value || phase.value === 'unavailable') && !lifetime.signal.aborted) {
      timer = setTimeout(load, statusError.value || !busy.value ? 8000 : 2500)
    }
  }
}

function resetEstimate () {
  estimateRequest?.abort()
  capacity.value = null
  estimating.value = false
  estimateError.value = ''
}
watch(destination, resetEstimate, { flush: 'sync' })
watch(busy, active => {
  if (!active) return
  startError.value = ''
  resetEstimate()
})

async function measure () {
  if (!canConfigure.value || starting.value) return
  resetEstimate()
  estimateRequest = new AbortController()
  const { signal } = estimateRequest
  estimating.value = true
  try {
    const result = await api.backupEstimate(destination.value, AbortSignal.any([signal, AbortSignal.timeout(30000)]))
    if (signal.aborted) return
    if ([result?.estimated_bytes, result?.scratch?.required_bytes, result?.scratch?.available_bytes,
      result?.target?.required_bytes, result?.target?.available_bytes].some(value => !Number.isFinite(value) || value < 0) ||
      typeof result?.fits !== 'boolean' || typeof result?.shared_filesystem !== 'boolean') {
      throw new Error('The server returned an incomplete estimate.')
    }
    capacity.value = result
  } catch (error) {
    if (!signal.aborted) estimateError.value = `Couldn’t check backup size. ${error.message}`
  } finally {
    if (!signal.aborted) estimating.value = false
  }
}

async function start () {
  if (!canConfigure.value || starting.value || !fits.value || !recipientValid.value) return
  starting.value = true
  startError.value = downloadError.value = ''
  try {
    // This request may wait for password confirmation before being retried.
    const created = await api.startBackupJob({ destination: destination.value, recipient: recipient.value }, lifetime.signal)
    if (lifetime.signal.aborted) return
    overview.value = { ...overview.value, job: created }
    recipient.value = ''
    resetEstimate()
  } catch (error) {
    if (!lifetime.signal.aborted) startError.value = `Couldn’t confirm that the backup started. ${error.message}`
  } finally {
    starting.value = false
    load()
  }
}

async function deleteDownload () {
  if (!canDownload.value || downloading.value) return
  downloading.value = true
  downloadError.value = ''
  try {
    await api.deleteBackupDownload(job.value.id, lifetime.signal)
    await load()
  } catch {
    if (!lifetime.signal.aborted) downloadError.value = 'Couldn’t delete the server copy.'
  } finally {
    downloading.value = false
  }
}

async function download () {
  if (!canDownload.value || downloading.value) return
  const id = job.value.id
  downloading.value = true
  downloadError.value = ''
  try {
    const signal = lifetime.signal
    const archive = await api.downloadBackup(id, signal)
    const saved = await saveDownload(archive, `denkzeug-${id.replace(/[^a-zA-Z0-9_-]/g, '_')}.tar.gz.age`, 'application/octet-stream', signal)
    if (saved?.url) setTimeout(() => URL.revokeObjectURL(saved.url), 60000)
  } catch (error) {
    if (!lifetime.signal.aborted) downloadError.value = `Couldn’t download the backup. ${error.message}`
  } finally {
    downloading.value = false
  }
}

onMounted(load)
onBeforeUnmount(() => {
  lifetime.abort()
  estimateRequest?.abort()
  clearTimeout(timer)
  clearTimeout(expiryTimer)
})
</script>

<style scoped>
.backup-status { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-2); }
.backup-status p { margin: 0; overflow-wrap: anywhere; }
.backup-status .btn, .backup-form .btn { min-height: 44px; white-space: normal; }
.backup-status a.btn { text-decoration: none; }
.backup-status a.btn:focus-visible, .backup-section > a:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
.backup-section { border-top: 1px solid var(--border); padding-top: var(--space-3); margin-top: var(--space-4); font-size: .8125rem; line-height: 1.65; }
.backup-section > p { max-width: 66ch; margin: 0 0 var(--space-2); }
.backup-section > a { color: var(--accent); }
.backup-form { display: grid; gap: var(--space-3); max-width: 38rem; }
.backup-form fieldset { border: 0; margin: 0; padding: 0; min-width: 0; }
.backup-form legend, .backup-recipient label, .backup-estimate h3 { font: inherit; font-weight: 600; padding: 0; margin: 0 0 var(--space-1); }
.backup-option { display: flex; align-items: flex-start; gap: var(--space-2); min-height: 44px; padding: var(--space-2); border: 1px solid var(--border); border-radius: var(--radius-sm); }
.backup-option + .backup-option { margin-top: var(--space-1); }
.backup-option:has(input:checked) { border-color: var(--accent); }
.backup-option:has(input:enabled) { cursor: pointer; }
.backup-option input { margin: .3em 0 0; accent-color: var(--accent); }
.backup-option span { min-width: 0; overflow-wrap: anywhere; }
.backup-option .caption { display: block; }
.backup-recipient .field { display: block; width: 100%; min-height: 44px; margin-block: var(--space-1); }
.backup-recipient .field[aria-invalid='true'] { border-color: var(--danger); }
.backup-form p.caption { margin: 0; }
.backup-estimate { border-block: 1px solid var(--border); padding-block: var(--space-2); }
.backup-capacity { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: .25rem var(--space-2); margin: var(--space-2) 0; font-variant-numeric: tabular-nums; }
.backup-capacity dt { overflow-wrap: anywhere; }
.backup-capacity dd { margin: 0; text-align: end; }
.backup-submit { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: var(--space-2); }
.backup-submit p { flex: 1 1 20rem; }
</style>
