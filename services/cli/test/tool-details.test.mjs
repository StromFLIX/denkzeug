import assert from 'node:assert/strict'
import test from 'node:test'
import { localToolArguments, localToolOutput } from '../src/tool-details.mjs'

test('tool argument previews omit write/edit bodies and arbitrary fields', () => {
  assert.deepEqual(localToolArguments('write', { path: 'note.txt', content: 'private' }), { path: 'note.txt' })
  assert.deepEqual(localToolArguments('edit', { path: 'note.txt', edits: [{ newText: 'private' }] }), { path: 'note.txt' })
  assert.deepEqual(localToolArguments('bash', { command: 'pwd', timeout: 10, extra: 'private' }), { command: 'pwd', timeout: 10 })
  const { command } = localToolArguments('bash', { command: 'a😀'.repeat(800) })
  assert.ok(command.length <= 2000)
  assert.ok(command.isWellFormed())
  assert.match(command, /preview truncated/)
})

test('tool result previews omit non-text blocks, strip ANSI and redact Denkzeug keys before truncation', () => {
  const result = localToolOutput({ content: [
    { type: 'image', data: 'not sent' },
    { type: 'text', text: '\x1b[31mfailed\x1b[0m dz_key_fixture000000000000000000' },
    { type: 'text', text: '😀'.repeat(3000) }
  ], details: { diff: 'not sent' } })
  assert.ok(result.length <= 4000)
  assert.ok(result.isWellFormed())
  assert.match(result, /^failed \[redacted Denkzeug key\]\n/)
  assert.match(result, /preview truncated/)
  assert.doesNotMatch(result, /not sent|dz_key_|\x1b/)
})
