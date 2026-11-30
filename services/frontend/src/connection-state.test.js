import test from 'node:test'
import assert from 'node:assert/strict'
import { mcpConnectionState, modelConnectionState, checkedAt } from './connection-state.js'
import { createConnectionRequests } from './components/settings/connection-requests.js'

test('authoritative writes invalidate older reads without cancelling unrelated writes', () => {
  let scope = 'account-a'
  const requests = createConnectionRequests(() => scope)
  const read = requests.capture('load'), write = requests.capture('mutation')
  requests.invalidate('load')
  assert.equal(read(), false)
  assert.equal(write(), true)
  const newer = requests.capture('load')
  assert.equal(newer(), true)
  scope = 'account-b'
  assert.equal(newer(), false)
  assert.equal(write(), false)
  const current = requests.capture('load')
  requests.dispose()
  assert.equal(current(), false)
})

test('MCP counts and CLI configuration alone do not prove readiness', () => {
  assert.match(mcpConnectionState({ tool_count: 5 }).label, /Unknown/)
  assert.equal(mcpConnectionState({ oauth: { mode: 'cli', status: 'reauth_required' } }).label, 'Sign-in required')
  assert.equal(mcpConnectionState({ oauth: { status: 'storage_unavailable' } }).label, 'Check failed')
})
test('MCP successful empty-tool probe is ready, but gateway-held token refusal is unknown', () => {
  assert.equal(mcpConnectionState({}, { ok: true, status: 200 }).label, 'Ready')
  assert.match(mcpConnectionState({}, { ok: true, status: 401 }).label, /Unknown/)
  assert.equal(mcpConnectionState({}, null, { count: 1 }).label, 'Ready')
  assert.equal(mcpConnectionState({}, { ok: false }, { count: 5 }).label, 'Check failed')
})
test('provider discovery, credentials and tests are distinct evidence', () => {
  assert.equal(modelConnectionState({ credential: { mode: 'stored' } }).label, 'Not checked')
  assert.equal(modelConnectionState({ discovery: { ok: false } }).label, 'Discovery failed')
  assert.equal(modelConnectionState({ discovery: { ok: true } }).label, 'Models discovered')
  assert.equal(modelConnectionState({ discovery: { ok: true } }, { ok: false }).label, 'Test failed')
  assert.equal(modelConnectionState({}, { ok: true }).label, 'Test passed')
  assert.equal(checkedAt(0), 'Not checked on this page')
})
