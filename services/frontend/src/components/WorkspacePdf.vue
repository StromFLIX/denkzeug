<template>
  <div class="workspace-pdf">
    <div ref="viewport" class="workspace-pdf__viewport" :aria-busy="painting || (!pages && !error)" tabindex="0" aria-label="PDF preview">
      <p v-if="error" class="workspace-pdf__message" role="alert">Could not display this PDF. Download the original to open it.</p>
      <p v-else-if="!pages || !drawn" class="workspace-pdf__message" role="status">Loading PDF…</p>
      <div v-show="drawn && !error" class="workspace-pdf__sheet">
        <canvas ref="surface" role="img" :aria-label="`Page ${page} of ${pages}`" />
        <canvas v-if="showFollowing" v-show="followingDrawn" ref="followingSurface" role="img" :aria-label="`Page ${page + 1} of ${pages}`" />
      </div>
    </div>
    <div v-if="pages && !error" class="workspace-pdf__tools" aria-label="PDF controls">
      <div class="workspace-pdf__cluster">
        <button type="button" class="btn btn--icon btn--outline" aria-label="Previous page" :disabled="page <= 1" @click="page--"><span class="material-icons" aria-hidden="true">chevron_left</span></button>
        <label class="caption workspace-pdf__page-number"><input type="number" inputmode="numeric" :value="page" min="1" :max="pages" aria-label="Page number" @change="goToPage" @keydown.enter="$event.target.blur()"> of {{ pages }}</label>
        <button type="button" class="btn btn--icon btn--outline" aria-label="Next page" :disabled="page >= pages" @click="page++"><span class="material-icons" aria-hidden="true">chevron_right</span></button>
      </div>
      <div class="workspace-pdf__cluster workspace-pdf__zoom">
        <button v-if="!compact" type="button" class="btn btn--icon btn--outline" aria-label="Zoom out" :disabled="zoom <= 0" @click="zoom = zoom <= firstPercent ? 0 : zoom - 1"><span class="material-icons" aria-hidden="true">remove</span></button>
        <select v-model.number="zoom" aria-label="PDF zoom"><option v-for="(item, idx) in zoomLevels" :key="item" :value="idx">{{ typeof item === 'number' ? item + '%' : item }}</option></select>
        <button v-if="!compact" type="button" class="btn btn--icon btn--outline" aria-label="Zoom in" :disabled="zoom >= zoomLevels.length - 1" @click="zoom = Math.max(firstPercent, zoom + 1)"><span class="material-icons" aria-hidden="true">add</span></button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from 'vue'
import { AnnotationMode, GlobalWorkerOptions, getDocument } from 'pdfjs-dist/legacy/build/pdf.mjs'
import workerUrl from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url'

const props = defineProps({ bytes: { type: Uint8Array, required: true }, compact: Boolean })
const emit = defineEmits(['ready'])
const zoomLevels = ['Fit page', 'Fit width', 100, 150, 200, 300]
const firstPercent = 2
const surface = ref(null), followingSurface = ref(null), viewport = ref(null)
const pages = ref(0), page = ref(1), zoom = ref(props.compact ? 1 : 0)
const error = ref(false), painting = ref(false), drawn = ref(false), followingDrawn = ref(false), size = shallowRef({ width: 0, height: 0 })
const showFollowing = computed(() => props.compact && zoom.value === 1 && page.value < pages.value)
let task, pdf, paintTask, observer, token = 0, closed = false
watch(() => drawn.value && !error.value, ready => emit('ready', ready), { flush: 'post', immediate: true })
watch(() => props.compact, compact => { if (zoom.value < firstPercent) zoom.value = compact ? 1 : 0 })
watch(page, () => { if (viewport.value) viewport.value.scrollTop = 0 })
function goToPage (event) {
  const value = event.target.valueAsNumber
  if (Number.isFinite(value)) page.value = Math.max(1, Math.min(pages.value, Math.round(value)))
  event.target.value = page.value
}
onMounted(async () => {
  observer = new ResizeObserver(() => {
    const width = viewport.value?.clientWidth || 0, height = viewport.value?.clientHeight || 0
    if (width !== size.value.width || height !== size.value.height) size.value = { width, height }
  })
  observer.observe(viewport.value)
  GlobalWorkerOptions.workerSrc = workerUrl
  try {
    task = getDocument({ data: props.bytes, enableXfa: false, useWasm: false, useWorkerFetch: false, disableFontFace: true, isEvalSupported: false, maxImageSize: 16_000_000 })
    pdf = await task.promise
    if (!closed) pages.value = pdf.numPages
  } catch { if (!closed) error.value = true }
})

async function renderPage (number, canvas, renderId) {
  const pdfPage = await pdf.getPage(number)
  if (closed || renderId !== token || !canvas) return
  const base = pdfPage.getViewport({ scale: 1 })
  if (![base.width, base.height].every(value => Number.isFinite(value) && value > 0)) throw new Error('Invalid PDF page size')
  const padding = props.compact ? 18 : 32
  const fitWidth = Math.max(1, size.value.width - padding) / base.width
  const fitHeight = Math.max(1, size.value.height - padding) / base.height
  const choice = zoomLevels[zoom.value]
  const scale = Math.min(choice === 'Fit page' ? Math.min(fitWidth, fitHeight) : choice === 'Fit width' ? fitWidth : choice / 100, 4096 / Math.max(base.width, base.height))
  const box = pdfPage.getViewport({ scale })
  const pixels = Math.min(2, window.devicePixelRatio || 1, 4096 / box.width, 4096 / box.height)
  canvas.width = Math.max(1, Math.ceil(box.width * pixels))
  canvas.height = Math.max(1, Math.ceil(box.height * pixels))
  canvas.style.width = `${box.width}px`
  canvas.style.height = `${box.height}px`
  paintTask = pdfPage.render({ canvas, viewport: box, transform: [pixels, 0, 0, pixels, 0, 0], annotationMode: AnnotationMode.DISABLE })
  await paintTask.promise
}
watch([pages, page, zoom, size, showFollowing], async () => {
  if (!pdf || !size.value.width || !size.value.height) return
  const renderId = ++token
  if (paintTask) {
    paintTask.cancel()
    await paintTask.promise.catch(() => {})
  }
  if (closed || renderId !== token) return
  painting.value = true
  error.value = false
  followingDrawn.value = false
  try {
    await renderPage(page.value, surface.value, renderId)
    if (closed || renderId !== token) return
    drawn.value = true
    // A mobile width-fit view can show the next page without allocating a canvas for the whole PDF.
    if (showFollowing.value) {
      try {
        await renderPage(page.value + 1, followingSurface.value, renderId)
        if (!closed && renderId === token) followingDrawn.value = true
      } catch { /* The next page remains individually accessible via the pager. */ }
    }
  } catch { if (!closed && renderId === token) error.value = true }
  finally { if (!closed && renderId === token) painting.value = false }
}, { flush: 'post' })
onUnmounted(() => { closed = true; observer?.disconnect(); paintTask?.cancel(); task?.destroy().catch(() => {}) })
</script>

<style scoped>
.workspace-pdf { min-width: 0; height: 100%; display: flex; flex-direction: column; }
.workspace-pdf__viewport { overflow: auto; min-height: 0; flex: 1; }
.workspace-pdf__viewport:focus-visible { outline-offset: -2px; }
.workspace-pdf__sheet { display: grid; width: max-content; min-width: 100%; justify-items: center; gap: 14px; padding: 16px; }
.workspace-pdf__sheet canvas { display: block; background: white; box-shadow: var(--shadow-md); max-width: none; }
.workspace-pdf__message { margin: 0; padding: 16px; font-size: .75rem; color: var(--text-muted); text-align: center; }
.workspace-pdf__tools, .workspace-pdf__cluster { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.workspace-pdf__tools { padding: 6px 10px; background: var(--surface-app); border-top: 1px solid var(--border); }
.workspace-pdf__zoom { margin-inline-start: auto; }
.workspace-pdf__tools button, .workspace-pdf__tools input, .workspace-pdf__tools select { min-height: 44px; }
.workspace-pdf__tools input, .workspace-pdf__tools select { background: var(--surface-input); color: var(--text); border: 1px solid var(--border-strong); border-radius: var(--radius-sm); font: inherit; font-size: max(.7rem, 14px); padding: 3px 6px; }
.workspace-pdf__tools input { width: 3ch; text-align: center; appearance: textfield; padding-inline: 0; border-color: transparent; background: transparent; }
.workspace-pdf__tools input:hover, .workspace-pdf__tools input:focus { border-color: var(--border-strong); }
.workspace-pdf__tools input::-webkit-inner-spin-button { appearance: none; }
.workspace-pdf__page-number { font-variant-numeric: tabular-nums; white-space: nowrap; }
@media (max-width: 900px) {
  .workspace-pdf__sheet { padding: 9px; }
  .workspace-pdf__tools { padding-inline: 6px; }
  .workspace-pdf__tools select, .workspace-pdf__tools input { font-size: max(.7rem, 16px); }
}
</style>
