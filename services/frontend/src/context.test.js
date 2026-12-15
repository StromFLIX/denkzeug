import assert from 'node:assert/strict'
import { test } from 'node:test'
import { contextMeter, latestContext, modelContextWindow } from './context.js'

const context = { model: 'test/model', tokens: 4600, source: 'provider' }
const messages = [{ role: 'assistant', content: 'x', meta: { context } }]

test('model windows are token limits, unaffected by character budgets or history overrides', () => {
  const catalog = { default_model: 'test/model', models: [{ id: 'test/model', context_length: 10000 }], context: { override: 5 } }
  assert.equal(modelContextWindow(catalog, ''), 10000)
  assert.equal(modelContextWindow(catalog, 'unknown'), null)
  assert.equal(modelContextWindow({ models: [{ id: 'bad', context_length: 0 }] }, 'bad'), null)
})

test('live usage replaces previous usage, including after compaction', () => {
  assert.equal(latestContext(messages, null, context.model), context)
  const smaller = { ...context, tokens: 1000 }
  assert.equal(latestContext(messages, { context: smaller }, context.model), smaller)
  assert.equal(latestContext(messages, { context: null }, context.model), null)
  assert.equal(latestContext(messages, null, 'another/model'), null)
  assert.equal(latestContext([...messages, { role: 'assistant', meta: {} }], null, context.model), null)
  assert.equal(latestContext([], null, context.model), null)
})

test('meter shows actual token percentage and explains what was measured', () => {
  const meter = contextMeter(context, 10000)
  assert.equal(meter.label, '46% context')
  assert.equal(meter.width, 46)
  assert.equal(meter.usage, '4,600 of 10,000 tokens')
  assert.equal(meter.limit, '10,000 tokens')
  const overflow = contextMeter({ tokens: 11000 }, 10000)
  assert.equal(overflow.label, '110% context')
  assert.equal(overflow.width, 100)
})

test('unknown usage or window never becomes a fake zero percent', () => {
  assert.deepEqual(contextMeter(null, 10000), {
    label: 'Context unknown', usage: null, limit: '10,000 tokens', percent: null, width: 0
  })
  assert.equal(contextMeter(null, null).width, 0)
  assert.deepEqual(contextMeter(context, null), {
    label: '4,600 tokens', usage: '4,600 tokens', limit: null, percent: null, width: 0
  })
})

test('model tiers resolve windows and match primary, fallback, and recorded tier selections', () => {
  const catalog = {
    default_model: 'tier:copilot:genius',
    models: [
      { id: 'copilot/gpt-6.2-sol', context_length: 1050000 },
      { id: 'copilot/gemini-4-neon', context_length: 1048576 },
      { id: 'copilot/claude-haiku-5.5', context_length: 1000000 }
    ],
    model_tiers: [
      {
        id: 'tier:copilot:genius',
        primary_model: 'copilot/gpt-6.2-sol',
        fallback_models: ['copilot/gemini-4-neon'],
        context_length: 1050000
      },
      {
        id: 'tier:copilot:general',
        primary_model: 'copilot/claude-haiku-5.5',
        fallback_models: ['copilot/gemini-4-neon']
      }
    ]
  }
  assert.equal(modelContextWindow(catalog, ''), 1050000)
  assert.equal(modelContextWindow(catalog, 'tier:copilot:genius'), 1050000)
  assert.equal(modelContextWindow(catalog, 'tier:copilot:general'), 1000000)

  const primaryCtx = { model: 'copilot/gpt-6.2-sol', tokens: 210000, source: 'provider' }
  const fallbackCtx = { model: 'copilot/gemini-4-neon', tokens: 126093, source: 'provider' }
  const rotatedCtx = { model: 'copilot/gpt-6.1-sol', tokens: 100000, source: 'provider' }

  // Active turn matches via catalog tier primary/fallbacks and via turn model_tier.selection
  assert.equal(latestContext([], { context: primaryCtx }, 'tier:copilot:genius', catalog), primaryCtx)
  assert.equal(latestContext([], { context: fallbackCtx }, 'tier:copilot:genius', catalog), fallbackCtx)
  assert.equal(
    latestContext([], { context: rotatedCtx, model_tier: { selection: 'tier:copilot:genius' } }, 'tier:copilot:genius', null),
    rotatedCtx
  )

  // Saved message matches its recorded tier selection even if catalog rotated, and clears on tier switch
  const tierMessages = [{
    role: 'assistant',
    content: 'done',
    meta: { context: fallbackCtx, model_tier: { selection: 'tier:copilot:genius' } }
  }]
  assert.equal(latestContext(tierMessages, null, 'tier:copilot:genius', catalog), fallbackCtx)
  assert.equal(latestContext(tierMessages, null, 'tier:copilot:general', catalog), null)
  assert.equal(latestContext(tierMessages, null, 'copilot/gemini-4-neon', catalog), fallbackCtx)
  assert.equal(latestContext(tierMessages, null, 'copilot/claude-haiku-5.5', catalog), null)
})
