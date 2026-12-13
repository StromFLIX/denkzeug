import { test, expect } from './account-fixture.js'
import { mockAgents } from './agent-fixture.js'

for (const width of [1280, 390]) {
  test(`pick a named CLI and send only after its session is ready at ${width}px`, async ({ page, context }) => {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 880 })
    const state = await mockAgents(context)
    const agent = state.addAgent('Marvin – Denkzeug')
    state.settings.default_agent_id = agent.id
    const last_seen_at = Date.now() / 1000
    await context.route('**/api/cli/v1/targets', route => route.fulfill({ json: { origin: 'https://app.denkzeug.ai', devices: [
      { id: 'home', name: 'home-server-1', connected: true, can_start: true, last_seen_at },
      { id: 'dev', name: 'dev-workstation', connected: true, can_start: false, last_seen_at },
      { id: 'lap', name: 'studio-laptop', connected: false, can_start: false, last_seen_at: last_seen_at - 3 * 86400 }
    ] } }))
    let polls = 0
    let launchBody
    await context.route('**/api/cli/v1/launches/home', route => {
      launchBody = route.request().postDataJSON()
      return route.fulfill({ status: 202, json: { id: 'launch-1', state: 'queued' } })
    })
    await context.route('**/api/cli/v1/launches/launch-1', async route => {
      expect(state.sent).toHaveLength(0)
      if (++polls === 1) return route.fulfill({ json: { id: 'launch-1', state: 'claimed' } })
      state.chats['cli-chat'] = { ...state.data, messages: [], active_turn: null, outputs: [], chat: {
        ...state.data.chat, id: 'cli-chat', title: 'New chat', agent_id: agent.id, agent_name: agent.name,
        cli: { connected: true, browser_enabled: true, device_name: 'home-server-1' }
      } }
      return route.fulfill({ json: { id: 'launch-1', state: 'ready', chat_id: 'cli-chat' } })
    })
    if (process.env.TARGET_PREVIEWS) await page.addInitScript(() => {
      localStorage.setItem('nautionette.preferences.v1', JSON.stringify({ theme: 'nebula' }))
    })
    await page.goto('/')
    const trigger = page.getByRole('button', { name: 'Run on: Denkzeug - app.denkzeug.ai' })
    await trigger.click()
    const menu = page.getByRole('dialog', { name: 'Where this chat runs' })
    await expect(menu.getByRole('button', { name: /home-server-1/ })).toBeEnabled()
    await expect(menu.getByRole('button', { name: /dev-workstation.*Existing chats only/ })).toBeDisabled()
    await expect(menu.getByRole('button', { name: /studio-laptop.*Offline.*3 days ago/ })).toBeDisabled()
    const bounds = await menu.boundingBox()
    expect(bounds.x).toBeGreaterThanOrEqual(0)
    expect(bounds.x + bounds.width).toBeLessThanOrEqual(width)
    if (process.env.TARGET_PREVIEWS) {
      await page.screenshot({ path: `/workspace/target-${width}.png`, animations: 'disabled' })
    }
    await menu.getByRole('button', { name: /home-server-1/ }).click()
    await expect(page.getByRole('button', { name: 'Run on: CLI · home-server-1' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Select agent', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Attach files' })).toHaveCount(0)
    await page.getByPlaceholder('Ask, build, or automate…').fill('Where are you running?')
    await page.getByRole('button', { name: 'Send message', exact: true }).click()
    await expect(page.getByRole('status').getByText('Starting a chat on home-server-1…')).toBeVisible()
    await expect(page).toHaveURL('/chats/cli-chat')
    await expect(page.locator('.pane-head__meta')).toContainText('CLI · home-server-1 · Connected')
    await expect.poll(() => state.sent.map(message => message.text)).toEqual(['Where are you running?'])
    expect(launchBody).toEqual({ agent_id: agent.id })
    expect(state.created).toEqual([])
  })
}

test('a failed launch keeps the draft and does not silently start a hosted chat', async ({ page, context }) => {
  const state = await mockAgents(context)
  await context.route('**/api/cli/v1/targets', route => route.fulfill({ json: { origin: '', devices: [
    { id: 'home', name: 'home-server-1', connected: true, can_start: true, last_seen_at: Date.now() / 1000 }
  ] } }))
  await context.route('**/api/cli/v1/launches/home', route => route.fulfill({ status: 409, json: { detail: 'This CLI cannot start a new chat right now' } }))
  await page.goto('/')
  await page.getByRole('button', { name: /^Run on: Denkzeug/ }).click()
  await page.getByRole('button', { name: /home-server-1.*Can start/ }).click()
  await page.getByPlaceholder('Ask, build, or automate…').fill('Keep this draft')
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(page.getByText('This CLI cannot start a new chat right now')).toBeVisible()
  await expect(page.getByPlaceholder('Ask, build, or automate…')).toHaveValue('Keep this draft')
  expect(state.created).toHaveLength(0)
})
