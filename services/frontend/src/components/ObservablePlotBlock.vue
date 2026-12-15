<template>
  <section ref="root" class="observable-plot" aria-label="Observable Plot" :style="{ height: inlineHeight }">
    <!-- Promote the existing surface to the top layer without remounting its iframe. -->
    <dialog
      ref="surface"
      class="observable-plot__surface"
      :role="fullscreen ? 'dialog' : 'presentation'"
      :aria-label="fullscreen ? 'Observable Plot fullscreen' : undefined"
      @close="closedFullscreen"
    >
      <div class="observable-plot__toolbar">
        <span class="observable-plot__label caption">Plot</span>
        <div v-if="!fullscreen" class="observable-plot__actions">
          <button type="button" class="btn btn--sm" :aria-pressed="showSource" @click="showSource = !showSource">
            {{ showSource ? 'Hide code' : 'View code' }}
          </button>
          <button type="button" class="btn btn--sm" @click="$emit('copy-code', code)">Copy code</button>
          <button
            v-if="hasPlot"
            ref="expandButton"
            type="button"
            class="btn btn--icon btn--sm observable-plot__icon"
            aria-label="Expand plot"
            title="View plot fullscreen"
            @click="openFullscreen"
          >
            <span class="material-icons" aria-hidden="true">open_in_full</span>
          </button>
        </div>
        <div v-else class="observable-plot__actions">
          <button type="button" class="btn btn--icon observable-plot__icon" aria-label="Zoom out" title="Zoom out"
            :aria-disabled="zoom === MIN_ZOOM" @click="adjustZoom(-1)">
            <span class="material-icons" aria-hidden="true">remove</span>
          </button>
          <output class="observable-plot__zoom caption" aria-label="Plot zoom">{{ Math.round(zoom * 100) }}%</output>
          <button type="button" class="btn btn--icon observable-plot__icon" aria-label="Zoom in" title="Zoom in"
            :aria-disabled="zoom === MAX_ZOOM" @click="adjustZoom(1)">
            <span class="material-icons" aria-hidden="true">add</span>
          </button>
          <button ref="closeButton" type="button" class="btn btn--icon observable-plot__icon" aria-label="Close fullscreen plot"
            title="Close fullscreen" @click="surface?.close()">
            <span class="material-icons" aria-hidden="true">close</span>
          </button>
        </div>
      </div>

      <div v-if="loading && !hasPlot && !error" class="observable-plot__status caption dim" role="status">
        Rendering plot…
      </div>

      <div v-if="error" class="observable-plot__error" role="alert">
        <p class="observable-plot__error-title">Could not render plot</p>
        <p class="observable-plot__error-detail caption">{{ error }}</p>
      </div>

      <div ref="stage" class="observable-plot__stage" :class="{ 'observable-plot__stage--error': error }"
        :tabindex="fullscreen && !error ? 0 : undefined" :role="fullscreen && !error ? 'region' : undefined"
        :aria-label="fullscreen && !error ? 'Plot area' : undefined">
        <iframe
          v-if="srcdoc"
          v-show="!error"
          ref="frame"
          class="observable-plot__frame"
          :srcdoc="srcdoc"
          :style="{ height: `${height}px`, zoom, width: zoom > MIN_ZOOM ? `${stageWidth}px` : undefined }"
          sandbox="allow-scripts"
          referrerpolicy="no-referrer"
          title="Observable Plot"
        />
      </div>

      <pre v-if="(showSource && !fullscreen) || error" class="observable-plot__source"><code class="hljs" v-html="highlightedSource" /></pre>
    </dialog>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, onUnmounted, ref, useId, watch } from 'vue'
import { highlight } from '../highlight'
import { currentTokens } from '../preferences'
import {
  buildObservableSandboxDocument,
  clampPlotHeight,
  detectObservableMode,
  validateObservableCode
} from '../observable-plot'

const props = defineProps({
  code: { type: String, required: true }
})
defineEmits(['copy-code'])

const MIN_ZOOM = 1
const MAX_ZOOM = 4
const instanceId = useId()
const root = ref(null)
const inlineHeight = ref(undefined)
const surface = ref(null)
const expandButton = ref(null)
const closeButton = ref(null)
const fullscreen = ref(false)
const zoom = ref(MIN_ZOOM)
const stage = ref(null)
const stageWidth = ref(0)
const frame = ref(null)
const srcdoc = ref('')
const showSource = ref(false)
const loading = ref(true)
const error = ref('')
const hasPlot = ref(false)
const reportedHeight = ref(320)
const height = computed(() => clampPlotHeight(reportedHeight.value, { fullscreen: fullscreen.value }))

const codeLanguage = computed(() => (detectObservableMode(props.code) === 'json' ? 'json' : 'javascript'))
const highlightedSource = computed(() => highlight(props.code || '', codeLanguage.value))

let runtimePromise
let observer
let sandboxReady = false
let renderedWidth
let destroyed = false

async function openFullscreen () {
  if (!surface.value?.showModal || surface.value.open) return
  // Keep the plot’s space in the chat so opening it doesn’t shift the conversation.
  inlineHeight.value = `${root.value.offsetHeight}px`
  surface.value.showModal()
  fullscreen.value = true
  await nextTick()
  closeButton.value?.focus()
  renderAtNewWidth()
}

async function closedFullscreen () {
  if (surface.value?.open || destroyed) return
  fullscreen.value = false
  inlineHeight.value = undefined
  zoom.value = MIN_ZOOM
  await nextTick()
  expandButton.value?.focus({ preventScroll: true })
  renderAtNewWidth()
}

function adjustZoom (direction) {
  zoom.value = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, zoom.value + direction * 0.5))
}

function loadRuntime () {
  runtimePromise ||= Promise.all([
    import('../../node_modules/d3/dist/d3.min.js?raw'),
    import('../../node_modules/@observablehq/plot/dist/plot.umd.min.js?raw')
  ]).then(([d3Mod, plotMod]) => ({
    d3Source: d3Mod.default,
    plotSource: plotMod.default
  }))
  return runtimePromise
}

function readTheme () {
  const tokens = currentTokens.value || {}
  const scheme = typeof window !== 'undefined' &&
    window.getComputedStyle(document.documentElement).colorScheme === 'dark'
    ? 'dark'
    : 'light'
  return {
    background: 'transparent',
    text: tokens.text || '#20232c',
    textMuted: tokens['text-muted'] || '#606776',
    border: tokens.border || '#20232c1f',
    accent: tokens.accent || '#4b5fc0',
    font: tokens.font || "system-ui, -apple-system, 'Segoe UI', sans-serif",
    scheme
  }
}

function plotWidth () {
  const available = stage.value?.clientWidth || 640
  return Math.max(240, Math.min(available - 28, fullscreen.value ? 1400 : 1200))
}

function renderAtNewWidth () {
  const width = stage.value?.clientWidth
  if (destroyed || !width) return
  stageWidth.value = width
  if (plotWidth() !== renderedWidth) postRender()
}

function postRender () {
  const target = frame.value?.contentWindow
  if (!sandboxReady || !target) return
  try {
    validateObservableCode(props.code)
  } catch (err) {
    error.value = err?.message || 'Invalid Observable Plot block.'
    loading.value = false
    hasPlot.value = false
    return
  }
  renderedWidth = plotWidth()
  loading.value = !hasPlot.value
  target.postMessage({
    __denkzeugPlot: true,
    id: instanceId,
    type: 'render',
    code: props.code,
    width: renderedWidth,
    theme: readTheme()
  }, '*')
}

function handleMessage (event) {
  if (!frame.value || event.source !== frame.value.contentWindow) return
  const msg = event.data
  if (!msg || typeof msg !== 'object' || !msg.__denkzeugPlot || msg.id !== instanceId) return
  if (msg.type === 'ready') {
    sandboxReady = true
    postRender()
  } else if (msg.type === 'escape' && fullscreen.value) {
    surface.value?.close()
  } else if (msg.type === 'resize') {
    reportedHeight.value = msg.height
  } else if (msg.type === 'rendered') {
    reportedHeight.value = msg.height
    error.value = ''
    loading.value = false
    hasPlot.value = true
  } else if (msg.type === 'error') {
    error.value = msg.message || 'Failed to render Observable Plot.'
    loading.value = false
    hasPlot.value = false
  }
}

watch(() => props.code, () => {
  if (sandboxReady) postRender()
})

watch(currentTokens, () => {
  if (sandboxReady) postRender()
}, { deep: true })

onMounted(async () => {
  window.addEventListener('message', handleMessage)
  if (stage.value && typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(renderAtNewWidth)
    observer.observe(stage.value)
  }
  try {
    validateObservableCode(props.code)
    const { d3Source, plotSource } = await loadRuntime()
    if (destroyed) return
    srcdoc.value = buildObservableSandboxDocument({
      d3Source,
      plotSource,
      instanceId,
      theme: readTheme()
    })
  } catch (err) {
    if (destroyed) return
    error.value = err?.message || 'Failed to initialize Observable Plot.'
    loading.value = false
  }
})

onBeforeUnmount(() => {
  destroyed = true
  if (surface.value?.open) surface.value.close()
})
onUnmounted(() => {
  window.removeEventListener('message', handleMessage)
  observer?.disconnect()
})
</script>

<style scoped>
.observable-plot {
  margin: 10px 0;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--surface-panel);
  color: var(--text);
  overflow: hidden;
}

.observable-plot__surface {
  position: static;
  display: block;
  width: auto;
  max-width: none;
  max-height: none;
  margin: 0;
  padding: 0;
  border: 0;
  background: var(--surface-panel);
  color: var(--text);
}

.observable-plot__surface:modal {
  position: fixed;
  inset: 0;
  display: flex;
  flex-direction: column;
  width: 100dvw;
  height: 100dvh;
  padding: env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left);
  box-sizing: border-box;
}

.observable-plot__surface::backdrop {
  background: var(--surface-panel);
}

.observable-plot__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 10px;
  flex-shrink: 0;
  border-bottom: 1px solid var(--border);
  background: var(--surface-raised);
}

.observable-plot__label {
  color: var(--text-muted);
  font-weight: 500;
}

.observable-plot__actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.observable-plot__icon .material-icons {
  font-size: 18px;
}

.observable-plot__icon[aria-disabled='true'] {
  color: var(--text-muted);
  opacity: 0.45;
  cursor: default;
}

.observable-plot__surface:modal .observable-plot__icon {
  width: 44px;
  min-height: 44px;
}

.observable-plot__zoom {
  min-width: 4ch;
  text-align: center;
  font-variant-numeric: tabular-nums;
  color: var(--text-muted);
}

@media (pointer: coarse) {
  .observable-plot__actions .btn { min-height: 44px; }
  .observable-plot__icon { min-width: 44px; }
}

.observable-plot__stage {
  width: 100%;
  overflow: hidden;
}

.observable-plot__surface:modal .observable-plot__stage {
  flex: 1;
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
  scrollbar-gutter: stable;
}

.observable-plot__surface:modal .observable-plot__stage--error {
  flex: none;
}

.observable-plot__stage:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: -2px;
}

.observable-plot__frame {
  display: block;
  width: 100%;
  border: 0;
  background: transparent;
}

.observable-plot__status {
  padding: 16px 14px;
}

.observable-plot__error {
  padding: 10px 14px;
  background: var(--danger-soft);
  color: var(--danger);
}

.observable-plot__error-title {
  margin: 0 0 2px;
  font-weight: 600;
  font-size: 0.8125rem;
}

.observable-plot__error-detail {
  margin: 0;
  color: var(--text);
}

.observable-plot__source {
  margin: 0;
  padding: 11px 13px;
  border-top: 1px solid var(--border);
  background: var(--surface-code);
  border-radius: 0;
  overflow-x: auto;
}

.observable-plot__surface:modal .observable-plot__source {
  overflow: auto;
}
</style>
