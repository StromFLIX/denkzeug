<template>
  <SettingsPageHeader :title="titles[destination]" :description="descriptions[destination]">
    <template v-if="destination === 'overview'" #actions>
      <button type="button" class="btn btn--outline" :disabled="loading || !!busy" @click="load">Refresh usage</button>
    </template>
  </SettingsPageHeader>

  <div v-if="destination === 'overview' && needsMaintenance" class="storage-callout caption" role="status">
    <span>Storage needs attention.</span>
    <RouterLink to="/settings/storage/maintenance">Open maintenance</RouterLink>
  </div>
  <div v-if="error" class="storage-callout storage-callout--error caption" role="alert">
    <span>{{ error }}</span>
    <button type="button" class="btn btn--sm btn--outline" @click="load">Retry loading</button>
  </div>
  <p v-if="operationError" class="storage-callout storage-callout--error caption" role="alert">{{ operationError }}</p>
  <p v-if="notice && destination !== 'limits'" class="storage-callout caption" role="status">{{ notice }}</p>
  <p v-if="loading && !status && destination !== 'outputs'" class="caption muted" role="status">Loading storage status…</p>

  <div v-if="status && destination === 'overview'" class="storage-page">
    <section class="storage-section" aria-labelledby="output-storage-usage">
      <h2 id="output-storage-usage" class="setting__group-title">Output storage usage</h2>
      <p class="storage-quota"><strong>{{ bytes(status.usage.charged_bytes) }}</strong> charged of {{ bytes(status.policy.global_limit_bytes) }}</p>
      <progress class="storage-progress" :value="Math.min(status.usage.charged_bytes, status.policy.global_limit_bytes)" :max="status.policy.global_limit_bytes" aria-label="Output storage quota" />
      <p class="caption muted">{{ bytes(Math.max(0, status.policy.global_limit_bytes - status.usage.charged_bytes)) }} quota remaining</p>
      <p class="storage-usage-count caption muted">{{ counted(status.usage.output_count, 'output') }}, {{ counted(status.usage.revision_count, 'revision') }}, {{ counted(status.usage.file_count, 'file') }}</p>
      <SettingsDisclosure class="storage-usage-details" title="Usage breakdown">
        <dl class="storage-metrics">
          <div><dt>Retained originals</dt><dd>{{ bytes(status.usage.original_bytes) }}</dd></div>
          <div><dt>Safe previews</dt><dd>{{ bytes(status.usage.preview_bytes) }}</dd></div>
          <div><dt>Upload reservations</dt><dd>{{ bytes(status.usage.reserved_bytes) }}</dd></div>
          <div><dt>Awaiting object deletion</dt><dd>{{ bytes(status.usage.pending_deletion_bytes) }}</dd></div>
          <div><dt>Temporary copies (not charged)</dt><dd>{{ bytes(status.usage.temporary_bytes) }}</dd></div>
        </dl>
        <p class="caption muted">Temporary copies may take up to 11 minutes to clear.</p>
      </SettingsDisclosure>
      <div v-if="status.policy.retention_days" class="storage-callout storage-callout--warning caption">
        <span>Automatic permanent cleanup is enabled: revisions older than {{ status.policy.retention_days }} days are removed{{ status.policy.retention_keep_latest ? ', keeping current revisions' : ', including current revisions' }}.</span>
        <RouterLink to="/settings/storage/limits">Review retention</RouterLink>
      </div>
    </section>

    <section class="storage-section" aria-labelledby="storage-system-capacity">
      <h2 id="storage-system-capacity" class="setting__group-title">System capacity</h2>
      <p class="caption muted">Mounted filesystems may share a disk, so don’t add their totals. Increasing an output quota does not create physical disk space.</p>
      <section v-for="disk in status.filesystems" :key="disk.label" class="storage-disk" :aria-label="disk.label">
        <h3>{{ disk.label }}</h3>
        <template v-if="disk.available">
          <p><strong>{{ bytes(disk.available_bytes) }}</strong> available of {{ bytes(disk.total_bytes) }}</p>
          <p class="caption muted">{{ bytes(disk.used_bytes) }} used by all system data</p>
        </template>
        <p v-else class="caption muted">Capacity unavailable: {{ disk.reason }}</p>
      </section>
    </section>

    <section class="storage-section" aria-labelledby="storage-connection">
      <h2 id="storage-connection" class="setting__group-title">Storage connection</h2>
      <p class="caption"><strong>{{ status.health.status === 'ok' ? 'Connected' : 'Unavailable' }}</strong> — {{ status.provider }}</p>
      <dl class="storage-metrics">
        <div><dt>Bucket</dt><dd>{{ status.bucket }}</dd></div>
        <div><dt>Endpoint</dt><dd>{{ status.endpoint }}</dd></div>
        <div><dt>Region</dt><dd>{{ status.region }}</dd></div>
      </dl>
      <p v-if="status.health.error" class="caption field-hint--bad" role="alert">{{ message(status.health.error) }}</p>
      <p v-if="status.maxio_notice" class="caption muted">{{ status.maxio_notice }}</p>
    </section>
  </div>

  <form v-if="status" v-show="destination === 'limits'" id="storage-limits" class="storage-page storage-policy" @submit.prevent="save">
    <section class="storage-section" aria-labelledby="upload-limits">
      <h2 id="upload-limits" class="setting__group-title">Upload limits</h2>
      <p class="caption muted">Lowering a quota doesn’t delete files; new publications must fit under the new limit. The reserve protects free disk space.</p>
      <div class="storage-fields">
        <label v-for="field in quotaFields" :key="field.key" class="settings-field-row" :for="`storage-${field.key}`">
          <span>{{ field.label }} <small class="muted">({{ field.unit }})</small></span>
          <input :id="`storage-${field.key}`" v-model.number="draft[field.key]" class="field" type="number" :min="field.min" :max="field.max" :step="field.step || 1" required :disabled="!!busy" />
        </label>
      </div>
      <SettingsDisclosure title="Protocol limits">
        <p class="caption muted">Up to 1 GiB per file, 2 GiB per publication, 8 files per snapshot, 50 outputs per chat and 64 revision numbers per output. Deleted revision numbers are never reused.</p>
      </SettingsDisclosure>
    </section>

    <section id="storage-retention" class="storage-section" aria-labelledby="storage-retention-title">
      <h2 id="storage-retention-title" class="setting__group-title">Automatic retention</h2>
      <p class="caption muted">Age is measured from publication. Turning cleanup off stops future deletions; it doesn’t restore revisions.</p>
      <label class="storage-check caption"><input v-model="retentionEnabled" type="checkbox" :disabled="!!busy" /> Enable automatic permanent cleanup</label>
      <div v-if="retentionEnabled">
        <label class="settings-field-row" for="storage-retention-days">
          <span>Remove revisions older than <small class="muted">(days)</small></span>
          <input id="storage-retention-days" v-model.number="retentionDays" class="field" type="number" min="1" max="36500" step="1" required :disabled="!!busy" />
        </label>
        <label class="storage-check caption"><input v-model="keepLatest" type="checkbox" :disabled="!!busy" /> Keep each output’s current revision</label>
        <p class="storage-callout storage-callout--warning caption">After saving, background maintenance permanently deletes matching revisions. Back up anything you need first.</p>
      </div>
    </section>

    <SettingsSaveBar :dirty="dirty" :saving="busy === 'save'" :status="policyNotice" :error="saveError">
      <template #actions>
        <button type="button" class="btn btn--outline" :disabled="!!busy" @click="discardPolicy">Discard</button>
        <button type="submit" class="btn btn--primary" :disabled="!!busy || !dirty">Save changes</button>
      </template>
    </SettingsSaveBar>
  </form>

  <div v-if="destination === 'outputs'" id="storage-outputs" class="storage-page">
    <form class="storage-filters" @submit.prevent="offset = 0; loadInventory()">
      <div class="storage-search">
        <label class="storage-field caption" for="storage-search">
          Search outputs
          <input id="storage-search" v-model="search" class="field" placeholder="Chat, output title or filename" maxlength="200" />
        </label>
        <button type="submit" class="btn btn--outline">Search</button>
      </div>
      <label class="storage-field caption" for="storage-sort">
        Sort outputs
        <select id="storage-sort" v-model="sort" class="field" @change="offset = 0; loadInventory()">
          <option value="largest">Largest first</option>
          <option value="oldest">Oldest first</option>
          <option value="newest">Newest first</option>
        </select>
      </label>
    </form>
    <div v-if="inventoryError" class="storage-callout storage-callout--error caption" role="alert">
      <span>{{ inventoryError }}</span>
      <button type="button" class="btn btn--sm btn--outline" @click="loadInventory">Retry inventory</button>
    </div>
    <p v-if="inventoryLoading" class="caption muted" role="status">Loading outputs…</p>
    <p v-if="!rows.length && !inventoryLoading && !inventoryError" class="caption muted">No stored outputs match. Try a different search.</p>
    <section v-if="rows.length || selected.length" class="storage-section" aria-label="Output revisions">
      <div class="storage-toolbar">
        <label class="storage-check caption"><input type="checkbox" :checked="allSelected" :indeterminate="someSelected" :disabled="!rows.length || inventoryLoading" @change="selectPage($event.target.checked)" /> Select this page</label>
        <div class="storage-actions" v-if="selected.length">
          <button type="button" class="btn btn--sm btn--outline" :disabled="!!busy" @click="preview({ revisions: selected.map(revisionSelection) })">Delete selected revisions ({{ selected.length }})</button>
          <button type="button" class="btn btn--sm" @click="selected = []">Clear selection</button>
        </div>
      </div>
      <article v-for="row in rows" :key="revisionKey(row)" class="storage-output" :aria-label="`${row.title}, revision ${row.revision}`">
        <label class="storage-check"><input v-model="selected" type="checkbox" :value="revisionKey(row)" :aria-label="`Select ${row.title} revision ${row.revision}`" /></label>
        <div class="storage-output__info">
          <h3>{{ row.title }}</h3>
          <p class="caption muted">Revision {{ row.revision }} ({{ row.is_current ? 'current' : 'historical' }})</p>
          <p class="caption"><RouterLink :to="`/chats/${row.chat_id}`">{{ row.chat_title }}</RouterLink><span class="muted"> · {{ date(row.created_at) }}</span></p>
        </div>
        <div class="storage-output__size"><strong>{{ bytes(row.total_bytes) }}</strong><p class="caption muted">{{ counted(row.file_count, 'file') }} · size includes previews</p></div>
        <SettingsActionsMenu :label="`Actions for ${row.title}`">
          <q-item v-close-popup clickable :disable="!!busy" @click="preview({ output_ids: [row.output_id] })"><q-item-section>Delete whole output</q-item-section></q-item>
        </SettingsActionsMenu>
        <ul v-if="row.files.length" class="storage-files caption muted">
          <li v-for="file in row.files" :key="file.id">{{ file.name }} ({{ bytes(file.size) }})</li>
        </ul>
      </article>
      <div v-if="total" class="storage-toolbar storage-pages">
        <span class="caption muted">{{ offset + 1 }}–{{ Math.min(offset + rows.length, total) }} of {{ total }} revisions</span>
        <div v-if="offset || offset + rows.length < total" class="storage-actions">
          <button type="button" class="btn btn--sm btn--outline" :disabled="!offset || inventoryLoading" @click="offset = Math.max(0, offset - 50); loadInventory()">Previous page</button>
          <button type="button" class="btn btn--sm btn--outline" :disabled="offset + rows.length >= total || inventoryLoading" @click="offset += 50; loadInventory()">Next page</button>
        </div>
      </div>
    </section>
  </div>

  <div v-if="destination === 'maintenance'" class="storage-page">
    <section v-if="status" id="storage-maintenance" class="storage-section" aria-labelledby="storage-migration">
      <h2 id="storage-migration" class="setting__group-title">Legacy migration</h2>
      <p v-if="status.health.error" class="storage-callout storage-callout--error caption" role="alert">{{ message(status.health.error) }}</p>
      <dl class="storage-metrics">
        <div><dt>Legacy files in SQLite</dt><dd>{{ status.usage.legacy_file_count }}</dd></div>
      </dl>
      <p class="caption muted">Migration verifies each copy before releasing the original bytes. Failed copies are kept for retry. Incoming chat attachments are unaffected.</p>
      <div v-if="maintenanceErrors.length" class="storage-callout storage-callout--error caption" role="alert">
        <ul class="storage-failures">
          <li v-for="(failure, index) in maintenanceErrors" :key="index">{{ message(failure) }}</li>
        </ul>
      </div>
      <p v-if="status.policy.retention_days" class="storage-callout storage-callout--warning caption"><span>Retrying also runs the current <RouterLink to="/settings/storage/limits">automatic retention policy</RouterLink>.</span></p>
      <div class="storage-actions storage-section-actions">
        <button type="button" class="btn btn--outline" :disabled="!!busy" @click="maintain">{{ busy === 'maintenance' ? 'Retrying…' : 'Retry migration & cleanup' }}</button>
      </div>
    </section>

    <section class="storage-section" aria-labelledby="storage-age-cleanup">
      <h2 id="storage-age-cleanup" class="setting__group-title">Remove old revisions</h2>
      <p class="caption muted">Preview the revisions and bytes before deleting. This doesn’t change automatic retention.</p>
      <form class="storage-fields" @submit.prevent="preview({ older_than_days: ageDays, keep_latest: ageKeepLatest })">
        <label class="settings-field-row" for="storage-cleanup-days">
          <span>Older than <small class="muted">(days)</small></span>
          <input id="storage-cleanup-days" v-model.number="ageDays" class="field" type="number" min="0" max="36500" step="1" required :disabled="!!busy" />
        </label>
        <label class="storage-check caption"><input v-model="ageKeepLatest" type="checkbox" :disabled="!!busy" /> Keep current revisions</label>
        <div class="storage-actions storage-section-actions">
          <button type="submit" class="btn btn--outline" :disabled="!!busy">{{ busy === 'preview' ? 'Preparing preview…' : 'Preview age cleanup' }}</button>
        </div>
      </form>
    </section>

    <section v-if="status" class="storage-section" aria-labelledby="storage-database">
      <h2 id="storage-database" class="setting__group-title">Database compaction</h2>
      <dl class="storage-metrics">
        <div><dt>SQLite and write-ahead log</dt><dd>{{ bytes(status.database.bytes) }}</dd></div>
        <div><dt>Reusable database space</dt><dd>{{ bytes(status.database.reclaimable_bytes) }}</dd></div>
      </dl>
      <p class="caption muted">Freed pages are normally reclaimed automatically after migration, when no chat turn is running. Manual compaction needs temporary free space and can briefly block metadata writes.</p>
      <div class="storage-actions storage-section-actions">
        <button type="button" class="btn btn--outline" :disabled="!!busy || !status.database.reclaimable_bytes" @click="compact">{{ busy === 'compact' ? 'Reclaiming…' : 'Reclaim database space' }}</button>
      </div>
    </section>
  </div>

  <q-dialog v-model="showPlan" :persistent="busy === 'delete'" aria-labelledby="storage-confirm-title">
    <div class="storage-confirm" role="document" aria-labelledby="storage-confirm-title">
      <h2 id="storage-confirm-title">Review permanent output deletion</h2>
      <template v-if="plan">
        <p><strong>{{ counted(plan.revision_count, 'revision') }}</strong> from {{ counted(plan.output_count, 'output') }} ({{ bytes(plan.bytes) }} retained file data).</p>
        <ul v-if="plan.revisions.length" class="storage-plan-list">
          <li v-for="item in plan.revisions.slice(0, 10)" :key="revisionKey(item)">
            <span>{{ item.title }} <small class="muted">· Revision {{ item.revision }}</small></span><strong>{{ bytes(item.total_bytes) }}</strong>
          </li>
        </ul>
        <p v-if="plan.revision_count > 10" class="caption muted">And {{ plan.revision_count - 10 }} more revisions.</p>
        <p v-if="!plan.revision_count" class="caption muted">No revisions match this selection.</p>
        <p v-if="plan.includes_current" class="storage-callout storage-callout--warning caption">This includes current revisions. The newest retained revision becomes current. If none remain, the output and its reply cards disappear.</p>
        <p class="caption muted">Only the reviewed revisions are deleted. New publications aren’t added to this plan. Quota is released after object deletion succeeds; failed deletions are retried.</p>
        <p v-if="deleteError" class="caption field-hint--bad" role="alert">{{ deleteError }}</p>
        <div class="storage-actions">
          <button type="button" class="btn btn--outline" :disabled="busy === 'delete'" @click="showPlan = false">Cancel</button>
          <button type="button" class="btn btn--primary" :disabled="busy === 'delete' || !plan.revision_count" @click="remove">{{ busy === 'delete' ? 'Deleting…' : 'Permanently delete' }}</button>
        </div>
      </template>
    </div>
  </q-dialog>
</template>

<script setup>
import SettingsActionsMenu from './SettingsActionsMenu.vue'
import { useSettingsDestination } from '../../settings-destination.js'
import SettingsPageHeader from './SettingsPageHeader.vue'
import SettingsSaveBar from './SettingsSaveBar.vue'
import SettingsDisclosure from './SettingsDisclosure.vue'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { guardManagementDrafts } from './destination-pane-drafts.js'
import { api } from '../../api'
import { onLiveEvent } from '../../store'

const destination = useSettingsDestination()
const titles = { overview: 'Storage overview', limits: 'Limits & retention', outputs: 'Stored outputs', maintenance: 'Maintenance' }
const descriptions = {
  overview: 'Check output quota and physical disk space.',
  limits: 'Set upload quotas and automatic retention.',
  outputs: 'Find and manage saved output revisions.',
  maintenance: 'Retry migrations, remove old revisions, or reclaim database space.'
}

const MiB = 1024 * 1024, GiB = 1024 * MiB
const quotaFields = [
  { key: 'global_limit_bytes', label: 'Instance output quota', unit: 'GiB', scale: GiB, min: 0.001, step: 'any' },
  { key: 'chat_limit_bytes', label: 'Per-chat output quota', unit: 'MiB', scale: MiB, min: 0.001, step: 'any' },
  { key: 'max_file_bytes', label: 'Maximum original file size', unit: 'MiB', scale: MiB, min: 0.001, max: 1024, step: 'any' },
  { key: 'max_publication_bytes', label: 'Maximum publication size', unit: 'MiB', scale: MiB, min: 0.001, max: 2048, step: 'any' },
  { key: 'minimum_free_bytes', label: 'Minimum free filesystem reserve', unit: 'MiB', scale: MiB, min: 0, step: 'any' }
]
const status = ref(null), loading = ref(true), busy = ref(''), error = ref(''), operationError = ref(''), notice = ref('')
const draft = ref({}), retentionEnabled = ref(false), retentionDays = ref(30), keepLatest = ref(true)
const baseline = ref('')
const draftSnapshot = () => JSON.stringify({ draft: draft.value, enabled: retentionEnabled.value, days: retentionDays.value, keepLatest: keepLatest.value })
const dirty = computed(() => Boolean(baseline.value && baseline.value !== draftSnapshot()))
const saveError = ref(''), policyNotice = ref('')
watch(dirty, value => { if (value) policyNotice.value = '' })
guardManagementDrafts(dirty, '/settings/storage', busy)
const rows = ref([]), total = ref(0), offset = ref(0), sort = ref('largest'), search = ref(''), selected = ref([])
const inventoryLoading = ref(false), inventoryError = ref(''), ageDays = ref(30), ageKeepLatest = ref(true)
const plan = ref(null), showPlan = ref(false), deleteError = ref(''), cleanupErrors = ref([])
let disposed = false, controller, generation = 0, statusGeneration = 0, timer, unsubscribe
const revisionKey = item => `${item.output_id}:${item.revision}`
const revisionSelection = value => { const [output_id, revision] = value.split(':'); return { output_id, revision: Number(revision) } }
const allSelected = computed(() => rows.value.length > 0 && rows.value.every(row => selected.value.includes(revisionKey(row))))
const someSelected = computed(() => !allSelected.value && rows.value.some(row => selected.value.includes(revisionKey(row))))
const maintenanceErrors = computed(() => [...(status.value?.maintenance.errors || []), ...cleanupErrors.value])
const needsMaintenance = computed(() => status.value?.health.error || maintenanceErrors.value.length)
const counted = (count, noun) => `${count} ${noun}${count === 1 ? '' : 's'}`
const message = failure => typeof failure === 'string' ? failure : failure?.message || failure?.code || 'Storage operation failed'
function bytes (value = 0) { if (!value) return '0 B'; const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']; const i = Math.min(4, Math.floor(Math.log(value) / Math.log(1024))); return `${(value / 1024 ** i).toLocaleString(undefined, { maximumFractionDigits: 2 })} ${units[i]}` }
const date = value => new Date(value * 1000).toLocaleString()
function syncDraft () {
  for (const field of quotaFields) draft.value[field.key] = status.value.policy[field.key] / field.scale
  retentionEnabled.value = status.value.policy.retention_days > 0
  retentionDays.value = status.value.policy.retention_days || 30
  keepLatest.value = status.value.policy.retention_keep_latest
  baseline.value = draftSnapshot()
}
async function loadStatus () {
  const current = ++statusGeneration
  try {
    const data = await api.outputStorage()
    if (!data?.policy || !data.usage || !data.health || !data.maintenance || !data.database || !Array.isArray(data.filesystems)) throw new Error('Storage status is unavailable.')
    if (!disposed && current === statusGeneration) {
      const keepDraft = dirty.value || busy.value === 'save'
      status.value = data
      if (!keepDraft) syncDraft()
      error.value = ''
    }
  }
  catch (failure) { if (!disposed && current === statusGeneration) error.value = failure.message }
}
async function loadInventory () {
  controller?.abort(); controller = new AbortController(); const current = ++generation
  inventoryError.value = ''
  inventoryLoading.value = true
  try {
    const data = await api.storedOutputs({ offset: offset.value, limit: 50, sort: sort.value, query: search.value }, controller.signal)
    if (!disposed && current === generation) { rows.value = data.outputs; total.value = data.total; inventoryError.value = '' }
  } catch (failure) { if (!disposed && current === generation && failure.name !== 'AbortError') inventoryError.value = failure.message }
  finally { if (!disposed && current === generation) inventoryLoading.value = false }
}
async function load () { loading.value = true; await Promise.all([loadStatus(), ...(destination.value === 'outputs' ? [loadInventory()] : [])]); if (!disposed) loading.value = false }
watch(destination, value => {
  operationError.value = ''
  if (value === 'outputs') loadInventory()
})
function discardPolicy () {
  if (busy.value || !status.value) return
  syncDraft(); saveError.value = ''; policyNotice.value = 'Draft discarded.'
}
function selectPage (checked) { const keys = rows.value.map(revisionKey); selected.value = checked ? [...new Set([...selected.value, ...keys])] : selected.value.filter(key => !keys.includes(key)) }
async function save () {
  if (busy.value || !dirty.value) return
  busy.value = 'save'; saveError.value = ''; policyNotice.value = ''
  try {
    const changes = Object.fromEntries(quotaFields.map(field => [field.key, Math.round(draft.value[field.key] * field.scale)]))
    const result = await api.saveOutputStorage({ ...changes, retention_days: retentionEnabled.value ? retentionDays.value : 0, retention_keep_latest: keepLatest.value })
    if (disposed) return
    statusGeneration++ // Invalidate any pre-save usage response carrying the old policy.
    status.value = { ...status.value, policy: result.policy }
    syncDraft()
    policyNotice.value = 'Storage settings saved.'
    await loadStatus()
  } catch (failure) { saveError.value = failure.message }
  finally { busy.value = '' }
}
async function preview (selector) {
  if (busy.value) return
  busy.value = 'preview'; operationError.value = ''; deleteError.value = ''; notice.value = ''
  try { const data = await api.previewOutputCleanup(selector); if (!disposed) { plan.value = data; showPlan.value = true } }
  catch (failure) { operationError.value = failure.message }
  finally { busy.value = '' }
}
async function remove () {
  busy.value = 'delete'; deleteError.value = ''
  try {
    const result = await api.deleteStoredOutputs(plan.value.plan_id)
    cleanupErrors.value = result.collection.errors
    showPlan.value = false; selected.value = []; offset.value = 0
    notice.value = `Removed ${counted(result.deleted_revisions, 'revision')}. ${bytes(result.collection.reclaimed_bytes)} reclaimed now.${result.collection.errors.length ? ' Object deletion is pending and will retry; see Maintenance for errors.' : ''}`
    await load()
  } catch (failure) { deleteError.value = failure.message }
  finally { busy.value = '' }
}
async function maintain () {
  busy.value = 'maintenance'; operationError.value = ''; notice.value = ''
  try { const result = await api.maintainOutputStorage(); cleanupErrors.value = []; notice.value = `Maintenance finished: ${counted(result.migrated_files, 'file')} migrated; ${counted(result.deleted_revisions, 'revision')} removed by retention.${result.errors.length ? ' Some operations still need attention.' : ''}`; await load() }
  catch (failure) { operationError.value = failure.message }
  finally { busy.value = '' }
}
async function compact () {
  busy.value = 'compact'; operationError.value = ''; notice.value = ''
  try { await api.compactOutputDatabase(); notice.value = 'Database compaction completed.'; await loadStatus() }
  catch (failure) { operationError.value = failure.message }
  finally { busy.value = '' }
}
onMounted(() => {
  load()
  unsubscribe = onLiveEvent(event => { if (event.kind?.startsWith('chat.output.') || event.kind === 'settings.changed') { clearTimeout(timer); timer = setTimeout(load, 250) } })
})
onUnmounted(() => { disposed = true; controller?.abort(); clearTimeout(timer); unsubscribe?.() })
</script>

<style scoped>
.storage-page { display: grid; min-width: 0; gap: var(--space-5); overflow-wrap: anywhere; }
.storage-page :where(p) { margin: 0; }
.storage-policy { display: block; }
.storage-policy .storage-section + .storage-section { margin-top: var(--space-5); }
.storage-section { min-width: 0; }
.storage-section + .storage-section { border-top: 1px solid var(--border); padding-top: var(--space-4); }
.storage-section > h2 { margin: 0 0 var(--space-2); }
.storage-section > p, .storage-confirm > p { line-height: 1.65; }
.storage-quota { font-size: .9375rem; }
.storage-quota strong { font-size: 1.125rem; font-variant-numeric: tabular-nums; }
.storage-progress { display: block; width: 100%; height: 8px; margin-block: var(--space-2); appearance: none; overflow: hidden; border: 0; border-radius: 1rem; background: var(--border); }
.storage-progress::-webkit-progress-bar { background: var(--border); }
.storage-progress::-webkit-progress-value { background: var(--accent); }
.storage-progress::-moz-progress-bar { background: var(--accent); }
.storage-section .storage-usage-count, .storage-usage-details { margin-top: var(--space-2); }
.storage-usage-details .storage-metrics { margin-top: 0; }
.storage-metrics { margin: var(--space-3) 0; }
.storage-metrics > div { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 40%); align-items: baseline; gap: var(--space-2); padding-block: var(--space-2); border-bottom: 1px solid var(--border); font-size: .8125rem; }
.storage-metrics dt { color: var(--text-muted); }
.storage-metrics dd { margin: 0; text-align: end; font-weight: 600; font-variant-numeric: tabular-nums; }
.storage-disk { display: grid; gap: var(--space-1); padding-block: var(--space-3); border-bottom: 1px solid var(--border); font-size: .8125rem; }
.storage-disk h3, .storage-output h3 { margin: 0; font-size: .875rem; font-weight: 650; }
.storage-page a, .storage-callout a { color: var(--accent); text-underline-offset: .15em; }
.storage-callout { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); margin: 0 0 var(--space-3); padding: var(--space-2) var(--space-3); background: var(--surface-hover); border-radius: var(--radius-sm); line-height: 1.65; overflow-wrap: anywhere; }
.storage-page .storage-callout, .storage-confirm .storage-callout { margin: var(--space-2) 0 0; }
.storage-callout--warning { background: var(--warning-soft); }
.storage-callout--error { color: var(--danger); }
.storage-failures { margin: 0; padding: 0; list-style: none; }
.storage-failures li + li { margin-top: var(--space-1); }
.storage-fields { margin-block: var(--space-3); }
.storage-section-actions { margin-top: var(--space-3); }
.storage-actions, .storage-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); }
.storage-toolbar { justify-content: space-between; }
.storage-check { display: flex; align-items: center; gap: var(--space-2); min-height: 44px; }
.storage-check input { flex: none; margin: 0; width: 1rem; height: 1rem; accent-color: var(--accent); }
.storage-filters { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: end; gap: var(--space-3); }
.storage-search { display: flex; align-items: end; gap: var(--space-2); min-width: 0; }
.storage-search > label { flex: 1; }
.storage-field { display: grid; gap: var(--space-1); min-width: 0; }
.storage-field .field { width: 100%; min-width: 0; }
.storage-filters .btn, .storage-filters .field { min-height: 44px; }
.storage-output { display: grid; grid-template-columns: auto minmax(0, 1fr) minmax(0, auto) auto; align-items: start; gap: var(--space-2) var(--space-3); padding-block: var(--space-3); border-top: 1px solid var(--border); }
.storage-output > .storage-check { align-items: start; justify-content: center; min-width: 24px; min-height: 24px; padding-block: var(--space-1); }
.storage-output__size { text-align: end; font-size: .875rem; }
.storage-files { grid-column: 2 / -1; display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-3); margin: 0; padding: 0; list-style: none; }
.storage-pages { border-top: 1px solid var(--border); padding-top: var(--space-3); }
.storage-confirm { width: min(100%, 34rem); padding: var(--space-4); background: var(--surface-panel); color: var(--text); border-radius: var(--radius-md); overflow-wrap: anywhere; }
.storage-confirm h2 { margin: 0 0 var(--space-3); font-size: 1.125rem; line-height: 1.35; }
.storage-plan-list { max-height: 12rem; overflow: auto; margin: var(--space-3) 0; padding: 0; list-style: none; font-size: .8125rem; }
.storage-plan-list li { display: flex; justify-content: space-between; gap: var(--space-2); padding: var(--space-2) 0; border-top: 1px solid var(--border); }
.storage-plan-list li > strong { flex: none; }
.storage-confirm .storage-actions { justify-content: flex-end; margin-top: var(--space-3); }
@container settings-content (width < 32rem) {
  .storage-filters { grid-template-columns: minmax(0, 1fr); }
  .storage-search { display: grid; }
  .storage-search > button { justify-self: start; }
  .storage-output { grid-template-columns: auto minmax(0, 1fr) auto; column-gap: var(--space-2); }
  .storage-output__size { grid-column: 2; grid-row: 2; text-align: start; }
  .storage-output > :deep(.settings-actions-trigger) { grid-column: 3; grid-row: 1; }
}
</style>
