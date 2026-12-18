<template>
  <section ref="explorer" class="workspace-explorer" :class="{ 'workspace-explorer--file': compact && file }"
    aria-label="Output explorer" @keydown.esc="onEscape">
    <header v-show="!compact || !file" class="explorer-head">
      <button ref="galleryBack" type="button" class="btn explorer-back" @click="$emit('back')">
        <span class="material-icons" aria-hidden="true">arrow_back</span>All outputs
      </button>
      <div class="explorer-head__main">
        <div>
          <h2>{{ title }}</h2>
          <p v-if="compact && output?.summary" class="explorer-summary">{{ output.summary }}</p>
        </div>
        <slot name="revisions" />
      </div>
    </header>

    <div v-if="output?.files.length" class="explorer-body">
      <div v-show="!compact || !file" class="explorer-files scroll-y">
        <div class="explorer-files__title">
          <h3>Files</h3><span>{{ output.files.length }}</span>
          <button v-if="compact && transfer && !file" type="button" class="btn btn--sm btn--outline explorer-files__transfer"
            @click="openFile(transfer.file.id)">
            <span class="material-icons" aria-hidden="true">{{ notice.icon }}</span>Download status
          </button>
        </div>
        <ul class="explorer-list" aria-label="Files">
          <li v-for="entry in files" :key="entry.file.id">
            <button type="button" class="explorer-row" :aria-current="file?.id === entry.file.id ? 'true' : undefined"
              :ref="el => setRow(entry.file.id, el)" @click="openFile(entry.file.id)">
              <span class="explorer-row__icon material-icons" :data-kind="entry.kind" :data-role="entry.file.role" aria-hidden="true">{{ entry.icon }}</span>
              <span class="explorer-row__text"><strong>{{ entry.file.name }}</strong><small>{{ entry.label }} · {{ entry.size }}</small></span>
              <span v-if="compact" class="explorer-row__arrow material-icons" aria-hidden="true">chevron_right</span>
            </button>
          </li>
        </ul>
        <div v-if="output.summary || output.source_app" class="explorer-about">
          <template v-if="!compact && output.summary">
            <h4>About this output</h4>
            <p class="explorer-summary">{{ output.summary }}</p>
          </template>
          <p v-if="output.source_app" class="caption dim">Published from {{ output.source_app }}</p>
        </div>
      </div>

      <section v-if="file" class="explorer-viewer" aria-label="File viewer">
        <div v-if="compact" class="explorer-viewer__back">
          <button ref="filesBack" class="btn explorer-back" type="button" @click="closeFile">
            <span class="material-icons" aria-hidden="true">arrow_back</span><span>{{ title }}</span>
          </button>
        </div>
        <div class="explorer-viewer__title">
          <h3>{{ file.name }}</h3>
          <p class="caption dim">{{ details.label }} · {{ details.size }}<template v-if="dimensions"> · {{ dimensions }}</template></p>
        </div>
        <div class="explorer-viewer__actions" role="group" aria-label="File actions">
          <button type="button" class="btn btn--outline explorer-fullscreen" aria-label="Full screen" title="Full screen"
            :disabled="!previewReady" @click="openFullScreen($event.currentTarget)">
            <span class="material-icons" aria-hidden="true">fullscreen</span>
          </button>
          <button type="button" class="btn btn--outline explorer-more" aria-label="File actions" title="File actions">
            <span class="material-icons" aria-hidden="true">more_horiz</span>
            <q-menu anchor="bottom right" self="top right" class="pick-menu" v-model="menuOpen">
              <q-list><q-item clickable v-close-popup @click="copyName"><q-item-section>Copy filename</q-item-section></q-item></q-list>
            </q-menu>
          </button>
          <button type="button" class="btn explorer-download" :class="{ 'explorer-download--secondary': busy }"
            :aria-label="actionLabel + (busy ? '' : ' ' + file.name)" :disabled="transfer?.phase === 'destination'"
            @click="busy ? cancel() : download(file)">
            <span class="material-icons" aria-hidden="true">{{ actionIcon }}</span>{{ actionLabel }}
          </button>
        </div>
        <div class="explorer-viewer__preview">
          <Teleport :to="fullScreenHost || 'body'" :disabled="!fullScreenHost">
            <WorkspaceFileViewer ref="preview" :key="JSON.stringify([output.revision, file.id])" :chat-id="chatId" :output="output" :file="file"
              :compact="compact" :presenting="fullScreen" @ready="previewReady = $event" @dimensions="dimensions = $event"
              @present="openFullScreen()" />
          </Teleport>
        </div>
        <div v-if="transfer" class="explorer-feedback" :data-phase="transfer.phase">
          <div class="explorer-feedback__message" :role="transfer.phase === 'failed' ? 'alert' : 'status'">
            <span class="material-icons" aria-hidden="true">{{ notice.icon }}</span>
            <div><strong>{{ notice.title }}</strong><p>{{ notice.detail }}</p></div>
          </div>
          <button v-if="transfer.phase === 'failed' && transfer.file.id !== file.id" type="button" class="btn btn--sm btn--outline"
            @click="download(transfer.file)">Retry</button>
          <button v-if="!busy" type="button" class="btn btn--icon" aria-label="Dismiss download status" @click="dismiss">
            <span class="material-icons" aria-hidden="true">close</span>
          </button>
        </div>
        <span class="sr-only" role="status" v-if="copyStatus">{{ copyStatus }}</span>
      </section>
    </div>
    <p v-else-if="loading" class="explorer-empty" role="status">Loading revision…</p>
    <p v-else-if="output" class="explorer-empty">No files in this revision.</p>

    <q-dialog v-model="fullScreen" maximized square no-refocus aria-label="Full-screen file preview" @hide="restoreFullscreenFocus">
      <div class="explorer-fullscreen-view" @keydown="preview?.keys($event)">
        <header><strong>{{ file?.name }}</strong><button type="button" class="btn btn--outline" data-autofocus @click="fullScreen = false">
          <span class="material-icons" aria-hidden="true">fullscreen_exit</span>Exit full screen
        </button></header>
        <div v-if="fullScreen" ref="fullScreenHost" class="explorer-fullscreen-view__preview" />
      </div>
    </q-dialog>
  </section>
</template>

<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, toRef, watch } from 'vue'
import { copyText } from '../clipboard'
import { defaultWorkspaceFile, workspaceFileDetails } from '../workspace-file'
import { useWorkspaceDownload } from '../use-workspace-download'
import WorkspaceFileViewer from './WorkspaceFileViewer.vue'

const props = defineProps({ chatId: { type: String, required: true }, title: { type: String, required: true }, output: Object, loading: Boolean })
const emit = defineEmits(['back'])
const viewport = window.matchMedia('(max-width: 900px)')
const compact = ref(viewport.matches)
const explorer = ref(null), galleryBack = ref(null), filesBack = ref(null), selectedFile = ref('')
const files = computed(() => (props.output?.files || []).map(file => ({ file, ...workspaceFileDetails(file) })))
const file = computed(() => props.output?.files.find(file => file.id === selectedFile.value) ||
  (!compact.value && props.output ? defaultWorkspaceFile(props.output.files) : undefined))
const details = computed(() => file.value ? workspaceFileDetails(file.value) : null)
const fullScreen = ref(false), fullScreenHost = ref(null), previewReady = ref(false), dimensions = ref('')
const menuOpen = ref(false), copyStatus = ref(''), preview = ref(null)
const rows = new Map()
let fullscreenTrigger, fileListScroll = 0
const { transfer, busy, download, cancel, dismiss } = useWorkspaceDownload(() => props.chatId, toRef(props, 'output'))
const retrying = computed(() => transfer.value?.phase === 'failed' && transfer.value.file.id === file.value?.id)
const actionLabel = computed(() => busy.value ? transfer.value.phase === 'destination' ? 'Waiting for device…' : 'Cancel download' : retrying.value ? 'Retry download' : 'Download')
const actionIcon = computed(() => busy.value ? transfer.value.phase === 'destination' ? 'more_horiz' : 'close' : retrying.value ? 'refresh' : 'download')
const notice = computed(() => {
  const { phase, file, detail } = transfer.value
  switch (phase) {
    case 'fetching': return { icon: 'download', title: 'Downloading…', detail: `${file.name} · ${workspaceFileDetails(file).size}` }
    case 'preparing': return { icon: 'download', title: 'Preparing download…', detail: file.name }
    case 'destination': return { icon: 'folder_open', title: 'Waiting for your device…', detail: `Choose what to do with ${file.name} on your device.` }
    case 'saved': return { icon: 'check_circle', title: `Saved ${file.name}`, detail: 'The file was saved to your selected location.' }
    case 'shared': return { icon: 'ios_share', title: 'Sent to your device', detail: `${file.name} · Check the destination you selected.` }
    case 'handoff': return window.denkzeugDesktop || window.nautionetteDesktop
      ? { icon: 'check_circle', title: 'Download requested', detail: `${file.name} · Check your downloads.` }
      : { icon: 'check_circle', title: 'Sent to your browser', detail: `${file.name} · Check your browser’s downloads.` }
    case 'cancelled': return { icon: 'info', title: 'Download cancelled', detail: `${file.name} was not saved.` }
    case 'failed': return { icon: 'error_outline', title: 'Could not download file', detail: `${file.name} · ${detail}` }
    default: return null
  }
})

function setRow (id, element) {
  if (element) rows.set(id, element)
  else rows.delete(id)
}
function changeWidth (event) {
  const restore = compact.value === false && event.matches && !selectedFile.value && file.value &&
    document.activeElement?.closest('.explorer-viewer')
  compact.value = event.matches
  if (restore) nextTick(() => galleryBack.value?.focus({ preventScroll: true }))
}
async function openFile (id) {
  if (compact.value) fileListScroll = explorer.value?.scrollTop || 0
  selectedFile.value = id
  if (!compact.value) return
  await nextTick()
  filesBack.value?.focus({ preventScroll: true })
}
async function closeFile () {
  const id = selectedFile.value
  selectedFile.value = ''
  await nextTick()
  if (explorer.value) explorer.value.scrollTop = fileListScroll
  const target = rows.get(id) || galleryBack.value
  target?.focus({ preventScroll: true })
}
function onEscape (event) {
  if (event.defaultPrevented || fullScreen.value || menuOpen.value || event.target.matches?.('select, input')) return
  event.stopPropagation()
  if (compact.value && file.value) closeFile()
  else emit('back')
}
function openFullScreen (trigger = document.activeElement) {
  fullscreenTrigger = trigger
  fullScreen.value = true
}
function restoreFullscreenFocus () {
  if (fullscreenTrigger?.getClientRects().length) fullscreenTrigger.focus({ preventScroll: true })
  fullscreenTrigger = null
}
async function copyName () {
  const name = file.value?.name
  copyStatus.value = ''
  try { await copyText(name); copyStatus.value = `Copied ${name}.` }
  catch { copyStatus.value = 'Could not copy filename.' }
}
watch(() => props.output, async (current, previous) => {
  if (current?.revision === previous?.revision) return
  const wasFocused = fullScreen.value || document.activeElement?.closest('.explorer-viewer')
  const previousFile = previous?.files.find(file => file.id === selectedFile.value)
  selectedFile.value = ''
  if (compact.value && previousFile && current) {
    // When the latest revision arrives live, keep reading the equivalent file if unambiguous.
    const matches = current.files.filter(file => file.name === previousFile.name && file.role === previousFile.role)
    if (matches.length === 1) selectedFile.value = matches[0].id
  }
  fullScreen.value = false
  if (compact.value && previousFile) {
    await nextTick()
    if (!selectedFile.value && explorer.value) explorer.value.scrollTop = fileListScroll
    if (wasFocused && (!selectedFile.value || document.activeElement === document.body)) {
      (selectedFile.value ? filesBack.value : galleryBack.value)?.focus({ preventScroll: true })
    }
  }
})
watch([() => file.value?.id, () => props.output?.revision], () => {
  previewReady.value = false
  dimensions.value = ''
  copyStatus.value = ''
  fullScreen.value = false
})
onMounted(() => { viewport.addEventListener('change', changeWidth); galleryBack.value?.focus({ preventScroll: true }) })
onUnmounted(() => viewport.removeEventListener('change', changeWidth))
</script>

<style scoped>
.workspace-explorer { display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; overflow: hidden; background: var(--surface-panel); --explorer-gutter: clamp(16px, 2.2vw, 36px); }
.explorer-head { flex: none; padding: 8px var(--explorer-gutter) 18px; border-bottom: 1px solid var(--border); background: var(--surface-app); }
.explorer-back { justify-content: flex-start; min-height: 44px; margin-inline-start: -8px; padding-inline: 8px; max-width: calc(100% + 8px); color: var(--accent); font-size: .75rem; font-weight: 600; }
.explorer-back > span:not(.material-icons) { overflow: hidden; text-overflow: ellipsis; }
.explorer-back .material-icons { flex: none; font-size: 20px; }
.explorer-head__main { display: flex; justify-content: space-between; align-items: flex-end; gap: 8px 20px; flex-wrap: wrap; }
.explorer-head h2 { margin: 4px 0 0; font-size: clamp(1.25rem, 3vw, 1.65rem); font-weight: 650; line-height: 1.2; letter-spacing: -.035em; overflow-wrap: anywhere; }
.explorer-body { flex: 1; min-height: 0; display: grid; grid-template-columns: minmax(0, clamp(240px, 22%, 320px)) minmax(0, 1fr); }
.explorer-files { min-width: 0; min-height: 0; padding: 22px 18px 22px; background: var(--surface-app); border-inline-end: 1px solid var(--border); }
.explorer-files__title { display: flex; align-items: center; gap: 8px; margin: 0 8px 16px; }
.explorer-files__title h3 { margin: 0; font-size: 1rem; letter-spacing: -.02em; }
.explorer-files__title > span { min-width: 22px; border-radius: var(--radius-xs); padding: 2px 6px; background: var(--accent-soft); color: var(--accent); text-align: center; font-size: .65rem; font-variant-numeric: tabular-nums; }
.explorer-files__transfer { min-height: 44px; margin-inline-start: auto; }
.explorer-list { list-style: none; padding: 0; margin: 0; }
.explorer-list li + li { border-top: 1px solid var(--border); }
.explorer-row { display: flex; width: 100%; align-items: center; gap: 10px; min-height: 64px; padding: 9px; border: 1px solid transparent; border-radius: var(--radius-sm); background: transparent; color: var(--text); font: inherit; text-align: start; cursor: pointer; }
.explorer-row[aria-current] { border-color: color-mix(in srgb, var(--accent) 26%, transparent); background: var(--accent-soft); }
.explorer-row:hover:not([aria-current]) { background: var(--surface-hover); }
.explorer-row:focus-visible { outline-offset: -2px; }
.explorer-row__icon { display: grid; flex: none; place-items: center; width: 38px; height: 38px; font-size: 20px; border-radius: var(--radius-sm); color: var(--accent); background: var(--accent-soft); }
.explorer-row__icon[data-kind='pdf'] { color: var(--danger); background: var(--danger-soft); }
.explorer-row__icon[data-kind='image'] { color: var(--success); background: var(--success-soft); }
.explorer-row__icon[data-role='source'], .explorer-row__icon[data-kind='slides'] { color: var(--session-color); background: color-mix(in srgb, var(--session-color) 12%, transparent); }
.explorer-row__text { display: grid; gap: 3px; flex: 1; min-width: 0; overflow-wrap: anywhere; }
.explorer-row__text strong { font-size: max(.72rem, 14px); font-weight: 600; line-height: 1.3; }
.explorer-row__text small { font-size: max(.625rem, 12px); color: var(--text-muted); }
.explorer-row__arrow { color: var(--text-muted); font-size: 20px; }
.explorer-about { margin: 24px 8px 0; padding-block-start: 16px; border-top: 1px solid var(--border); }
.explorer-about h4 { margin: 0 0 6px; font-size: .75rem; }
.explorer-summary { font-size: .75rem; color: var(--text-muted); white-space: pre-wrap; overflow-wrap: anywhere; max-width: 64ch; margin: 6px 0; }
.explorer-about .caption { margin: 12px 0 0; }
.explorer-empty { margin-inline: var(--explorer-gutter); color: var(--text-muted); }
.explorer-viewer { min-width: 0; min-height: 0; overflow: auto; display: grid; gap: 12px 16px; align-items: center; padding: 16px var(--explorer-gutter) max(16px, env(safe-area-inset-bottom)); grid-template-columns: minmax(0, 1fr) auto; grid-template-rows: auto minmax(140px, 1fr) auto; grid-template-areas: 'title actions' 'preview preview' 'feedback feedback'; }
.explorer-viewer__title { grid-area: title; min-width: 0; }
.explorer-viewer__title h3 { margin: 0 0 4px; font-size: 1rem; font-weight: 650; letter-spacing: -.02em; line-height: 1.3; overflow-wrap: anywhere; }
.explorer-viewer__title p { margin: 0; }
.explorer-viewer__actions { grid-area: actions; display: flex; align-items: center; gap: 8px; }
.explorer-viewer__actions .btn { min-height: 44px; }
.explorer-viewer__actions .btn--outline:not(.explorer-download) { padding: 0; width: 44px; }
.explorer-viewer__preview { grid-area: preview; min-width: 0; min-height: 0; align-self: stretch; }
.explorer-download { background: var(--accent); color: var(--accent-text); font-weight: 600; }
.explorer-download:not(:disabled):hover { background: var(--accent-hover); }
.explorer-download--secondary, .explorer-download--secondary:not(:disabled):hover { background: var(--surface-panel); color: var(--text); border-color: var(--border-strong); }
.explorer-download--secondary:not(:disabled):hover { background: var(--surface-hover); }
.explorer-feedback { grid-area: feedback; display: flex; align-items: center; padding: 4px 5px 4px 12px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--accent-soft); color: var(--text); }
.explorer-feedback[data-phase='failed'] { background: var(--danger-soft); }
.explorer-feedback:is([data-phase='saved'], [data-phase='handoff'], [data-phase='shared']) { background: var(--success-soft); }
.explorer-feedback__message { min-width: 0; flex: 1; display: flex; align-items: center; gap: 10px; padding-block: 4px; font-size: .7rem; }
.explorer-feedback__message .material-icons { font-size: 20px; color: var(--accent); }
.explorer-feedback[data-phase='failed'] .explorer-feedback__message .material-icons { color: var(--danger); }
.explorer-feedback:is([data-phase='saved'], [data-phase='handoff'], [data-phase='shared']) .explorer-feedback__message .material-icons { color: var(--success); }
.explorer-feedback__message p { margin: 2px 0 0; color: var(--text-muted); font-size: max(.625rem, 12px); overflow-wrap: anywhere; }
.explorer-feedback .btn { min-height: 44px; flex: none; }
.explorer-fullscreen-view { display: flex; flex-direction: column; background: var(--surface-panel); color: var(--text); }
.explorer-fullscreen-view header { display: flex; align-items: center; gap: 12px; justify-content: space-between; padding: max(8px, env(safe-area-inset-top)) max(12px, env(safe-area-inset-right)) 8px max(12px, env(safe-area-inset-left)); }
.explorer-fullscreen-view header strong { font-size: .8rem; overflow-wrap: anywhere; }
.explorer-fullscreen-view header button { min-height: 44px; }
.explorer-fullscreen-view__preview { flex: 1; min-height: 0; padding: 0 max(8px, env(safe-area-inset-right)) max(8px, env(safe-area-inset-bottom)) max(8px, env(safe-area-inset-left)); }

@media (max-width: 900px) {
  .workspace-explorer { --explorer-gutter: 16px; padding-inline: env(safe-area-inset-left) env(safe-area-inset-right); }
  .workspace-explorer:not(.workspace-explorer--file) { display: block; overflow: auto; background: var(--surface-app); }
  .explorer-head { padding-top: max(8px, env(safe-area-inset-top)); background: var(--surface-panel); }
  .explorer-head__main { display: grid; gap: 12px; padding-top: 10px; }
  .explorer-body { display: block; }
  .workspace-explorer--file .explorer-body { display: flex; }
  .explorer-files { border: 0; overflow: visible; }
  .explorer-files__title { min-height: 44px; margin: 0 0 10px 4px; }
  .explorer-list { border: 1px solid var(--border); background: var(--surface-panel); padding: 4px 6px; border-radius: var(--radius-md); }
  .explorer-list li + li { margin-inline: 4px; }
  .explorer-row { min-height: 68px; }
  .explorer-row__text strong { font-size: max(.75rem, 16px); }
  .explorer-about { border: 0; padding: 0; }
  .explorer-viewer { flex: 1; grid-template-columns: minmax(0, 1fr) 44px; grid-template-rows: auto auto minmax(100px, 1fr) auto auto; grid-template-areas: 'back back' 'title title' 'preview preview' 'feedback feedback' 'actions actions'; gap: 9px; padding: 0 12px max(10px, env(safe-area-inset-bottom)); }
  .explorer-viewer__back { grid-area: back; min-width: 0; padding-top: max(5px, env(safe-area-inset-top)); border-bottom: 1px solid var(--border); }
  .explorer-viewer__back .btn { max-width: calc(100% - 44px); padding-inline-end: 12px; }
  .explorer-viewer__title { padding: 6px 3px 4px; }
  .explorer-viewer__actions { display: contents; }
  .explorer-viewer__actions .btn { min-height: 48px; }
  .explorer-more { grid-column: 2; grid-row: 1; align-self: end; margin-block-end: 2px; min-height: 44px !important; }
  .explorer-download, .explorer-fullscreen { grid-row: 5; position: sticky; bottom: 0; box-shadow: 0 5px var(--surface-panel); }
  .explorer-download { grid-column: 1; }
  .explorer-fullscreen { grid-column: 2; background: var(--surface-panel); }
  .explorer-feedback { position: sticky; bottom: 57px; background: color-mix(in srgb, var(--accent) 8%, var(--surface-panel)); }
  .explorer-feedback[data-phase='failed'] { background: color-mix(in srgb, var(--danger) 9%, var(--surface-panel)); }
  .explorer-feedback:is([data-phase='saved'], [data-phase='handoff'], [data-phase='shared']) { background: color-mix(in srgb, var(--success) 9%, var(--surface-panel)); }
}
</style>
