import { test, expect } from './account-fixture.js'
import { mockDesign } from './design-fixture.js'
import { createSSEFixture, snapshotFrame } from './sse-fixture.js'

async function fixture (context, { failure = false, chatId = 'alpha' } = {}) {
  const state = await mockDesign(context, { chatId })
  const sse = await createSSEFixture(context)
  state.branches = []
  state.data.chat.message_count = state.data.messages.length
  const branch = {
    chat: { ...state.data.chat, id: 'branched', title: 'Branch: Design review', parent_chat_id: chatId, parent_chat_title: 'Design review' },
    messages: structuredClone(state.data.messages).map(message => ({ ...message, id: `branch-${message.id}` })),
    active_turn: null, outputs: []
  }
  await context.route('**/api/chats', route => route.fulfill({ json: { chats: [state.data.chat, ...state.branches] } }))
  await context.route(`**/api/chats/${chatId}/branch`, async route => {
    state.branchCalls = (state.branchCalls || 0) + 1
    if (failure) return route.fulfill({ status: 409, json: { detail: 'Wait for the active agent to finish before branching' } })
    state.branches.push(branch.chat)
    return route.fulfill({ json: branch.chat })
  })
  await context.route('**/api/chats/branched', route => route.fulfill({ json: branch }))
  await context.route('**/api/chats/branched/stream', route => sse(route, () => snapshotFrame(branch)))
  await context.route('**/api/chats/branched/read-state', route => route.fulfill({ json: branch.chat }))
  await context.route('**/api/chats/branched/messages', route => {
    const payload = route.request().postDataJSON()
    state.sent.push(payload)
    const message = { id: payload.message_id, chat_id: 'branched', role: 'user', content: payload.text, meta: {}, created_at: Date.now() / 1000 }
    branch.messages.push(message)
    return route.fulfill({ status: 202, json: { message, turn_id: payload.message_id } })
  })
  return state
}

for (const width of [1440, 390]) {
  test(`branch chat opens an independent conversation with a parent link at ${width}px`, async ({ page, context }) => {
    const state = await fixture(context)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/alpha')
    await expect(page.getByText('A quieter workspace', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: 'Chat options', exact: true }).click()
    await page.getByRole('button', { name: 'Branch chat', exact: true }).click()
    await expect(page).toHaveURL(/\/chats\/branched$/)
    await expect(page.getByText('A quieter workspace', { exact: true })).toBeVisible()
    const details = page.getByRole('dialog', { name: 'Chat details' })
    await page.getByRole('heading', { level: 1 }).getByRole('button').click()
    const note = details.getByRole('note')
    await expect(note).toContainText('Messages and project work are independent')
    await expect(note).toContainText('Earlier outputs remain in the original chat')
    await expect(note.getByRole('link')).toHaveAttribute('href', '/chats/alpha')
    expect(state.branchCalls).toBe(1)
    expect(state.data.messages).toHaveLength(2)
    expect(await page.locator('body').evaluate(element => element.scrollWidth <= innerWidth)).toBe(true)
    await note.getByRole('link').click()
    await expect(page).toHaveURL(/\/chats\/alpha$/)
    await expect(details).toBeHidden()
    await page.getByRole('heading', { level: 1 }).getByRole('button').click()
    await expect(details).toBeVisible()
    await expect(note).toHaveCount(0)
    await expect(page.getByText('A quieter workspace', { exact: true })).toBeVisible()
  })
}

for (const width of [1440, 390]) {
  test(`an offline CLI shows how to resume on its original device at ${width}px`, async ({ page, context }) => {
    const chatId = 'ch_123456789abc'
    const state = await fixture(context, { chatId })
    state.data.chat.cli = { connected: false, browser_enabled: false, device_name: 'Studio laptop' }
    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'clipboard', { value: { writeText: async text => { window.copiedText = text } } })
    })
    await page.setViewportSize({ width, height: 844 })
    await page.goto(`/chats/${chatId}`)
    const command = `denkzeug resume ${chatId} --no-browser --no-share-tool-details`
    await expect(page.getByText('The CLI is offline.', { exact: false })).toContainText('Studio laptop')
    await expect(page.getByText(command, { exact: true })).toBeVisible()
    await expect(page.getByRole('textbox', { name: 'Message', exact: true })).not.toBeEditable()
    await expect(page.getByRole('button', { name: 'Attach files' })).toHaveCount(0)
    expect(await page.locator('body').evaluate(element => element.scrollWidth <= innerWidth)).toBe(true)
    if (process.env.TARGET_PREVIEWS) await page.locator('.thread__cli-note').screenshot({ path: `/workspace/cli-resume-${width}.png` })
    await page.getByRole('button', { name: 'Copy resume command', exact: true }).click()
    await expect(page.getByText('Resume command copied', { exact: true })).toBeVisible()
    expect(await page.evaluate(() => window.copiedText)).toBe(command)
    await page.getByRole('button', { name: 'Continue in hosted branch', exact: true }).click()
    await expect(page).toHaveURL(/\/chats\/branched$/)
    await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toBeEditable()
  })
}

test('branch action works from the chat list without first opening the source', async ({ page, context }) => {
  const state = await fixture(context)
  await page.goto('/chats')
  await page.locator('.chat-list-item').hover()
  await page.getByRole('button', { name: 'Options for Design review', exact: true }).click()
  await page.getByRole('button', { name: 'Branch chat', exact: true }).click()
  await expect(page).toHaveURL(/\/chats\/branched$/)
  expect(state.branchCalls).toBe(1)
  await page.getByRole('heading', { level: 1 }).getByRole('button').click()
  await expect(page.getByRole('dialog', { name: 'Chat details' }).getByRole('note')).toBeVisible()
})

test('branch errors preserve the source conversation and let the user retry', async ({ page, context }) => {
  const state = await fixture(context, { failure: true })
  await page.goto('/chats/alpha')
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await page.getByRole('button', { name: 'Branch chat', exact: true }).click()
  await expect(page.getByText('Wait for the active agent to finish before branching', { exact: true })).toBeVisible()
  await expect(page).toHaveURL(/\/chats\/alpha$/)
  await expect(page.getByText('A quieter workspace', { exact: true })).toBeVisible()
  expect(state.branches).toHaveLength(0)
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Branch chat', exact: true })).toBeEnabled()
})

test('branch is disabled while a response is running', async ({ page, context }) => {
  const state = await fixture(context)
  state.data.active_turn = { id: 'running', state: 'running', steps: [], started_at: Date.now() / 1000 }
  state.data.chat.answering = true
  await page.goto('/chats/alpha')
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Branch chat', exact: true })).toBeDisabled()
  expect(state.branchCalls || 0).toBe(0)
})
