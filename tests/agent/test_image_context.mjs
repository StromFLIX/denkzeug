import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  createImageContextProjector,
  knownModelMaxImages,
  OMITTED_IMAGE_NOTICE,
  parseTooManyImagesLimit,
  TEXT_ONLY_IMAGE_NOTICE,
} from '../../images/pi-base/image-context.mjs'

const img = (id) => ({ type: 'image', mimeType: 'image/png', data: `img-${id}` })
const txt = (text) => ({ type: 'text', text })
const userMsg = (id, images = [], ts = 1000) => ({
  role: 'user',
  timestamp: ts,
  content: [txt(`user-${id}`), ...images],
})
const assistantCall = (callId) => ({
  role: 'assistant',
  content: [{ type: 'toolCall', id: callId, name: 'read', arguments: {} }],
})
const toolMsg = (callId, images = []) => ({
  role: 'toolResult',
  toolCallId: callId,
  toolName: 'read',
  content: [txt(`Read image ${callId}`), ...images],
})

function activeImageIds(messages) {
  return messages.flatMap((m) =>
    Array.isArray(m.content) ? m.content.filter((p) => p.type === 'image').map((p) => p.data) : [],
  )
}

test('knownModelMaxImages applies hard cap only to text-only and Copilot Gemini routes', () => {
  assert.equal(knownModelMaxImages('copilot/gemini-4-carbon'), 10)
  assert.equal(knownModelMaxImages('copilot/gemini-3.8-flash'), 10)
  assert.equal(knownModelMaxImages('copilot/gpt-6.1-sol'), Infinity)
  assert.equal(knownModelMaxImages('copilot/claude-sonnet-5.5'), Infinity)
  assert.equal(knownModelMaxImages('google/gemini-2.5-pro'), Infinity)
  assert.equal(knownModelMaxImages('copilot/gpt-6.1-sol', { supportsImages: false }), 0)
})

test('parseTooManyImagesLimit extracts exact limits across provider error formats', () => {
  assert.equal(
    parseTooManyImagesLimit('400: {"message":"too many images: maximum allowed for model gemini-4-carbon is 10, got 15","code":"invalid_request_body"}'),
    10,
  )
  assert.equal(parseTooManyImagesLimit('Invalid request: at most 5 images are allowed per request'), 5)
  assert.equal(parseTooManyImagesLimit('Clef accepts at most 4 images for model-x, got 7'), 4)
  assert.equal(parseTooManyImagesLimit('400 too many images in request'), -1)
  assert.equal(parseTooManyImagesLimit('400 invalid_request_body: malformed tool schema'), null)
  assert.equal(parseTooManyImagesLimit('429 too many requests'), null)
})

test('uncapped vision models return undefined so Pi preserves exact KV-cache prefixes', () => {
  const projector = createImageContextProjector({ env: { AGENT_MODEL: 'copilot/gpt-6.1-sol' } })
  const messages = [
    userMsg(1, [img(1)], 1),
    ...Array.from({ length: 15 }, (_, i) => toolMsg(`call-${i + 2}`, [img(i + 2)])),
  ]
  assert.equal(projector.project(messages, { id: 'copilot/gpt-6.1-sol', input: ['text', 'image'] }), undefined)
})

test('text-only models strip all images and append text-only notice without mutating input', () => {
  const projector = createImageContextProjector({ env: { NAUTIONETTE_MODEL_IMAGES: 'false' } })
  const messages = [userMsg(1, [img(1)], 1), toolMsg('call-1', [img(2)])]
  const snapshot = JSON.stringify(messages)
  const projected = projector.project(messages, { id: 'text-only', input: ['text'] })
  assert.equal(JSON.stringify(messages), snapshot)
  assert.deepEqual(activeImageIds(projected), [])
  assert.ok(projected[0].content.some((p) => p.text === TEXT_ONLY_IMAGE_NOTICE))
  assert.ok(projected[1].content.some((p) => p.text === TEXT_ONLY_IMAGE_NOTICE))
})

test('batch hysteresis evicts to low-water mark once and keeps prefix frozen on subsequent steps', () => {
  const projector = createImageContextProjector()
  const gemini = { id: 'copilot/gemini-4-carbon', input: ['text', 'image'] }
  const gpt = { id: 'copilot/gpt-6.1-sol', input: ['text', 'image'] }
  const history = [userMsg('start', [], 10)]

  // Steps 1..10: within Gemini's 10-image limit -> undefined (zero prefix mutation)
  for (let i = 1; i <= 10; i++) {
    history.push(assistantCall(`shot-${i}`), toolMsg(`shot-${i}`, [img(i)]))
    assert.equal(projector.project(history, gemini), undefined, `step ${i} must not touch context`)
  }

  // Step 11: crosses 10 -> batch evicts oldest 6 down to ceil(10 / 2) = 5 (keeps 7..11)
  history.push(assistantCall('shot-11'), toolMsg('shot-11', [img(11)]))
  const step11 = projector.project(history, gemini)
  assert.deepEqual(activeImageIds(step11), ['img-7', 'img-8', 'img-9', 'img-10', 'img-11'])
  assert.ok(step11[2].content.some((p) => p.text === OMITTED_IMAGE_NOTICE))

  // Steps 12..16: omitted prefix (1..6) stays pinned! Prefix messages [0..step11.length-1] stay identical!
  let previousProjected = step11
  for (let i = 12; i <= 16; i++) {
    const prevLen = previousProjected.length
    history.push(assistantCall(`shot-${i}`), toolMsg(`shot-${i}`, [img(i)]))
    const current = projector.project(history, gemini)
    assert.deepEqual(
      current.slice(0, prevLen),
      previousProjected,
      `step ${i} must keep earlier projected messages byte-identical for KV cache reuse`,
    )
    previousProjected = current
  }
  assert.deepEqual(activeImageIds(previousProjected), [
    'img-7', 'img-8', 'img-9', 'img-10', 'img-11', 'img-12', 'img-13', 'img-14', 'img-15', 'img-16',
  ])

  // Step 17: hits 11 active again -> second batch eviction down to 5 (keeps 13..17)
  history.push(assistantCall('shot-17'), toolMsg('shot-17', [img(17)]))
  const step17 = projector.project(history, gemini)
  assert.deepEqual(activeImageIds(step17), ['img-13', 'img-14', 'img-15', 'img-16', 'img-17'])

  // Switching back to uncapped GPT still sees all 17 original images untouched!
  assert.equal(projector.project(history, gpt), undefined)
  assert.equal(activeImageIds(history).length, 17)
})

test('parallel tool batch and current user attachments up to maxImages are preserved above ceil(max/2)', () => {
  const projector = createImageContextProjector()
  const gemini = { id: 'copilot/gemini-4-carbon', input: ['text', 'image'] }
  const history = [
    userMsg('u1', [img(1), img(2)], 1),
    assistantCall('old-1'),
    toolMsg('old-1', [img(3), img(4), img(5)]),
    // Latest parallel tool batch has 8 screenshots -> total 13 (> 10).
    // Should keep all 8 from the latest batch (not clamp down to 5)!
    assistantCall('batch'),
    ...Array.from({ length: 8 }, (_, i) => toolMsg(`batch-${i}`, [img(6 + i)])),
  ]
  const projected = projector.project(history, gemini)
  assert.deepEqual(activeImageIds(projected), [
    'img-6', 'img-7', 'img-8', 'img-9', 'img-10', 'img-11', 'img-12', 'img-13',
  ])
})

test('reactive error learning ratchets unknown model caps, while rejecting unsendable new user attachments', () => {
  const projector = createImageContextProjector()
  const custom = { id: 'custom/vision', input: ['text', 'image'] }
  const history = [
    userMsg('u1', [img(1), img(2), img(3)], 1),
    assistantCall('t1'),
    toolMsg('t1', [img(4), img(5), img(6)]),
    userMsg('u2', [img(7)], 2),
  ]
  assert.equal(projector.project(history, custom), undefined)

  const learned = projector.recordTooManyImagesError(
    '400: {"message":"too many images: maximum allowed for model custom/vision is 4, got 7"}',
    history,
    custom,
  )
  assert.deepEqual(learned, { recoverable: true, limit: 4, previousActive: 7 })
  const projected = projector.project(history, custom)
  // Low-water mark for limit 4 is max(ceil(4/2)=2, latestStep=1) = 2 -> keeps img-6, img-7
  assert.deepEqual(activeImageIds(projected), ['img-6', 'img-7'])

  // If the brand-new user message alone has 4 images and provider cap is 2 -> not recoverable silently
  const freshOverBudget = [userMsg('u3', [img(1), img(2), img(3), img(4)], 3)]
  const unrecoverable = projector.recordTooManyImagesError(
    'Invalid request: at most 2 images allowed',
    freshOverBudget,
    { id: 'strict/two-max', input: ['text', 'image'] },
  )
  assert.deepEqual(unrecoverable, { recoverable: false, limit: 2, latestUserImages: 4 })
})
