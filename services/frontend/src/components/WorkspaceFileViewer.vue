<template>
  <div class="workspace-preview" :class="{ 'workspace-preview--present': presenting }" @keydown="keys">
    <div class="workspace-preview__stage" :aria-busy="loading">
      <div v-if="unsupported || error || loading" class="workspace-preview__message">
        <template v-if="unsupported">
          <span class="material-icons" aria-hidden="true">insert_drive_file</span>
          <h4>No preview available</h4>
          <p>{{ unsupportedMessage }}</p>
        </template>
        <template v-else-if="error">
          <span class="material-icons" aria-hidden="true">error_outline</span>
          <h4>Preview unavailable</h4>
          <p role="alert">{{ error }}</p>
          <button type="button" class="btn btn--sm btn--outline" @click="load">Retry preview</button>
        </template>
        <p v-else role="status">Loading preview…</p>
      </div>
      <WorkspacePdf v-else-if="pdf" :bytes="pdf" :compact="compact" @ready="pdfReady = $event" />
      <iframe v-else-if="viewer.kind === 'html' && mode !== 'source'" :srcdoc="html" sandbox="" :title="`Isolated preview of ${file.name}`"
        class="workspace-preview__frame" :class="{ 'workspace-preview__frame--phone': mode === 'phone' }" />
      <div v-else-if="viewer.kind === 'markdown' && mode === 'rendered'" class="workspace-preview__paper"><MarkdownBody :text="text" @copy-code="copyCode" /></div>
      <pre v-else-if="['html', 'markdown', 'text'].includes(viewer.kind)" class="workspace-preview__source"><code>{{ text }}</code></pre>
      <div v-else-if="url" class="workspace-preview__image" :class="{ 'workspace-preview__image--fit': mediaZoom === 'fit' }">
        <img :src="url" :alt="viewer.kind === 'slides' ? `Slide ${slide + 1}` : file.name" :style="imageSize"
          @load="measureImage" @error="error = 'Could not display this image.'" />
      </div>
    </div>
    <div v-if="showTools" class="workspace-preview__tools" aria-label="Preview controls">
      <template v-if="viewer.kind === 'html'">
        <div class="workspace-preview__cluster" aria-label="HTML preview modes">
          <button v-for="item in htmlViews" :key="item.id" type="button" class="btn btn--sm btn--outline" :aria-pressed="mode === item.id" @click="mode = item.id">{{ item.name }}</button>
        </div>
        <span class="caption dim workspace-preview__note" title="Scripts, external requests and form submissions are blocked">Isolated HTML preview</span>
      </template>
      <template v-else-if="viewer.kind === 'markdown'">
        <button type="button" class="btn btn--sm btn--outline" :aria-pressed="mode === 'rendered'" @click="mode = 'rendered'">Rendered</button>
        <button type="button" class="btn btn--sm btn--outline" :aria-pressed="mode === 'source'" @click="mode = 'source'">Source</button>
      </template>
      <template v-else-if="viewer.kind === 'image'">
        <div class="workspace-preview__cluster workspace-preview__zoom" aria-label="Image zoom">
          <button type="button" class="btn btn--icon btn--outline" aria-label="Zoom out" :disabled="zoomIndex === 0" @click="zoomIndex--"><span class="material-icons" aria-hidden="true">remove</span></button>
          <select v-model.number="zoomIndex" aria-label="Image zoom"><option v-for="(item, idx) in zoomLevels" :key="item" :value="idx">{{ item === 'fit' ? 'Fit image' : item + '%' }}</option></select>
          <button type="button" class="btn btn--icon btn--outline" aria-label="Zoom in" :disabled="zoomIndex === zoomLevels.length - 1" @click="zoomIndex++"><span class="material-icons" aria-hidden="true">add</span></button>
        </div>
      </template>
      <template v-else-if="viewer.kind === 'slides'">
        <div class="workspace-preview__cluster" aria-label="Slide navigation">
          <button type="button" class="btn btn--icon btn--outline" aria-label="Previous slide" :disabled="slide === 0" @click="step(-1)"><span class="material-icons" aria-hidden="true">chevron_left</span></button>
          <span class="caption" aria-live="polite">{{ slide + 1 }} of {{ assets.slides.length }}</span>
          <button type="button" class="btn btn--icon btn--outline" aria-label="Next slide" :disabled="slide === assets.slides.length - 1" @click="step(1)"><span class="material-icons" aria-hidden="true">chevron_right</span></button>
        </div>
        <button v-if="!presenting" type="button" class="btn btn--sm btn--outline workspace-preview__zoom" @click="$emit('present')">Present</button>
      </template>
      <span v-if="copyStatus" class="caption dim" role="status">{{ copyStatus }}</span>
    </div>
    <nav v-if="viewer.kind === 'slides' && assets.slides.length > 1 && !presenting" class="workspace-preview__slides" aria-label="Slide thumbnails">
      <button v-for="(asset, index) in assets.slides" :key="asset.id" type="button" class="btn btn--sm btn--outline" :aria-current="index === slide ? 'true' : undefined" :aria-label="`Open slide ${index + 1}`" @click="slide = index">
        <OutputImage :chat-id="chatId" :output-id="output.id" :revision="output.revision" :file="asset" />{{ index + 1 }}
      </button>
    </nav>
  </div>
</template>

<script setup>
import { computed, defineAsyncComponent, onUnmounted, ref, shallowRef, watch } from 'vue'
import { api } from '../api'
import { copyText } from '../clipboard'
import { fileViewer, presentationAssets, workspaceHtml } from '../workspace-file'
import OutputImage from './OutputImage.vue'
import MarkdownBody from './MarkdownBody.vue'

const WorkspacePdf = defineAsyncComponent(() => import('./WorkspacePdf.vue'))
const props = defineProps({
  chatId: { type: String, required: true }, output: { type: Object, required: true }, file: { type: Object, required: true },
  compact: Boolean, presenting: Boolean
})
const emit = defineEmits(['present', 'ready', 'dimensions'])
defineExpose({ keys })
const viewer = computed(() => fileViewer(props.file))
const assets = computed(() => presentationAssets(props.output.files))
const unsupported = computed(() => viewer.value.kind === 'download' || (viewer.value.kind === 'slides' && !assets.value.slides.length && !assets.value.pdf))
const unsupportedMessage = computed(() => {
  if (viewer.value.kind === 'slides') return 'This presentation has no published slide images or PDF export. Download the original to view it.'
  if (props.file.role === 'source') return 'Download the editable source to open it in a compatible app.'
  return 'Download this file to open it in a compatible app.'
})
const htmlViews = [{ id: 'rendered', name: 'Desktop' }, { id: 'phone', name: 'Phone' }, { id: 'source', name: 'Source' }]
const zoomLevels = ['fit', 100, 150, 200, 300]
const mode = ref('rendered'), zoomIndex = ref(0), slide = ref(0)
const loading = ref(false), error = ref(''), text = ref(''), url = ref(''), pdf = shallowRef(null), copyStatus = ref('')
const pdfReady = ref(false), imageDimensions = shallowRef(null)
const mediaZoom = computed(() => zoomLevels[zoomIndex.value])
const imageSize = computed(() => {
  if (mediaZoom.value === 'fit' || !imageDimensions.value) return undefined
  const { width, height } = imageDimensions.value
  return { width: `${width * mediaZoom.value / 100}px`, height: `${height * mediaZoom.value / 100}px` }
})
const html = computed(() => workspaceHtml(text.value))
const showTools = computed(() => !unsupported.value && (viewer.value.kind === 'slides' ? assets.value.slides.length > 0 :
  !loading.value && !error.value && ['html', 'markdown', 'image'].includes(viewer.value.kind)))
watch(() => !loading.value && !unsupported.value && !error.value && (pdf.value ? pdfReady.value : !url.value || Boolean(imageDimensions.value)),
  ready => emit('ready', ready), { flush: 'post', immediate: true })
let controller
function cleanup () {
  controller?.abort()
  if (url.value) URL.revokeObjectURL(url.value)
  url.value = ''
  imageDimensions.value = null
  pdfReady.value = false
  pdf.value = null
}
async function load () {
  cleanup()
  error.value = ''
  loading.value = false
  if (unsupported.value) return
  const kind = viewer.value.kind
  const chosen = kind === 'slides' ? assets.value.slides[slide.value] || assets.value.pdf : props.file
  const image = kind === 'image' || (kind === 'slides' && chosen !== assets.value.pdf)
  const preview = (kind === 'slides' && image) || Boolean(viewer.value.preview) || (kind === 'image' && chosen.role === 'preview' && chosen.previewable)
  const typed = image ? (preview ? 'image/png' : viewer.value.mime) : null
  const request = new AbortController()
  controller = request
  loading.value = true
  try {
    if (['html', 'markdown', 'text'].includes(kind) && chosen.size > 2 * 1024 * 1024) throw new Error('This text file is too large to preview. Download the original to open it.')
    const blob = await api.outputFile(props.chatId, props.output.id, props.output.revision, chosen.id, {
      preview, signal: AbortSignal.any([request.signal, AbortSignal.timeout(30000)])
    })
    if (request.signal.aborted) return
    if (image) url.value = URL.createObjectURL(new Blob([blob], { type: typed }))
    else if (kind === 'pdf' || kind === 'slides') {
      const bytes = new Uint8Array(await blob.arrayBuffer())
      if (!request.signal.aborted) pdf.value = bytes
    } else {
      if (blob.size > 2 * 1024 * 1024) throw new Error('This text file is too large to preview. Download the original to open it.')
      const value = await blob.text()
      if (!request.signal.aborted) text.value = value
    }
  } catch (err) { if (!request.signal.aborted) error.value = `Could not load preview: ${err.message}` }
  finally { if (!request.signal.aborted) loading.value = false }
}
watch(slide, load, { immediate: true })
onUnmounted(cleanup)
function measureImage (event) {
  const { naturalWidth: width, naturalHeight: height } = event.target
  imageDimensions.value = { width, height }
  if (viewer.value.kind === 'image' && props.file.role !== 'preview' && !viewer.value.preview) emit('dimensions', `${width} × ${height}`)
}
function step (by) { slide.value = Math.max(0, Math.min(assets.value.slides.length - 1, slide.value + by)) }
function keys (event) {
  if (event.defaultPrevented || viewer.value.kind !== 'slides' || !assets.value.slides.length || event.altKey || event.metaKey || event.ctrlKey) return
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') { event.preventDefault(); step(event.key === 'ArrowRight' ? 1 : -1) }
}
async function copyCode (code) {
  try { await copyText(code); copyStatus.value = 'Copied code.' } catch { copyStatus.value = 'Could not copy code.' }
}
</script>

<style scoped>
.workspace-preview { display: flex; flex-direction: column; min-width: 0; height: 100%; background: var(--surface-rail); color: var(--text); border: 1px solid var(--border); border-radius: var(--radius-md); overflow: hidden; }
.workspace-preview__stage { min-width: 0; min-height: 0; flex: 1; background-image: radial-gradient(circle, color-mix(in srgb, var(--border) 65%, transparent) .75px, transparent .85px); background-size: 24px 24px; overflow: auto; }
.workspace-preview__message { min-height: 100%; display: grid; align-content: center; justify-items: center; gap: 8px; padding: 16px; text-align: center; }
.workspace-preview__message .material-icons { display: grid; place-items: center; width: 44px; height: 44px; border-radius: var(--radius-sm); background: var(--accent-soft); color: var(--accent); }
.workspace-preview__message h4, .workspace-preview__message p { margin: 0; }
.workspace-preview__message h4 { font-size: .9rem; }
.workspace-preview__message p { font-size: .75rem; color: var(--text-muted); overflow-wrap: anywhere; max-width: 46ch; }
.workspace-preview__message button { min-height: 44px; }
.workspace-preview__frame { display: block; width: calc(100% - 24px); height: calc(100% - 24px); margin: 12px auto; border: 1px solid var(--border); background: white; }
.workspace-preview__frame--phone { width: min(calc(100% - 24px), 390px); }
.workspace-preview__paper, .workspace-preview__source { margin: 16px auto; width: min(calc(100% - 24px), 760px); padding: clamp(12px, 3vw, 40px); border-radius: var(--radius-sm); }
.workspace-preview__paper { background: var(--surface-panel); box-shadow: var(--shadow-sm); }
.workspace-preview__source { background: var(--surface-code); color: var(--text); font: var(--code-font-size)/1.6 var(--font-mono); white-space: pre-wrap; overflow-wrap: anywhere; user-select: text; }
.workspace-preview__image { height: 100%; padding: 12px; overflow: auto; }
.workspace-preview__image img { display: block; margin: auto; max-width: none; box-shadow: var(--shadow-md); }
.workspace-preview__image--fit { display: grid; grid-template: minmax(0, 1fr) / minmax(0, 1fr); place-items: center; }
.workspace-preview__image--fit img { max-width: 100%; max-height: 100%; width: auto; height: auto; min-width: 0; min-height: 0; }
.workspace-preview__tools, .workspace-preview__cluster { display: flex; flex: none; align-items: center; flex-wrap: wrap; gap: 6px; }
.workspace-preview__tools { padding: 6px 10px; background: var(--surface-app); border-top: 1px solid var(--border); }
.workspace-preview__zoom { margin-inline-start: auto; }
.workspace-preview__tools button, .workspace-preview__tools select, .workspace-preview__slides button { min-height: 44px; }
.workspace-preview__tools select { padding: 0 6px; border: 1px solid var(--border-strong); border-radius: var(--radius-sm); color: var(--text); background: var(--surface-input); font: inherit; font-size: max(.7rem, 14px); }
.workspace-preview__tools [aria-pressed='true'], .workspace-preview__slides button[aria-current] { background: var(--accent-soft); color: var(--accent); border-color: var(--accent); }
.workspace-preview__note { margin-inline-start: auto; }
.workspace-preview__slides { flex: none; display: flex; gap: 8px; overflow-x: auto; padding: 6px 10px; border-top: 1px solid var(--border); background: var(--surface-app); }
.workspace-preview__slides button { flex: none; gap: 6px; }
.workspace-preview__slides .output-image { width: 46px; height: 28px; }
.workspace-preview--present, .workspace-preview--present .workspace-preview__stage { background: var(--surface-rail); }
@media (max-width: 900px) {
  .workspace-preview__note { display: none; }
  .workspace-preview__tools select { font-size: max(.7rem, 16px); }
}
</style>
