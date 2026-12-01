import test from 'node:test'
import assert from 'node:assert/strict'
import {
  convexHull,
  formatPercent,
  formatUsd,
  formatUsdPerMillion,
  modelCostPer100,
  modelOutputTokensPerRequest,
  scatterLayout,
  tierLabelForId
} from './model-tiers.js'

test('formats USD per 100 requests, per-million rates and percentages cleanly', () => {
  assert.equal(formatUsd(0), 'Free')
  assert.equal(formatUsdPerMillion(0.0042), '$0.0042')
  assert.equal(formatUsd(0.375), '$0.375')
  assert.equal(formatUsd(2.663), '$2.66')
  assert.equal(formatPercent(0.9171), '91.7%')
})

test('prefers usd_per_100_requests and extracts per-request output token volume', () => {
  assert.equal(modelCostPer100({ usd_per_100_requests: 4.12, composite_usd_per_million: 0.5 }), 4.12)
  assert.equal(modelCostPer100({ composite_usd_per_million: 0.5 }), 0.5)
  assert.equal(modelOutputTokensPerRequest({ tokens_per_100_requests: { output: 230172 } }), 2302)
  assert.equal(modelOutputTokensPerRequest({}), null)
})

test('resolves tier labels from catalog options or raw tier IDs', () => {
  const options = [{ id: 'tier:copilot:smart', name: 'Smart (GitHub Copilot)' }]
  assert.equal(tierLabelForId('tier:copilot:smart', options), 'Smart (GitHub Copilot)')
  assert.equal(tierLabelForId('tier:openai:genius', []), 'Genius (openai)')
  assert.equal(tierLabelForId('copilot/gpt-6.1-sol', options), null)
})

test('computes convex hull and scatter layout from 100-request costs with dedicated Free column', () => {
  const hull = convexHull([[0, 0], [10, 0], [10, 10], [0, 10], [5, 5]])
  assert.equal(hull.length, 4)

  const layout = scatterLayout([
    { usd_per_100_requests: 0, composite_usd_per_million: 0, intelligence_index: 6 },
    { usd_per_100_requests: 0.18, composite_usd_per_million: 0.03, intelligence_index: 30 },
    { usd_per_100_requests: 12.5, composite_usd_per_million: 2.3, intelligence_index: 64 }
  ])
  assert.equal(layout.px(0), layout.freeX)
  assert.ok(layout.px(0.18) >= layout.logLeft)
  assert.ok(layout.px(12.5) > layout.px(0.18))
  assert.ok(layout.py(64) < layout.py(6))
})
