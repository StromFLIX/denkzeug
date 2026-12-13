import { test, expect } from './account-fixture.js'
import { createSSEFixture, snapshotFrame } from './sse-fixture.js'

const note = (id, text) => ({ kind: 'model-note', id, text })
const tool = (id) => ({ kind: 'tool', id, name: 'read', args: { path: `${id}.txt` }, ok: null, result: '' })

for (const width of [1440, 390]) {
  test(`compact chat activity streams and folds at ${width}px`, async ({ page, context }) => {
    const sse = await createSSEFixture(context)
    const chat = { id: 'notes', title: 'Staging deployment', model: 'test/model', read_revision: 0 }
    const prompt = { id: 'prompt', role: 'user', content: 'Did the staging deploy pass smoke tests?', meta: {} }
    const data = { chat, messages: [prompt], active_turn: { id: 'turn', steps: [], chat_activity: true } }
    await context.route('**/api/**', async (route) => {
      const path = new URL(route.request().url()).pathname
      chat.answering = Boolean(data.active_turn)
      if (path === '/api/events') return sse(route, () => ': connected\n\n')
      if (path === '/api/chats/notes/stream') return sse(route, () => snapshotFrame(data))
      if (path === '/api/chats/notes') return route.fulfill({ json: data })
      if (path === '/api/chats/notes/read-state') return route.fulfill({ json: chat })
      if (path === '/api/chats') return route.fulfill({ json: { chats: [chat] } })
      if (path === '/api/catalog') return route.fulfill({ json: { models: [], tools: [], agent_sets: [], default_model: 'test/model' } })
      return route.fulfill({ json: { workflows: [], drafts: [], runs: [] } })
    })
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/notes')
    const progress = page.getByRole('list', { name: 'Chat progress' })
    await expect(progress.getByRole('listitem')).toHaveText('Starting…')
    Object.assign(data.active_turn, {
      status: "Preparing this chat's project worktrees",
      timing: { active: 'other', worktrees: 'preparing' }
    })
    await expect(progress.getByRole('listitem')).toHaveText("Preparing this chat's project worktrees")
    await expect(progress.locator('svg')).toHaveCSS('animation-name', 'none')
    Object.assign(data.active_turn, { status: '', timing: { active: 'model', worktrees: 'ready' } })
    await expect(progress.getByRole('listitem')).toHaveText(['Project worktrees ready (complete)', 'Waiting for the model…'])
    expect(await progress.evaluate(node => node.getAnimations({ subtree: true }).length)).toBe(0)
    if (process.env.TARGET_PREVIEWS) await page.screenshot({path:`/workspace/startup-steps-${width}.png`})
    const steps = data.active_turn.steps
    steps.push(note('1:0', '**Check staging**\n\nRead the'))
    const stream = page.locator('.turn-activity__note-stream')
    await expect(stream).toContainText('Read the')
    await expect(progress).toHaveCount(0)
    await expect(stream).not.toContainText('Check staging')
    await expect(stream).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
    await expect(page.locator('.turn-activity__note-card')).toHaveCount(0)
    steps[0].text += ' report.'
    steps.push(tool('first'))
    await expect(stream).toContainText('Read the report.')
    const rows = page.locator('.turn-activity__recent > div')
    await expect(rows).toHaveCount(2)
    await page.screenshot({path:`test-results/chat-activity-live-${width}.png`})
    const first = rows.getByRole('button', { name: /Read first.txt/ })
    await first.focus()
    await page.keyboard.press('Enter')
    steps[1].progress = 'Fetching report…'
    await expect(rows.getByText('Fetching report…')).toBeVisible()
    Object.assign(steps[1], { ok: true, result: 'Matches deployment', duration_ms: 100 })
    delete steps[1].progress
    await expect(rows.getByText('Matches deployment')).toBeVisible()
    steps.push(tool('second'))
    const heading = page.getByRole('button', { name: 'Activity (1 earlier)', exact: true })
    await expect(heading).toBeVisible()
    await expect(rows).toHaveCount(2)
    await expect(stream).toHaveCount(0)
    steps.push(note('2:0', 'The second tool is still running.'))
    const expandedHeading = page.getByRole('button', { name: 'Activity (2 earlier)', exact: true })
    await expect(expandedHeading).toBeFocused()
    await page.keyboard.press('Enter')
    const cards = page.locator('.turn-activity__note-card')
    await expect(rows).toHaveCount(0)
    await expect(cards).toHaveCount(2)
    await expect(cards.last().locator('summary')).toHaveAccessibleName('Model notes')
    await expect(cards.first().locator('summary')).toHaveAccessibleName('Model notes: Check staging')
    await cards.first().locator('summary').click()
    await expect(cards.first().locator('p')).toBeVisible()
    await page.screenshot({path:`test-results/chat-activity-history-${width}.png`})
    const answer = 'Smoke tests passed.'
    steps.push({ kind: 'text', text: answer })
    steps[2].ok = true
    data.messages.push({ id: 'saved', role: 'assistant', content: answer, meta: { steps, chat_activity: true } })
    data.active_turn = null
    const savedHeading = page.getByRole('button', { name: 'Activity · 4 steps', exact: true })
    await expect(savedHeading).toHaveAttribute('aria-expanded', 'false')
    await expect(page.getByText(answer, { exact: true })).toBeVisible()
    await expect(cards).toHaveCount(0)
    await page.reload()
    await savedHeading.click()
    await cards.first().locator('summary').click()
    await expect(cards.first().locator('p')).toHaveText('Read the report.')
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  })
}
