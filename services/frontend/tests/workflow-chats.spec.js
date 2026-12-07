import { expect, test } from '@playwright/test'
import { mockWebsiteProduct } from './website-product-fixture.js'

for (const width of [1440, 390]) {
  test(`a workflow run uses the regular conversation at ${width}px`, async ({ page, context }) => {
    await page.setViewportSize({ width, height: 900 })
    const { state } = await mockWebsiteProduct(context)
    const owner = state.data.chat
    const now = Date.now() / 1000
    const run = { workflow: 'digest', workflow_id: 'digest-1', attempt: 2, status: 'running' }
    const origin = { kind: 'workflow', workflow: run.workflow, workflow_id: run.workflow_id, attempt: 2 }
    const msg = (id, content, meta) => ({ id, content, meta, role: 'assistant', created_at: now })
    const card = (kind, status, name, chatId) => msg(kind, '', {
      origin: { ...origin, relation: 'activity' }, workflow_activity: 'run-row',
      workflow_call: { id: kind, kind, name, state: status, chat_id: chatId, summary: 'Call progress' }
    })
    const root = state.chats.digest = {
      chat: { ...owner, id: 'digest', title: 'Weekly repository updates', workflow_run: run, answering: true, updated_at: now },
      active_turn: null,
      messages: [
        msg('start', 'The workflow started.', { workflow_activity: 'run-row', origin: { ...origin, relation: 'start' } }),
        card('agent', 'Failed', 'Analyst', 'analyst'), card('repair', 'Completed', 'Workflow Self-Healer', 'healer'),
        card('recall', 'Running', 'Analyst', 'analyst')
      ]
    }
    for (const [id, title] of [['analyst', 'Analyst'], ['healer', 'Workflow Self-Healer']]) {
      state.chats[id] = {
        chat: { ...owner, id, title, delegated_parent_chat_id: 'digest', updated_at: now }, active_turn: null,
        messages: [msg('reply', 'Continuing the analysis.', { origin: { ...origin, relation: 'recall', chat_id: 'digest' } })]
      }
    }
    await page.goto('/chats/digest')
    await expect(page.locator('.pane-head')).toContainText('Workflow · Retrying')
    if (width > 900) {
      const family = page.getByRole('button', { name: /Expand agent chats for Weekly repository updates/ })
      await expect(family.locator('.chat-status')).toHaveClass(/chat-status--active/)
      await family.click()
      await expect(page.getByRole('group', { name: 'Agent chats for Weekly repository updates' }).getByRole('link', { name: 'Analyst', exact: true })).toBeVisible()
    }
    await expect(page.getByRole('region', { name: 'Analyst agent' })).toContainText('Failed')
    await expect(page.getByRole('region', { name: 'Workflow Self-Healer repair' })).toContainText('Self-healing')
    await expect(page.getByRole('textbox', { name: 'Message', exact: true })).not.toBeEditable()
    await page.getByRole('tab', { name: 'Workspace', exact: true }).click()
    await expect(page.getByRole('tabpanel', { name: 'Workspace' })).toBeVisible()
    await page.getByRole('tab', { name: 'Chat', exact: true }).click()
    await page.getByRole('link', { name: 'Open existing Analyst chat' }).click()
    await expect(page).toHaveURL(/\/chats\/analyst$/)
    await page.getByRole('link', { name: 'Workflow chat', exact: true }).click()
    await expect(page).toHaveURL(/\/chats\/digest$/)
    await expect(page.getByRole('region', { name: 'Analyst recall' })).toContainText('Running')
    run.status = 'completed'
    root.chat.answering = false
    root.messages.at(-1).meta.workflow_call.state = 'Completed'
    root.messages.push(msg('result', '## Weekly digest\n\nTwo releases shipped.', { origin: { ...origin, relation: 'result' } }))
    await expect(page.getByRole('heading', { name: 'Weekly digest' })).toBeVisible()
    await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toBeEditable()
    await expect(page.getByRole('region', { name: 'Analyst recall' })).toContainText('Completed')
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
  })
}
