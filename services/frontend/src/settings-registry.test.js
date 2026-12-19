import { test } from 'node:test'
import assert from 'node:assert/strict'
import { canonicalSettingsLocation, findSettingsSection, memberSettingKeys, SETTINGS_GROUPS, SETTINGS_SECTIONS, settingsDestinationFor, settingsLocation, settingsPath } from './settings-registry.js'

const resolve = (tab, hash = '', query = {}, destination = '') => canonicalSettingsLocation({ params: { tab, destination }, hash, query })

test('Settings has one map of categories, destinations, and member access', () => {
  assert.deepEqual(SETTINGS_GROUPS, ['Account & access', 'Preferences', 'Build & connect', 'Run & manage'])
  assert.equal(SETTINGS_SECTIONS.length, new Set(SETTINGS_SECTIONS.map(item => item.key)).size)
  assert.deepEqual([...memberSettingKeys].sort(), ['account', 'agents', 'api-keys', 'appearance', 'apps', 'cli', 'usage', 'workspace'])
  for (const section of SETTINGS_SECTIONS) {
    assert.equal(findSettingsSection(section.key), section)
    const childKeys = new Set((section.destinations || []).map(item => item.key))
    assert.equal(childKeys.size, (section.destinations || []).length)
    for (const child of section.destinations || []) {
      assert.equal(resolve(section.key, '', {}, child.key), undefined)
      for (const id of [child.anchor, ...child.targets].filter(Boolean)) {
        assert.equal(settingsDestinationFor(section, id), child)
        assert.equal(settingsLocation(section, id).path, settingsPath(section.key, child.key))
      }
    }
  }
})

test('legacy Settings bookmarks route to their new page without losing query state', () => {
  const cases = [
    ['account', '#account-sessions', {}, '/settings/account/devices'],
    ['agents', '#profile-image', { edit: 'agent-1' }, '/settings/agents/saved-agents', '#profile-image'],
    ['agents', '#available-models', {}, '/settings/agents/providers', '#available-models'],
    ['agents', '#agent-sets', {}, '/settings/agents/runtime'],
    ['projects', '', { github: 'pending' }, '/settings/projects/connections', ''],
    ['projects', '#worktree-retention', {}, '/settings/projects/retention', '#worktree-retention'],
    ['packages', '', { source: 'npm:example@1' }, '/settings/packages/discover', ''],
    ['storage', '#storage-retention', {}, '/settings/storage/limits', '#storage-retention'],
    ['appearance', '#token-surface-app', { 'safe-appearance': '1' }, '/settings/appearance/customize', '#token-surface-app']
  ]
  for (const [tab, hash, query, path, target] of cases) {
    const next = resolve(tab, hash, query)
    assert.equal(next.path, path)
    assert.equal(next.hash || '', target || '')
    assert.deepEqual(next.query, query)
    assert.equal(next.replace, true)
  }
  assert.equal(resolve('storage', '#storage-outputs', {}, 'limits').path, '/settings/storage/outputs')
  assert.equal(resolve('appearance', '', { 'safe-appearance': '1' }), undefined)
  assert.equal(resolve('unknown').path, '/settings')
  assert.equal(resolve('account', '', {}, 'unknown').path, '/settings/account')
  assert.equal(resolve('account', '#%malformed'), undefined)
})
