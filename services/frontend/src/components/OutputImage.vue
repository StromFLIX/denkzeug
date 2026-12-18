<template>
  <div ref="element" class="output-image">
    <img v-if="url && !error" :src="url" alt="" @error="error = 'Could not display preview'" />
    <span v-else class="material-icons" aria-hidden="true">description</span>
  </div>
</template>

<script setup>
import { onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from '../api'

const props = defineProps({
  chatId: { type: String, required: true },
  outputId: { type: String, required: true },
  revision: { type: Number, required: true },
  file: { type: Object, required: true }
})
const element = ref(null)
const url = ref('')
const error = ref('')
let controller, observer
let visible = false
function cleanup () {
  controller?.abort()
  if (url.value) URL.revokeObjectURL(url.value)
  url.value = ''
}
async function load () {
  cleanup()
  error.value = ''
  const request = new AbortController()
  controller = request
  try {
    const blob = await api.outputFile(props.chatId, props.outputId, props.revision, props.file.id, {
      preview: true, signal: AbortSignal.any([request.signal, AbortSignal.timeout(30000)])
    })
    if (!request.signal.aborted) url.value = URL.createObjectURL(new Blob([blob], { type: 'image/png' }))
  } catch (err) {
    if (!request.signal.aborted) error.value = `Could not load preview: ${err.message}`
  }
}
watch([() => props.chatId, () => props.outputId, () => props.revision, () => props.file.id], () => {
  cleanup()
  error.value = ''
  if (visible) load()
})
onMounted(() => {
  observer = new IntersectionObserver((entries) => {
    if (entries.some(entry => entry.isIntersecting)) {
      visible = true
      observer.disconnect()
      load()
    }
  }, { rootMargin: '100px' })
  observer.observe(element.value)
})
onUnmounted(() => { observer?.disconnect(); cleanup() })
</script>

<style scoped>
.output-image { min-width: 0; display: flex; align-items: center; justify-content: center; overflow: hidden; border-radius: var(--radius-xs); background: var(--surface-input); color: var(--text-muted); }
.output-image > img { display: block; width: 100%; height: 100%; object-fit: contain; }
.output-image > .material-icons { font-size: 1.125rem; }
</style>
