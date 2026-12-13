import assert from 'node:assert/strict'
import { test } from 'node:test'
import { snapshotEvent } from '../tests/sse-fixture.js'
import { useChatSession } from './chat-session.js'

function setup (t) {
  const key = { id: 'alpha', scope: 'server/account/alice', epoch: 1 }
  const reads = [], sources = [], writes = [], removals = [], applied = [], deliveries = [], terminal = []
  const cacheReads = []
  const session = useChatSession({
    identity: () => ({ ...key }),
    cache: {
      get: (id, scope) => new Promise(resolve => cacheReads.push({ id, scope, resolve })),
      put: (data, scope) => writes.push([data.chat.title, scope]),
      remove: (id, scope) => removals.push([id, scope])
    },
    fetchSnapshot: (id, signal) => new Promise((resolve, reject) => reads.push({ id, signal, resolve, reject })),
    subscribe: (id, frame, error) => {
      const source = { id, frame, error, closed: false, close () { this.closed = true } }
      sources.push(source)
      return source
    },
    beforeSnapshot: (data, change) => () => applied.push([data.chat.title, change]),
    reconcileDelivery: messages => deliveries.push(messages.map(m => m.id)),
    onMissing: () => terminal.push('missing'),
    onUnauthorized: () => terminal.push('401')
  })
  t.after(session.close)
  session.connect()
  return { session, key, cacheReads, reads, sources, writes, removals, applied, deliveries, terminal }
}

const event = (title, id = 'alpha') => snapshotEvent({ chat: { id, title }, messages: [
  { id: 'reply', role: 'assistant', content: 'hello', meta: {} }
] })
const http = (title, id) => { const { type, ...data } = event(title, id); return data }
const fault = status => Object.assign(new Error(`HTTP ${status}`), { status, permanent: true })
const flush = async () => { await Promise.resolve(); await Promise.resolve() }

test('cached, HTTP and live snapshots have different authority', async t => {
  const h = setup(t)
  h.cacheReads[0].resolve(http('cached'))
  await flush()
  assert.equal(h.session.chat.value.title, 'cached')
  assert.deepEqual(h.writes, [])
  assert.deepEqual(h.deliveries, [])
  h.reads[0].resolve(http('HTTP'))
  await flush()
  assert.equal(h.session.chat.value.title, 'HTTP')
  assert.equal(h.session.reconnecting.value, true)
  h.sources[0].frame(event('live'))
  assert.equal(h.session.reconnecting.value, false)
  assert.deepEqual(h.writes, [['HTTP', h.key.scope], ['live', h.key.scope]])
  assert.deepEqual(h.deliveries, [['reply'], ['reply']])
  assert.deepEqual(h.applied.map(([, change]) => change), [
    { addedMessages: true, source: 'cache' }, { addedMessages: false, source: 'http' }, { addedMessages: false, source: 'live' }
  ])
})

test('live data supersedes a slow cache read and a stale HTTP 404', async t => {
  const h = setup(t)
  h.sources[0].frame(event('live'))
  assert.equal(h.reads[0].signal.aborted, true)
  h.cacheReads[0].resolve(http('cached'))
  h.reads[0].reject(fault(404))
  await flush()
  assert.equal(h.session.chat.value.title, 'live')
  assert.deepEqual(h.terminal, [])
  assert.deepEqual(h.removals, [])
})

test('scope and route changes fence obsolete data, errors and queued control responses', async t => {
  const h = setup(t)
  const control = h.session.controlSnapshot()
  h.key.epoch++
  h.sources[0].error(fault(401))
  h.sources[0].frame(event('obsolete'))
  h.session.reset()
  h.session.connect()
  h.cacheReads[0].resolve(http('obsolete'))
  h.reads[0].resolve(http('obsolete'))
  control(http('obsolete control'))
  assert.equal(h.sources[0].closed, true)
  assert.equal(h.reads[0].signal.aborted, true)
  h.key.id = 'beta'
  h.session.reset()
  h.session.connect()
  h.sources[1].frame(event('obsolete alpha'))
  h.sources[2].frame(event('current', 'beta'))
  await flush()
  assert.deepEqual(h.applied.map(([title]) => title), ['current'])
  assert.deepEqual(h.terminal, [])
})

test('controls do not claim live recovery or overwrite a newer SSE frame', t => {
  const h = setup(t)
  h.session.controlSnapshot()(http('stopped'))
  assert.equal(h.session.chat.value.title, 'stopped')
  assert.equal(h.session.reconnecting.value, true)
  const apply = h.session.controlSnapshot()
  h.sources[0].frame(event('streaming'))
  apply(http('stale control'))
  const message = { ...event('live').messages[0], id: 'accepted' }
  assert.equal(h.session.acceptDelivery(message), true)
  assert.equal(h.session.acceptDelivery(message), false)
  assert.equal(h.session.chat.value.title, 'streaming')
  assert.deepEqual(h.session.savedMessages.value.map(m => m.id), ['reply', 'accepted'])
})

test('deletion closes the connection, evicts its scoped cache and invalidates callbacks', async t => {
  const h = setup(t)
  h.sources[0].frame(snapshotEvent({ chat: null }))
  h.sources[0].error(fault(410))
  h.reads[0].resolve(http('old'))
  await flush()
  assert.equal(h.sources[0].closed, true)
  assert.deepEqual(h.removals, [['alpha', h.key.scope]])
  assert.deepEqual(h.terminal, ['missing'])
  assert.deepEqual(h.writes, [])
})

test('a current authorization failure closes the stream without evicting cached history', t => {
  const h = setup(t)
  h.sources[0].error(fault(401))
  assert.equal(h.sources[0].closed, true)
  assert.deepEqual(h.removals, [])
  assert.deepEqual(h.terminal, ['401'])
})
