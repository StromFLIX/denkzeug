import test from 'node:test'
import assert from 'node:assert/strict'
import { groupTierOptions, TIER_META } from './model-tiers.js'

test('tier picker groups by serving provider in level order and hides disabled choices', () => {
  const options = [
    { id: 'tier:copilot:genius', integration: 'copilot', gateway: 'GitHub Copilot', tier: 'genius' },
    { id: 'tier:openai:smart', integration: 'openai', gateway: 'OpenAI', tier: 'smart' },
    { id: 'tier:copilot:cheap', integration: 'copilot', gateway: 'GitHub Copilot', tier: 'cheap', available: false },
    { id: 'tier:copilot:smart', integration: 'copilot', gateway: 'GitHub Copilot', tier: 'smart' },
    { id: 'tier:openai:cheap', integration: 'openai', gateway: 'OpenAI', tier: 'cheap', disabled_reason: 'dominated' }
  ]
  const groups = groupTierOptions(options)
  assert.equal(groups.length, 2)
  assert.deepEqual(groups[0].options.map(o => o.tier), ['smart', 'genius'])
  assert.deepEqual(groups[1].options.map(o => o.tier), ['smart'])
  assert.equal(groupTierOptions(options, 'OpenAI').length, 1)
  assert.equal(groupTierOptions(options, 'unmatched').length, 0)
  assert.ok(Object.values(TIER_META).every(tier => tier.color.startsWith('var(--')))
})
