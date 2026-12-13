import assert from 'node:assert/strict'
import { test } from 'node:test'
import { api, ApiError, auth, chatStream, liveEvents, server } from './api.js'
import { snapshotEvent } from '../tests/sse-fixture.js'

globalThis.localStorage = { getItem: () => null }

test('structured storage errors retain their code, exact usage and actual settings link', async t => {
  const detail = { code: 'output_storage_limit_exceeded', message: 'The instance output storage limit would be exceeded.', used_bytes: 1024, limit_bytes: 2048, requested_bytes: 4096, settings_url: 'https://app.example/settings/storage' }
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail }, { status: 413 }))
  await assert.rejects(api.outputStorage(), error => {
    assert.ok(error instanceof ApiError)
    assert.equal(error.status, 413)
    assert.equal(error.message, detail.message)
    assert.deepEqual(error.detail, detail)
    return true
  })
})

test('ordinary string errors stay readable and retain their HTTP status', async t => {
  t.mock.method(globalThis, 'fetch', async () => Response.json({ detail: 'Storage service unavailable' }, { status: 503 }))
  await assert.rejects(api.outputStorage(), error => error.message === 'Storage service unavailable' && error.status === 503)
})

test('storage deletion always sends the reviewed plan ID and explicit confirmation', async t => {
  const requests = []
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    requests.push({ path, ...options })
    return Response.json({ deleted_revisions: 2 })
  })
  assert.deepEqual(await api.deleteStoredOutputs('a'.repeat(32)), { deleted_revisions: 2 })
  assert.equal(requests[0].path, '/api/settings/storage/cleanup')
  assert.equal(requests[0].method, 'POST')
  assert.deepEqual(JSON.parse(requests[0].body), { plan_id: 'a'.repeat(32), confirm: true })
})

test('API key helpers use authenticated routes, encoded IDs and exact mutation bodies', async t => {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (path, options) => { calls.push({ path, ...options }); return Response.json({ ok: true }) })
  const payload = { name: 'Report', expires_at: 1234, grants: [{ scope: 'workflows:run', resources: ['immutable-id'] }] }
  await api.tokenCatalog(); await api.tokens(); await api.createToken(payload)
  await api.rotateToken('key/id'); await api.revokeToken('key/id')
  await api.tokenRequests('key/id', 50, 50); await api.tokenUsage('key/id')
  await api.workflowWebhookToken('workflow/name')
  assert.deepEqual(calls.map(call => call.path), ['/api/tokens/catalog', '/api/tokens', '/api/tokens', '/api/tokens/key%2Fid/rotate', '/api/tokens/key%2Fid', '/api/tokens/key%2Fid/requests?offset=50&limit=50', '/api/tokens/key%2Fid/usage', '/api/workflows/workflow%2Fname/webhook-token'])
  assert.equal(calls[2].method, 'POST'); assert.deepEqual(JSON.parse(calls[2].body), payload)
  assert.equal(calls[3].method, 'POST'); assert.equal(calls[4].method, 'DELETE')
  assert.equal(calls[7].method, 'POST'); assert.deepEqual(JSON.parse(calls[7].body), { days: 7 })
  assert.ok(calls.every(call => call.credentials === 'same-origin'))
})

test('never-expiring API keys and workflow tokens send explicit null, not zero or defaults', async t => {
  const calls = []
  t.mock.method(globalThis, 'fetch', async (path, options) => { calls.push({ path, ...options }); return Response.json({ ok: true }) })
  await api.workflowWebhookToken('workflow/name', null)
  await api.createToken({ name: 'Permanent', expires_at: null, grants: [{ scope: 'profile:read', resources: null }] })
  assert.deepEqual(JSON.parse(calls[0].body), { days: null })
  assert.equal(JSON.parse(calls[1].body).expires_at, null)
  assert.ok(calls.every(call => call.method === 'POST'))
})

test('chat submission sends the queue request and rejects mismatched acknowledgements', async t => {
  const calls = []
  const message = { id: 'draft', chat_id: 'a/b', role: 'user', content: 'hello', created_at: 1, meta: {} }
  const ack = { message, turn_id: message.id }
  let response = { ...ack, turn_id: 'another' }
  t.mock.method(globalThis, 'fetch', async (path, options) => {
    calls.push({ path, ...options })
    return Response.json(response, { status: 202 })
  })
  const send = () => api.sendMessage('a/b', 'hello', 'draft', undefined, [{ id: 'image' }])
  await assert.rejects(send, { status: 502 })
  response = ack
  assert.deepEqual(await send(), ack)
  assert.equal(calls[0].path, '/api/chats/a%2Fb/messages')
  assert.equal(calls[0].headers.Accept, 'application/json')
  assert.deepEqual(JSON.parse(calls[0].body), { text: 'hello', message_id: 'draft', attachment_ids: ['image'], queue: true })
})

test('web streams stay same-origin without URL secrets and ignore malformed frames', async t => {
  const storage = new Map(), sources = [], probes = [], snapshots = [], events = [], errors = []
  const previous = { localStorage: globalThis.localStorage, EventSource: globalThis.EventSource }
  globalThis.localStorage = { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) }
  globalThis.EventSource = class extends EventTarget {
    readyState = 0
    constructor (url) { super(); this.url = url; sources.push(this) }
    close () { this.readyState = 2 }
  }
  t.after(() => Object.assign(globalThis, previous))
  t.mock.timers.enable({ apis: ['setTimeout'] })
  t.mock.method(globalThis, 'fetch', (url, options) => {
    probes.push({ url, ...options })
    return new Promise(() => {})
  })
  server.url = 'https://old.example/'
  auth.token = 'old+token&secret'
  const chat = chatStream('a/b', data => snapshots.push(data), error => errors.push(error))
  const global = liveEvents(event => events.push(event), error => errors.push(error))
  t.after(() => { chat.close(); global.close() })
  assert.equal(sources[0].url, '/api/chats/a%2Fb/stream')
  assert.equal(server.url, '')
  const message = { id: 'answer', role: 'assistant', content: 'answer', meta: { future: { value: 1 } } }
  const valid = snapshotEvent({ chat: { id: 'a/b', title: 'Chat' }, messages: [message] })
  const emit = (index, payload) => sources[index].onmessage({ data: JSON.stringify(payload) })
  sources[0].onmessage({ data: '{' })
  emit(0, null)
  emit(0, { ...valid, chat: { ...valid.chat, id: 'wrong-chat' } })
  emit(0, { ...valid, chat: null }) // Not a terminal frame: still has messages.
  emit(0, { ...valid, messages: [null] })
  emit(0, { ...valid, messages: [{ ...valid.messages[0], meta: { outputs: [null] } }] })
  emit(0, snapshotEvent({ chat: valid.chat, active_turn: { id: 'answer', steps: [{ kind: 'text' }] } }))
  emit(1, { kind: [] })
  emit(1, { kind: 'connected', account_id: 42 })
  assert.deepEqual(snapshots, [])
  assert.deepEqual(events, [])
  const deleted = snapshotEvent({ chat: null })
  emit(0, valid)
  emit(0, deleted)
  const future = { kind: 'future.event', at: 10, extension: { value: 2 } }
  emit(1, { kind: 'connected' })
  emit(1, future)
  assert.deepEqual(snapshots, [valid, deleted])
  assert.deepEqual(events, [{ kind: 'connected' }, future])
  sources[0].onerror()
  server.url = 'https://new.example'
  auth.token = 'new-token'
  t.mock.timers.tick(1000)
  assert.equal(probes.length, 1)
  assert.equal(probes[0].url, '/api/chats/a%2Fb/stream')
  assert.equal(probes[0].method, 'HEAD')
  assert.deepEqual(probes[0].headers, {})
  assert.equal(probes[0].credentials, 'same-origin')
  assert.equal(probes[0].cache, 'no-store')
  chat.close()
  assert.equal(probes[0].signal.aborted, true)
})
