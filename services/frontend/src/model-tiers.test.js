import test from 'node:test'
import assert from 'node:assert/strict'
import { convexHull, formatPercent, formatUsdPerMillion, scatterLayout, tierLabelForId } from './model-tiers.js'

test('formats composite prices and percentages cleanly', () => {
  assert.equal(formatUsdPerMillion(0), 'Free')
  assert.equal(formatUsdPerMillion(0.0042), '$0.0042')
  assert.equal(formatUsdPerMillion(0.375), '$0.375')
  assert.equal(formatUsdPerMillion(2.663), '$2.66')
  assert.equal(formatPercent(0.9171), '91.7%')
})

test('resolves tier labels from catalog options or raw tier IDs', () => {
  const options = [{ id: 'tier:copilot:smart', name: 'Smart (GitHub Copilot)' }]
  assert.equal(tierLabelForId('tier:copilot:smart', options), 'Smart (GitHub Copilot)')
  assert.equal(tierLabelForId('tier:openai:genius', []), 'Genius (openai)')
  assert.equal(tierLabelForId('copilot/gpt-6.1-sol', options), null)
})

test('computes convex hull and scatter layout with dedicated Free column', () => {
  const hull = convexHull([[0, 0], [10, 0], [10, 10], [0, 10], [5, 5]])
  assert.equal(hull.length, 4)

  const layout = scatterLayout([
    { composite_usd_per_million: 0, intelligence_index: 6 },
    { composite_usd_per_million: 0.1, intelligence_index: 30 },
    { composite_usd_per_million: 10, intelligence_index: 64 }
  ])
  assert.equal(layout.px(0), layout.freeX)
  assert.ok(layout.px(0.1) >= layout.logLeft)
  assert.ok(layout.px(10) > layout.px(0.1))
  assert.ok(layout.py(64) < layout.py(6))
})
