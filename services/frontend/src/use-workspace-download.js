import { computed, onUnmounted, shallowRef, watch } from 'vue'
import { api } from './api'
import { saveDownload } from './file-download'

// Keep the transfer attached to the original file and revision, not the current selection.
export function useWorkspaceDownload (chatId, output) {
  const transfer = shallowRef(null)
  const busy = computed(() => ['fetching', 'preparing', 'destination'].includes(transfer.value?.phase))
  let controller

  function update (phase, details = {}) {
    transfer.value = { ...transfer.value, phase, ...details }
  }
  function reset () {
    controller?.abort()
    transfer.value = null
  }
  function cancel () {
    if (!busy.value || transfer.value.phase === 'destination') return
    controller?.abort()
    update('cancelled')
  }
  function dismiss () {
    if (!busy.value) transfer.value = null
  }
  async function download (file) {
    if (!output.value || busy.value) return
    const { id, revision } = output.value
    const request = new AbortController()
    controller = request
    transfer.value = { file, phase: 'fetching' }
    try {
      const blob = await api.outputFile(chatId(), id, revision, file.id, {
        signal: AbortSignal.any([request.signal, AbortSignal.timeout(60000)])
      })
      request.signal.throwIfAborted()
      update('preparing')
      const result = await saveDownload(blob, file.name, file.mime_type, request.signal, {
        onDestination: () => { if (!request.signal.aborted) update('destination') }
      })
      // Let the browser consume the URL even if the user opens a different file immediately.
      if (result.url) setTimeout(() => URL.revokeObjectURL(result.url), 60_000)
      if (request.signal.aborted) return
      if (result.cancelled === true) update('cancelled')
      else if (result.cancelled === false) update('saved')
      else if (result.shared) update('shared')
      else update('handoff')
    } catch (error) {
      if (!request.signal.aborted) update('failed', {
        detail: error.name === 'TimeoutError' ? 'The request timed out.' : error.message
      })
    }
  }

  watch([chatId, () => output.value?.id, () => output.value?.revision], reset, { flush: 'sync' })
  onUnmounted(reset)
  return { transfer, busy, download, cancel, dismiss }
}
