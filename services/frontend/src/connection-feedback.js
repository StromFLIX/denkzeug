// Transport recovery is immediate; only its presentation gets a grace period.
export const CONNECTION_NOTICE_DELAY_MS = 4000

export function isTransientConnectionError (error) {
  return error instanceof TypeError || ['AbortError', 'TimeoutError'].includes(error?.name) ||
    error?.status === 0 || [408, 425, 429].includes(error?.status) || error?.status >= 500
}

export function createConnectionFeedback (update, { schedule = setTimeout, cancel = clearTimeout } = {}) {
  let timer = null, delayed = false, current = ''
  const publish = () => update(current === 'failed' ? 'Live updates paused' : current === 'offline' ? 'Offline' : 'Connecting…')
  return {
    set (status) {
      current = status
      if (!['connecting', 'reconnecting', 'offline', 'failed'].includes(status)) {
        cancel(timer)
        timer = null
        delayed = false
        update('')
      } else if (status === 'failed' || delayed) {
        cancel(timer)
        timer = null
        delayed = true
        publish()
      } else if (timer === null) {
        timer = schedule(() => { timer = null; delayed = true; publish() }, CONNECTION_NOTICE_DELAY_MS)
      }
    },
    close () { cancel(timer); timer = null }
  }
}
