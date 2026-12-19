<template>
  <div class="bootstrap-restore">
    <!-- Phase 3: Restoring / reconnecting after apply -->
    <div v-if="restoring" class="bootstrap-restore__restarting" role="status" aria-live="polite">
      <div class="bootstrap-restore__progress-head">
        <span class="bootstrap-restore__dot" aria-hidden="true" />
        <strong>Restoring your workspace…</strong>
      </div>
      <p class="muted">{{ restoreBannerDetail }}</p>
      <div class="bootstrap-restore__track" aria-hidden="true">
        <div class="bootstrap-restore__bar bootstrap-restore__bar--indeterminate" />
      </div>
      <p class="caption muted">
        This page will switch to sign-in automatically once the restored server is ready.
      </p>
    </div>

    <p v-else-if="restoreStatusUnknown" class="account-error" role="alert">
      Restore status is unavailable. It may still be running or require recovery. Ask your server administrator to check the backup broker before retrying or restarting services.
    </p>

    <!-- Phase 1: Setup code + archive + key -> Verify -->
    <form v-else-if="!preview" class="account-form" @submit.prevent="verifyRestore">
      <label v-if="!entryToken">
        Setup code or link
        <input
          v-model="setupCode"
          class="field"
          required
          autocomplete="off"
          autocapitalize="none"
          spellcheck="false"
          placeholder="Paste the setup code or link from server logs"
          :disabled="busy"
        />
      </label>

      <div class="bootstrap-restore__field">
        <label for="bootstrap-restore-archive">Encrypted backup archive (.tar.gz.age)</label>
        <input
          id="bootstrap-restore-archive"
          type="file"
          accept=".age,.gz"
          class="field"
          :disabled="busy"
          @change="onArchivePicked"
        />
        <p v-if="archiveFile" class="caption muted mono">
          {{ archiveFile.name }} ({{ formatBytes(archiveFile.size) }})
        </p>
      </div>

      <div class="bootstrap-restore__field">
        <div class="bootstrap-restore__key-head">
          <label for="bootstrap-restore-key">Recovery key</label>
          <label class="bootstrap-restore__file-link caption">
            Load key file (.txt)
            <input type="file" accept=".txt,.key,text/plain" hidden :disabled="busy" @change="onKeyFilePicked" />
          </label>
        </div>
        <textarea
          id="bootstrap-restore-key"
          v-model="secretKey"
          class="field mono"
          rows="3"
          placeholder="AGE-SECRET-KEY-1…"
          autocomplete="off"
          autocapitalize="off"
          autocorrect="off"
          spellcheck="false"
          :disabled="busy"
          @input="onSecretKeyChanged"
        />
        <p class="caption muted">
          Used once in memory to decrypt and verify the archive. Never stored on the server.
        </p>
      </div>

      <div v-if="stageText" class="bootstrap-restore__progress" role="status" aria-live="polite">
        <div class="bootstrap-restore__progress-head">
          <span class="bootstrap-restore__dot" aria-hidden="true" />
          <span class="caption">{{ stageText }}</span>
          <span v-if="uploadTotal > 0" class="caption mono muted">
            {{ Math.round((uploadSent / uploadTotal) * 100) }}%
          </span>
        </div>
        <div class="bootstrap-restore__track" aria-hidden="true">
          <div
            v-if="uploadTotal > 0"
            class="bootstrap-restore__bar"
            :style="{ width: `${Math.min(100, (uploadSent / uploadTotal) * 100)}%` }"
          />
          <div v-else class="bootstrap-restore__bar bootstrap-restore__bar--indeterminate" />
        </div>
      </div>

      <p v-if="error" class="account-error" role="alert">{{ error }}</p>

      <button
        type="submit"
        class="btn btn--primary"
        :disabled="busy || !canVerify"
      >
        {{ busy ? 'Verifying…' : 'Verify backup' }}
      </button>
    </form>

    <!-- Phase 2: Verified archive summary -> Confirm & Apply -->
    <form v-else class="account-form" @submit.prevent="applyRestore">
      <div class="bootstrap-restore__preview">
        <div class="bootstrap-restore__preview-head">
          <div class="bootstrap-restore__preview-title">
            <span class="material-icons bootstrap-restore__ok" aria-hidden="true">verified</span>
            <strong>Archive verified — ready to restore</strong>
          </div>
          <button type="button" class="btn btn--sm bootstrap-restore__change" :disabled="busy" @click="clearPreview">
            Change file
          </button>
        </div>
        <dl class="bootstrap-restore__meta caption">
          <div><dt>Backup ID</dt><dd class="mono">{{ preview.id.slice(0, 12) }}</dd></div>
          <div><dt>Release</dt><dd class="mono">{{ preview.release }}</dd></div>
          <div><dt>Data size</dt><dd class="mono">{{ formatBytes(preview.bytes) }}</dd></div>
          <div><dt>Volumes</dt><dd>{{ preview.datasets.length }} verified</dd></div>
        </dl>
        <p v-if="!preview.same_environment" class="caption bootstrap-restore__warn">
          Note: Backup is from environment <strong>{{ preview.environment }}</strong>.
        </p>
        <p v-if="preview.safety_snapshot_fits === false" class="caption bootstrap-restore__warn">
          Low disk space for a pre-restore safety snapshot
          <template v-if="preview.staging_free_bytes != null && preview.safety_needed_bytes != null">
            ({{ formatBytes(preview.staging_free_bytes) }} free, need {{ formatBytes(preview.safety_needed_bytes) }})
          </template>.
          Free disk space or allow skipping the safety snapshot below.
        </p>
      </div>

      <label class="bootstrap-restore__check">
        <input v-model="pauseSchedules" type="checkbox" :disabled="busy" />
        <span>Pause scheduled workflows after restore until I review them</span>
      </label>

      <label v-if="preview.safety_snapshot_fits === false" class="bootstrap-restore__check">
        <input v-model="skipSafety" type="checkbox" :disabled="busy" />
        <span>Skip pre-restore safety snapshot (required when disk headroom is low)</span>
      </label>

      <label>
        <span>Type <code>RESTORE</code> to replace this empty instance</span>
        <input
          v-model.trim="confirmation"
          class="field mono"
          type="text"
          autocomplete="off"
          autocapitalize="characters"
          spellcheck="false"
          :disabled="busy"
        />
      </label>
      <p class="caption muted">
        Denkzeug will restart for ~30–60 seconds, then return to sign-in with your restored accounts.
      </p>

      <p v-if="error" class="account-error" role="alert">{{ error }}</p>

      <button
        type="submit"
        class="btn btn--primary"
        :disabled="busy || !canApply"
      >
        {{ busy ? 'Starting restore…' : 'Restore workspace' }}
      </button>
    </form>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref } from 'vue'
import { accountApi } from '../account.js'
import { extractAgeSecretKey } from '../age-keygen.js'
import { api } from '../api.js'

const props = defineProps({
  entryToken: { type: String, default: '' }
})
const emit = defineEmits(['restoring', 'restored'])

const setupCode = ref('')
const archiveFile = ref(null)
const secretKey = ref('')
const uploadId = ref('')
const uploadSent = ref(0)
const uploadTotal = ref(0)
const stageText = ref('')
const preview = ref(null)
const pauseSchedules = ref(true)
const skipSafety = ref(false)
const confirmation = ref('')
const busy = ref(false)
const restoring = ref(false)
const restoreStatusUnknown = ref(false)
const restoreBannerDetail = ref('Replacing volumes and restarting services. Waiting for server to come back…')
const error = ref('')

const lifetime = new AbortController()
let reconnectTimer = null

function formatBytes (bytes) {
  const n = Number(bytes || 0)
  if (n < 1024) return `${n} B`
  const units = ['KiB', 'MiB', 'GiB', 'TiB']
  let v = n / 1024
  let i = 0
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++ }
  return `${v.toFixed(v >= 100 ? 0 : 1)} ${units[i]}`
}

function resolveSetupToken () {
  const value = (props.entryToken || setupCode.value).trim()
  if (!value) return ''
  if (!value.includes('://')) return value
  try {
    const link = new URL(value)
    const token = new URLSearchParams(link.hash.slice(1)).get('bootstrap')
    if (!token) throw new Error()
    return token
  } catch {
    throw new Error('Paste the setup code or setup link from your server logs.')
  }
}

const canVerify = computed(() => {
  const hasCode = Boolean((props.entryToken || setupCode.value).trim())
  const hasFile = Boolean(archiveFile.value)
  const hasKey = Boolean(extractAgeSecretKey(secretKey.value))
  return hasCode && hasFile && hasKey
})

const canApply = computed(() => (
  Boolean(preview.value) &&
  confirmation.value === 'RESTORE' &&
  (preview.value.safety_snapshot_fits !== false || skipSafety.value)
))

function onArchivePicked (event) {
  if (uploadId.value) {
    try {
      const token = resolveSetupToken()
      if (token) accountApi.discardBootstrapRestoreUpload(token, uploadId.value).catch(() => {})
    } catch { /* ignore invalid code while cleaning up */ }
    uploadId.value = ''
  }
  archiveFile.value = event.target?.files?.[0] ?? null
  preview.value = null
  confirmation.value = ''
  error.value = ''
}

function clearPreview () {
  preview.value = null
  confirmation.value = ''
  error.value = ''
}

function onSecretKeyChanged () {
  if (preview.value) {
    preview.value = null
    confirmation.value = ''
  }
}

async function onKeyFilePicked (event) {
  const file = event.target?.files?.[0]
  if (!file) return
  try {
    const text = await file.text()
    const extracted = extractAgeSecretKey(text)
    if (!extracted) {
      error.value = 'Selected file does not contain a valid AGE-SECRET-KEY-1… key.'
      return
    }
    secretKey.value = extracted
    preview.value = null
    confirmation.value = ''
    error.value = ''
  } catch {
    error.value = 'Could not read recovery key file.'
  }
}

async function uploadArchiveInChunks (token, file) {
  const session = await accountApi.initBootstrapRestoreUpload(token, lifetime.signal)
  const chunkSize = session.chunk_size || 16 * 1024 * 1024
  uploadSent.value = 0
  uploadTotal.value = file.size
  stageText.value = `Uploading archive (0 / ${formatBytes(file.size)})…`

  let offset = 0
  try {
    while (offset < file.size) {
      const slice = file.slice(offset, Math.min(offset + chunkSize, file.size))
      let attempts = 0
      while (true) {
        try {
          const res = await accountApi.appendBootstrapRestoreUploadChunk(
            token,
            session.upload_id,
            offset,
            slice,
            lifetime.signal
          )
          offset = res.received_bytes
          uploadSent.value = offset
          stageText.value = `Uploading archive (${formatBytes(offset)} / ${formatBytes(file.size)})…`
          break
        } catch (err) {
          attempts++
          if (attempts >= 3 || lifetime.signal.aborted || (err.status && err.status >= 400 && err.status < 500 && err.status !== 408)) {
            throw err
          }
          await new Promise(resolve => setTimeout(resolve, 1500 * attempts))
        }
      }
    }
  } catch (err) {
    accountApi.discardBootstrapRestoreUpload(token, session.upload_id).catch(() => {})
    throw err
  }
  // Reuse a session for verification only after every chunk has been uploaded.
  uploadId.value = session.upload_id
  uploadTotal.value = 0
  return session.upload_id
}

async function pollVerification (token, verifyId) {
  stageText.value = 'Decrypting and verifying archive checksums…'
  while (!lifetime.signal.aborted) {
    await new Promise(resolve => setTimeout(resolve, 1500))
    const data = await accountApi.bootstrapRestoreStatus(
      token,
      AbortSignal.any([lifetime.signal, AbortSignal.timeout(10000)])
    )
    const st = data?.restore
    if (!st || (verifyId && st.id && st.id !== verifyId)) continue
    if (st.message) {
      const p = data?.progress
      if (p?.operation === 'verify_restore' && p.bytes_done != null && p.bytes_total > 0) {
        stageText.value = `${st.message} (${formatBytes(p.bytes_done)} / ${formatBytes(p.bytes_total)})`
      } else {
        stageText.value = st.message
      }
    }
    if (st.status === 'verified' && st.preview) {
      return st.preview
    }
    if (st.status === 'verify_failed' || st.status === 'failed') {
      throw new Error(st.error || st.message || 'Archive verification failed.')
    }
  }
  throw new Error('Verification cancelled.')
}

async function verifyRestore () {
  if (!canVerify.value || busy.value) return
  busy.value = true
  error.value = ''
  skipSafety.value = false
  try {
    const token = resolveSetupToken()
    const key = extractAgeSecretKey(secretKey.value)
    if (!archiveFile.value.size) throw new Error('The selected backup archive is empty. Choose another file.')
    const id = uploadId.value || await uploadArchiveInChunks(token, archiveFile.value)
    const started = await accountApi.startBootstrapRestoreVerify(
      token,
      { upload_id: id, secret_key: key },
      lifetime.signal
    ).catch(err => {
      if (err.status === 404) {
        uploadId.value = ''
        throw new Error('The uploaded backup is no longer available. Click Verify backup to upload it again.')
      }
      throw err
    })
    if (started?.status === 'verified' && started.preview) {
      preview.value = started.preview
    } else {
      preview.value = await pollVerification(token, started?.id)
    }
  } catch (err) {
    error.value = err.message || 'Could not verify backup archive.'
  } finally {
    busy.value = false
    stageText.value = ''
    uploadTotal.value = 0
  }
}

async function applyRestore () {
  if (!canApply.value || busy.value) return
  busy.value = true
  error.value = ''
  try {
    const token = resolveSetupToken()
    await accountApi.applyBootstrapRestore(
      token,
      {
        verify_token: preview.value.verify_token,
        confirmation: 'RESTORE',
        pause_schedules: pauseSchedules.value,
        skip_safety_snapshot: skipSafety.value
      },
      lifetime.signal
    )
    // Keep uploaded file on server — docker-broker cleans it up once restore finishes.
    uploadId.value = ''
    secretKey.value = ''
    confirmation.value = ''
    beginReconnect(Date.now() / 1000)
  } catch (err) {
    error.value = err.message || 'Could not start restore.'
  } finally {
    busy.value = false
  }
}

function beginReconnect (startedAt) {
  restoring.value = true
  emit('restoring', true)
  let sawDowntime = false
  const probe = async () => {
    if (lifetime.signal.aborted) return
    try {
      await api.health()
      if (sawDowntime || Date.now() / 1000 - startedAt > 12) {
        const meta = await accountApi.meta().catch(() => null)
        if (meta && !meta.setup_required) {
          restoring.value = false
          emit('restoring', false)
          emit('restored')
          return
        }
      }
    } catch {
      sawDowntime = true
      restoreBannerDetail.value = 'Denkzeug is restarting with the restored volumes. Waiting for health check…'
    }
    if (!restoreStatusUnknown.value && Date.now() / 1000 - startedAt >= 120) {
      restoring.value = false
      restoreStatusUnknown.value = true
      emit('restoring', false)
    }
    // Keep checking in the background; longer restores can still reach sign-in.
    reconnectTimer = setTimeout(probe, restoreStatusUnknown.value ? 15000 : 2500)
  }
  reconnectTimer = setTimeout(probe, 2500)
}

onBeforeUnmount(() => {
  if (uploadId.value) {
    try {
      const token = resolveSetupToken()
      if (token) accountApi.discardBootstrapRestoreUpload(token, uploadId.value).catch(() => {})
    } catch { /* ignore */ }
  }
  lifetime.abort()
  clearTimeout(reconnectTimer)
})
</script>

<style scoped>
.bootstrap-restore__field {
  display: grid;
  gap: .45rem;
  font-size: .875rem;
}

.bootstrap-restore__field label {
  display: block;
}

.bootstrap-restore__field textarea {
  width: 100%;
  min-width: 0;
  resize: vertical;
  line-height: 1.45;
  padding: .65rem .75rem;
  font-size: max(16px, .82rem);
}

.bootstrap-restore__field .caption {
  margin: 0;
}

.bootstrap-restore__field input[type="file"] {
  padding-top: .5rem;
}

.bootstrap-restore__key-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: .75rem;
}

.bootstrap-restore__file-link {
  color: var(--accent);
  cursor: pointer;
  font-weight: 500;
}

.bootstrap-restore__file-link:hover {
  text-decoration: underline;
}

.bootstrap-restore__progress,
.bootstrap-restore__restarting {
  display: grid;
  gap: .6rem;
  padding: .85rem;
  border-radius: var(--radius-md);
  background: var(--surface-raised);
  border: 1px solid var(--border);
}

.bootstrap-restore__restarting {
  margin-top: 1.25rem;
}

.bootstrap-restore__progress-head {
  display: flex;
  align-items: center;
  gap: .5rem;
}

.bootstrap-restore__progress-head > :nth-child(2) {
  flex: 1;
}

.bootstrap-restore__dot {
  width: .55rem;
  height: .55rem;
  border-radius: 50%;
  background: var(--accent);
  flex: none;
  animation: bootstrap-restore-pulse 1.5s ease-in-out infinite;
}

@keyframes bootstrap-restore-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: .35; }
}

.bootstrap-restore__track {
  height: 6px;
  border-radius: var(--radius-pill);
  background: var(--surface-panel);
  overflow: hidden;
}

.bootstrap-restore__bar {
  height: 100%;
  background: var(--accent);
  border-radius: var(--radius-pill);
  transition: width .35s ease;
}

.bootstrap-restore__bar--indeterminate {
  width: 42%;
  animation: bootstrap-restore-slide 1.5s ease-in-out infinite;
}

@keyframes bootstrap-restore-slide {
  0% { transform: translateX(-100%); }
  100% { transform: translateX(260%); }
}

.bootstrap-restore__preview {
  display: grid;
  gap: .65rem;
  padding: .9rem;
  border-radius: var(--radius-md);
  background: var(--surface-raised);
  border: 1px solid var(--border);
}

.bootstrap-restore__preview-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: .35rem .5rem;
}

.bootstrap-restore__preview-title {
  display: flex;
  align-items: center;
  gap: .45rem;
  min-width: 0;
}

.bootstrap-restore__change {
  min-height: 32px !important;
  padding: .25rem .6rem;
  font-size: .75rem;
  flex: none;
}

.bootstrap-restore__ok {
  color: var(--success);
  font-size: 1.15rem;
}

.bootstrap-restore__warn {
  color: var(--danger, #b42332);
  margin: 0;
}

.bootstrap-restore__meta {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: .45rem .85rem;
  margin: 0;
}

.bootstrap-restore__meta dt {
  color: var(--text-muted);
  font-size: .75rem;
}

.bootstrap-restore__meta dd {
  margin: .1rem 0 0;
  color: var(--text);
  overflow-wrap: anywhere;
}

.bootstrap-restore__check {
  display: flex !important;
  align-items: flex-start;
  gap: .6rem;
  font-size: .85rem;
  cursor: pointer;
}

.bootstrap-restore__check input {
  width: auto !important;
  min-height: 0 !important;
  margin-top: .2rem;
  flex: none;
}

@media (max-width: 300px) {
  .bootstrap-restore__meta {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
