<template>
  <section class="observable-plot" :class="{ 'observable-plot--error': Boolean(error) }" aria-label="Observable Plot">
    <div class="observable-plot__toolbar">
      <span class="observable-plot__label caption">Plot</span>
      <div class="observable-plot__actions">
        <button
          type="button"
          class="btn btn--sm observable-plot__action"
          :aria-pressed="showSource"
          @click="showSource = !showSource"
        >
          {{ showSource ? 'Hide code' : 'View code' }}
        </button>
        <button
          type="button"
          class="btn btn--sm observable-plot__action"
          @click="$emit('copy-code', code)"
        >
          Copy code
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

    <div ref="stage" class="observable-plot__stage" v-show="!error">
      <iframe
        v-if="srcdoc"
        ref="frame"
        class="observable-plot__frame"
        :srcdoc="srcdoc"
        :style="{ height: `${height}px` }"
        sandbox="allow-scripts"
        referrerpolicy="no-referrer"
        title="Observable Plot"
      />
    </div>

    <pre v-if="showSource || error" class="observable-plot__source"><code class="hljs" v-html="highlightedSource" /></pre>
  </section>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, useId, watch } from 'vue'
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

const instanceId = useId()
const stage = ref(null)
const frame = ref(null)
const srcdoc = ref('')
const showSource = ref(false)
const loading = ref(true)
const error = ref('')
const hasPlot = ref(false)
const height = ref(320)

const codeLanguage = computed(() => (detectObservableMode(props.code) === 'json' ? 'json' : 'javascript'))
const highlightedSource = computed(() => highlight(props.code || '', codeLanguage.value))

let runtimePromise
let observer
let sandboxReady = false
let lastWidth = 640
let destroyed = false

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
  const available = Math.floor(stage.value?.clientWidth || lastWidth || 640)
  const plotWidth = Math.max(240, Math.min(available - 28, 1200))
  loading.value = !hasPlot.value
  target.postMessage({
    __denkzeugPlot: true,
    id: instanceId,
    type: 'render',
    code: props.code,
    width: plotWidth,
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
  } else if (msg.type === 'resize') {
    height.value = clampPlotHeight(msg.height)
  } else if (msg.type === 'rendered') {
    height.value = clampPlotHeight(msg.height)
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
    observer = new ResizeObserver((entries) => {
      const nextWidth = Math.floor(entries[0]?.contentRect?.width || 0)
      if (!nextWidth || Math.abs(nextWidth - lastWidth) < 20) return
      lastWidth = nextWidth
      if (sandboxReady) postRender()
    })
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

onUnmounted(() => {
  destroyed = true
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

.observable-plot__toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 5px 10px;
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

.observable-plot__stage {
  width: 100%;
  overflow: hidden;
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
</style>
