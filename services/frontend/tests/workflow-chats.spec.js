import { expect, test } from '@playwright/test'
import { mockWebsiteProduct } from './website-product-fixture.js'

function fixture (state) {
  const owner = state.data.chat
  const now = Date.now() / 1000
  const run = { workflow: 'digest', workflow_id: 'digest-1', attempt: 1, status: 'running' }
  const first = { root_id: 'digest-1', attempt: 1, status: 'running', started_at: now }
  const second = { root_id: 'digest-1', attempt: 2, status: 'running', started_at: now + 60 }
  const msg = (id, relation, content = '', meta = {}, attempt = first) => ({
    id, content, role: 'assistant', created_at: now,
    meta: { ...(relation === 'result' ? {} : { workflow_activity: 'run-row' }),
      origin: { kind: 'workflow', workflow: 'digest', workflow_id: `digest-${attempt.attempt}`, trigger: attempt === first ? 'schedule' : 'unknown', relation },
      workflow_attempt: attempt, ...meta }
  })
  const call = (kind, name, chatId, turnId, attempt = first) => msg(kind, 'activity', '', {
    workflow_call: { id: kind, kind, name, state: 'Running', chat_id: chatId, turn_id: turnId, summary: 'Call progress' }
  }, attempt)
  const root = state.chats.digest = {
    chat: { ...owner, id: 'digest', title: 'Weekly repository updates', workflow_run: run, answering: true, updated_at: now },
    active_turn: null,
    messages: [msg('start', 'start'), call('agent', 'Analyst', 'analyst', 'turn-1'), msg('draft', 'progress', '**Checking repositories…**')]
  }
  const failFirst = () => {
    Object.assign(first, { status: 'failed', ended_at: now + 30, healing: true })
    run.status = 'healing'
    root.messages[1].meta.workflow_call.state = 'Failed'
    root.messages.push(msg('failed-1', 'result', '**Run failed**\n\nInvalid review shape.\n\nRun ID: `digest-1`'),
      call('repair', 'Workflow Self-Healer', 'healer', 'repair-turn'))
  }
  const retry = () => {
    first.healing = false
    root.messages.find(m => m.id === 'repair').meta.workflow_call.state = 'Completed'
    Object.assign(run, { workflow_id: 'digest-2', attempt: 2, status: 'running' })
    root.messages.push(msg('retry', 'start', '', {}, second), call('recall', 'Analyst', 'analyst', 'turn-2', second))
  }
  const finish = (status, content, meta = {}) => {
    Object.assign(second, { status, ended_at: now + 90 })
    run.status = status
    root.chat.answering = false
    root.messages.at(-1).meta.workflow_call.state = status === 'completed' ? 'Completed' : 'Failed'
    root.messages.push(msg('result', 'result', content, meta, second))
  }
  for (const [id, title, turn] of [['analyst', 'Analyst', 'turn-2'], ['healer', 'Workflow Self-Healer', 'repair-turn']]) {
    state.chats[id] = {
      chat: { ...owner, id, title, delegated_parent_chat_id: 'digest', updated_at: now }, active_turn: null,
      messages: [{ id: turn, content: 'Continuing the analysis.', role: 'user', created_at: now, meta: { origin: {
        kind: 'workflow', workflow: 'digest', workflow_id: 'digest-2', relation: 'recall', chat_id: 'digest'
      } } }]
    }
  }
  return { root, failFirst, retry, finish }
}

for (const width of [1440, 390]) {
  test(`run activity updates in place and collapses above successful output at ${width}px`, async ({ page, context }) => {
    await page.setViewportSize({ width, height: 900 })
    if (width === 390) await page.emulateMedia({ reducedMotion: 'reduce' })
    const { state } = await mockWebsiteProduct(context)
    const { root, failFirst, retry, finish } = fixture(state)
    await page.goto('/chats/digest')
    const card = page.getByRole('article', { name: 'Scheduled run activity' })
    const disclosure = card.locator('details').first()
    await expect(disclosure).toHaveJSProperty('open', true)
    await expect(card).toContainText('Partial output')
    const pulse = () => card.locator('.chat-run__dot').evaluate(dot => getComputedStyle(dot, '::after').animationName)
    expect(await pulse()).toMatch(width === 390 ? /^none$/ : /run-pulse/)
    await expect(page.getByRole('textbox', { name: 'Message', exact: true })).not.toBeEditable()
    await card.locator('summary').first().click()
    root.messages.find(m => m.id === 'draft').content = '**Two repositories checked.**'
    await expect(card.getByText('Two repositories checked.')).toHaveCount(1)
    await expect(disclosure).toHaveJSProperty('open', false)
    await card.locator('summary').first().click()
    await expect(card.getByText('Two repositories checked.')).toBeVisible()
    failFirst()
    await expect(card.getByRole('status')).toContainText('Self-healing')
    await expect(card.getByRole('link', { name: /Open Workflow Self-Healer chat/ })).toHaveAttribute('href', '/chats/healer#message-repair-turn')
    retry()
    await expect(card.getByRole('status')).toContainText('Retrying')
    await expect(card.getByRole('link', { name: 'Attempt 1 history' })).toHaveAttribute('href', '/runs/digest-1?tab=Timings')
    await expect(card.getByRole('link', { name: 'Run graph' })).toHaveAttribute('href', '/runs/digest-2?tab=Flow')
    await card.getByRole('link', { name: 'Open existing Analyst chat' }).click()
    await expect(page).toHaveURL(/\/chats\/analyst#message-turn-2$/)
    await expect(page.locator('#message-turn-2')).toBeFocused()
    await page.getByRole('link', { name: 'Workflow chat', exact: true }).click()
    await expect(card.getByRole('status')).toContainText('Retrying')
    finish('completed', '## Weekly digest\n\nTwo releases shipped.')
    await expect(card.getByRole('status')).toContainText('Completed')
    await expect(disclosure).toHaveJSProperty('open', false)
    expect(await pulse()).toBe('none')
    await expect(card.locator('+ #message-result').getByRole('heading', { name: 'Weekly digest' })).toBeVisible()
    await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toBeEditable()
    await card.locator('summary').first().click()
    await expect(card.getByRole('region', { name: 'Analyst recall' })).toContainText('Completed')
    await page.goto('/chats/digest#message-failed-1')
    await expect(page.locator('#message-failed-1')).toBeFocused()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  })
}

test('terminal failure expands the merged card with a summary and original diagnostics', async ({ page, context }) => {
  const { state } = await mockWebsiteProduct(context)
  const { failFirst, retry, finish } = fixture(state)
  failFirst()
  retry()
  await page.goto('/chats/digest')
  const card = page.getByRole('article', { name: 'Scheduled run activity' })
  await expect(card).toContainText('Retrying')
  await card.locator('summary').first().click()
  finish('failed', '**Run failed**\n\nNo audit report was produced.\n\nRun ID: `digest-2`')
  await expect(card.getByRole('region', { name: 'Final outcome' })).toContainText('No audit report was produced.')
  await expect(card.getByRole('listitem')).toHaveCount(2)
  await expect(page.locator('.thread__inner > #message-result')).toHaveCount(0)
  const detail = card.locator('#message-result')
  await detail.getByText('Error details', { exact: true }).click()
  await expect(detail.getByText('digest-2', { exact: true })).toBeVisible()
})

test('the same run entry collapses above its saved MCP App instead of duplicating Markdown', async ({ page, context }) => {
  const { state } = await mockWebsiteProduct(context)
  const { failFirst, retry, finish } = fixture(state)
  failFirst()
  retry()
  finish('completed', 'Original report fallback.', { apps: [{ id: 'report-app', title: 'Audit report' }] })
  await context.route('**/api/mcp-apps/runtime', route => route.fulfill({ json: { sandbox_url: 'http://127.0.0.1:8092' } }))
  await page.goto('/chats/digest')
  const card = page.getByRole('article', { name: 'Scheduled run activity' })
  await expect(card.locator('details').first()).toHaveJSProperty('open', false)
  const result = card.locator('+ #message-result')
  await expect(result.locator('.mcp-app')).toBeVisible()
  await expect(result.getByText('Audit report', { exact: true })).toBeVisible()
  await expect(result.locator('.bubble > .markdown')).toHaveCount(0)
})
