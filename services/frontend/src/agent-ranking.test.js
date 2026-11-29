import test from 'node:test'
import assert from 'node:assert/strict'
import { sortAgents, topAgents } from './agent-ranking.js'

const agent = (id, name) => ({ id, name })

test('sortAgents ranks by 7-day usage descending, then name and id', () => {
  const list = [agent('b', 'Beta'), agent('a', 'Alpha'), agent('c', 'Gamma'), agent('d', 'Alpha')]
  const usage = { b: 5, c: 12, a: 5 }
  assert.deepEqual(sortAgents(list, { order: 'usage', usage }).map(x => x.id), ['c', 'a', 'b', 'd'])
  assert.deepEqual(sortAgents(list, { order: 'name', usage }).map(x => x.id), ['a', 'd', 'b', 'c'])
})

test('topAgents returns at most 5 agents and surfaces an active agent outside the top 5', () => {
  const list = Array.from({ length: 7 }, (_, i) => agent(`a${i + 1}`, `Agent ${i + 1}`))
  const usage = { a1: 20, a2: 15, a3: 10, a4: 8, a5: 6, a6: 2, a7: 1 }
  assert.deepEqual(topAgents(list, { usage }).map(x => x.id), ['a1', 'a2', 'a3', 'a4', 'a5'])
  assert.deepEqual(topAgents(list, { usage, activeId: 'a7' }).map(x => x.id), ['a1', 'a2', 'a3', 'a4', 'a7'])
  // Active agent already in top 5 keeps exact order without moving.
  assert.deepEqual(topAgents(list, { usage, activeId: 'a3' }).map(x => x.id), ['a1', 'a2', 'a3', 'a4', 'a5'])
  // Unknown activeId does not mutate the top 5.
  assert.deepEqual(topAgents(list, { usage, activeId: 'removed' }).map(x => x.id), ['a1', 'a2', 'a3', 'a4', 'a5'])
})
