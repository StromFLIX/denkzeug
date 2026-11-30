import test from 'node:test'
import assert from 'node:assert/strict'
import { activitySummary } from './components/settings/activity-summary.js'

test('activity describes run outcome and links the run rather than guessing a workflow', () => {
  assert.deepEqual(activitySummary({ kind: 'run.finished', workflow: 'weekly report', workflow_id: 'run/123', status: 'COMPLETED' }), {
    title: 'Workflow run finished', resource: 'weekly report', outcome: 'Completed', link: '/runs/run%2F123'
  })
})
test('activity distinguishes failed replies and sign-in requests from success', () => {
  assert.equal(activitySummary({ kind: 'chat.answered', chat_id: 'alpha', ok: false }).outcome, 'Failed')
  assert.equal(activitySummary({ kind: 'mcp.oauth.requested', server: 'GitHub' }).outcome, null)
  assert.equal(activitySummary({ kind: 'mcp.server.test', server: 'GitHub', ok: true }).outcome, 'Succeeded')
})
test('removed resources are not given broken links; unknown events remain readable', () => {
  assert.equal(activitySummary({ kind: 'chat.deleted', chat_id: 'alpha' }).link, null)
  assert.equal(activitySummary({ kind: 'new.event_type' }).title, 'New event type')
  assert.equal(activitySummary({ kind: 'new.event_type' }).resource, 'Instance')
})
