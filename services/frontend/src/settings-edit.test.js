import { test } from 'node:test'
import assert from 'node:assert/strict'
import { agentDraftChanges, agentEditorSection, leavingSettingsPane, settingsSnapshot } from './settings-edit.js'
import { searchSettings } from './settings-registry.js'

test('renamed categories retain searchable General and MCP aliases', () => {
  assert.ok(searchSettings('general model').some(item => item.id === 'default-model'))
  assert.ok(searchSettings('MCP servers tools').some(item => item.section.key === 'mcp'))
})
test('settings snapshots are stable without confusing explicit null and empty selections', () => {
  assert.equal(settingsSnapshot({ model: 'a', tools: null }), settingsSnapshot({ tools: null, model: 'a' }))
  assert.notEqual(settingsSnapshot({ tools: null }), settingsSnapshot({ tools: [] }))
  assert.notEqual(settingsSnapshot({}), settingsSnapshot({ model: 'a' }))
})
test('settings section and hash navigation preserves drafts; leaving the category does not', () => {
  const from = { name: 'settings', params: { tab: 'agents' }, query: { edit: 'a' }, hash: '#agent-config-model' }
  assert.equal(leavingSettingsPane({ ...from, hash: '#agent-config-tools' }, from), false)
  assert.equal(leavingSettingsPane({ ...from, query: { edit: 'b' } }, from), false)
  assert.equal(leavingSettingsPane({ ...from, params: { tab: 'general' } }, from), true)
  assert.equal(leavingSettingsPane({ name: 'chats' }, from), true)
})
test('agent deep links map to the focused editor sections', () => {
  for (const [id, section] of [['profile-name', 'identity'], ['profile-prompt', 'identity'], ['agent-config-model', 'model'], ['agent-config-reasoning', 'model'], ['agent-config-projects', 'access'], ['agent-config-tools', 'access'], ['profile-subagents', 'delegation'], ['agent-dream-text', 'delegation'], ['agent-config-agent', 'advanced'], ['agent-extensions', 'advanced']]) assert.equal(agentEditorSection(id), section)
})
test('agent review distinguishes inheritance, empty restrictions and reordered subagent membership', () => {
  const before = { name: 'Reviewer', config: {}, allowed_subagents: ['b', 'a'] }
  assert.deepEqual(agentDraftChanges(before, { ...before, allowed_subagents: ['a', 'b'] }), [])
  const changes = agentDraftChanges(before, { ...before, config: { model: 'global-model', tools: [] }, allowed_subagents: [] })
  assert.deepEqual(changes.map(item => item.key), ['model', 'tools', 'allowed_subagents'])
  assert.equal(changes[0].inheritedBefore, true)
  assert.equal(changes[0].inheritedAfter, false)
  assert.deepEqual(changes[1].after, [])
})
