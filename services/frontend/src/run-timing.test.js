import assert from 'node:assert/strict'
import test from 'node:test'
import { elapsed, stepTiming, timingMarks, waterfall } from './run-timing.js'

const at = seconds => new Date(seconds * 1000).toISOString()
const activity = { kind: 'activity', status: 'completed', scheduled_at: at(5), started_at: at(35), finished_at: at(95), attempt: 2 }

test('retained final attempt is measured without inventing earlier attempts or backoff', () => {
  const timing = stepTiming(activity, 100000)
  assert.equal(timing.elapsed, 90000)
  assert.equal(timing.execution, 60000)
  assert.deepEqual(timingMarks(activity, timing), [
    { from: 5000, to: 35000, kind: 'unclassified' }, { from: 35000, to: 95000, kind: 'work' }
  ])
  assert.equal(stepTiming({ ...activity, attempt: 1 }, 100000).beforeKind, 'queue')
})

test('retrying does not extend a stale attempt and partial finished steps do not run to now', () => {
  const retry = { ...activity, status: 'retrying', finished_at: undefined }
  assert.deepEqual(timingMarks(retry, stepTiming(retry, 40000)), [{ from: 5000, to: 40000, kind: 'unclassified' }])
  assert.equal(stepTiming({ ...retry, status: 'unknown' }, 40000).elapsed, null)
})

test('parallel activities share a clock and active timing stops at the observation', () => {
  const graph = { observed_at: at(8), nodes: [
    { kind: 'workflow', status: 'running', started_at: at(0) },
    { ...activity, attempt: 1, scheduled_at: at(2), started_at: at(3), finished_at: at(7) },
    { ...activity, status: 'running', attempt: 1, scheduled_at: at(2), started_at: at(4), finished_at: null }
  ] }
  const model = waterfall(graph, 90000)
  assert.equal(model.origin, 0)
  assert.equal(model.end, 8000)
  assert.equal(model.rows[1].timing.execution, 4000)
  assert.equal(model.rows[2].timing.execution, 4000)
  assert.equal(elapsed(null), '—')
})
