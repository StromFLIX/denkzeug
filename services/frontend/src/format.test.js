import { test } from 'node:test'
import assert from 'node:assert/strict'
import { avatarStyle, fullTime, initials, runStatusLabel, runTriggerLabel } from './format.js'

test('agent and session initials preserve graphemes and use the first and last name', () => {
  assert.equal(initials('Jo'), 'JO')
  assert.equal(initials('Jane Mary Doe'), 'JD')
  assert.equal(initials('👩‍💻 Ada'), '👩‍💻A')
  assert.equal(initials('张三'), '张三')
  assert.equal(initials(null), '?')
  assert.equal(initials('   '), '?')
})

test('run times use the same local format for Unix seconds and server ISO timestamps', () => {
  const expected = new Date('2023-11-14T22:13:20Z').toLocaleString()
  assert.equal(fullTime(1700000000), expected)
  assert.equal(fullTime('2023-11-14T23:13:20+01:00'), expected)
  assert.equal(fullTime(0), new Date(0).toLocaleString())
  for (const value of [undefined, null, '', 'not a date']) assert.equal(fullTime(value), '')
})

test('run lists and details use the same status and trigger labels', () => {
  assert.equal(runStatusLabel('TIMED_OUT'), 'Timed out')
  assert.equal(runStatusLabel('completed'), 'Completed')
  assert.equal(runStatusLabel(null), 'Unknown')
  assert.equal(runTriggerLabel('schedule'), 'Scheduled')
  assert.equal(runTriggerLabel('self_heal'), 'Self-heal')
  assert.equal(runTriggerLabel('manual'), 'Manual')
  assert.equal(runTriggerLabel(null), '—')
})

test('generated identity colors stay in the shared brand roles', () => {
  for (const id of ['research', 'coding', 'writing', 'personal', 'a', 'b', 'c']) {
    assert.match(avatarStyle(id).color, /^var\(--(agent|session|workflow)-color\)$/)
  }
})
