import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createConnectionFeedback, CONNECTION_NOTICE_DELAY_MS, isTransientConnectionError } from './connection-feedback.js'
import { captureReadingPosition, isFollowingConversation } from './conversation-scroll.js'

function harness () {
  const labels = [], timers = new Map()
  let next = 0
  const feedback = createConnectionFeedback(label => labels.push(label), {
    schedule (fn, delay) { assert.equal(delay, CONNECTION_NOTICE_DELAY_MS); timers.set(++next, fn); return next },
    cancel (id) { timers.delete(id) }
  })
  return { feedback, labels, timers, expire () { for (const [id, fn] of timers) { timers.delete(id); fn() } } }
}

test('brief interruptions never display a warning and recovery is silent', () => {
  const h = harness()
  h.feedback.set('connected')
  h.feedback.set('reconnecting')
  assert.deepEqual(h.labels, [''])
  h.feedback.set('connected')
  h.expire()
  assert.deepEqual(h.labels, ['', ''])
})

test('one grace period covers offline/connecting flapping; sustained outages show the current status', () => {
  const h = harness()
  h.feedback.set('reconnecting')
  h.feedback.set('offline')
  h.feedback.set('reconnecting')
  assert.equal(h.timers.size, 1)
  h.expire()
  assert.deepEqual(h.labels, ['Connecting…'])
  h.feedback.set('offline')
  assert.equal(h.labels.at(-1), 'Offline')
  h.feedback.set('connected')
  assert.equal(h.labels.at(-1), '')
  h.feedback.set('reconnecting')
  assert.equal(h.timers.size, 1)
  assert.equal(h.labels.at(-1), '')
  h.feedback.close()
  assert.equal(h.timers.size, 0)
})

test('permanent failures are visible immediately, without hiding on retry', () => {
  const h = harness()
  h.feedback.set('failed')
  assert.equal(h.labels.at(-1), 'Live updates paused')
  h.feedback.set('reconnecting')
  assert.equal(h.labels.at(-1), 'Connecting…')
  h.feedback.set('connected')
  assert.equal(h.labels.at(-1), '')
})

test('only transient background errors are consolidated, not conflicts, permissions, or invalid data', () => {
  for (const status of [0, 408, 425, 429, 500, 502, 503, 504]) assert.ok(isTransientConnectionError({ status }))
  for (const status of [400, 401, 403, 404, 409, 422]) assert.ok(!isTransientConnectionError({ status }))
  assert.ok(isTransientConnectionError(new TypeError('Failed to fetch')))
  assert.ok(isTransientConnectionError({ name: 'TimeoutError' }))
  assert.ok(!isTransientConnectionError(new Error('Invalid draft response')))
  assert.ok(!isTransientConnectionError(null))
})

test('following is based on actual scroll distance, including a live-only conversation', () => {
  assert.ok(isFollowingConversation({ scrollHeight: 1200, scrollTop: 820, clientHeight: 300 }))
  assert.ok(!isFollowingConversation({ scrollHeight: 1200, scrollTop: 200, clientHeight: 300 }))
})

test('reading anchor survives inserted content without jumping when content grows below it', () => {
  let y = 95
  const above = { getBoundingClientRect: () => ({ bottom: 80 }) }
  const anchor = { getBoundingClientRect: () => ({ top: y, bottom: y + 100 }) }
  const element = { scrollTop: 200, getBoundingClientRect: () => ({ top: 100 }),
    querySelectorAll: () => [above, anchor], contains: node => node === anchor }
  const restore = captureReadingPosition(element)
  restore()
  assert.equal(element.scrollTop, 200)
  y += 80
  restore()
  assert.equal(element.scrollTop, 280)
  element.contains = () => false
  restore()
  assert.equal(element.scrollTop, 280)
})
