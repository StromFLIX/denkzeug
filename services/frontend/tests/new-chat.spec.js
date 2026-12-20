import { test, expect, fixtureAccount } from './account-fixture.js'
import { mockAgents } from './agent-fixture.js'
import { openChatConfiguration, closeChatConfiguration } from './helpers.js'

const message = page => page.getByRole('textbox', { name: 'Message', exact: true })
const send = page => page.getByRole('button', { name: 'Send message', exact: true })
const newChat = page => page.getByRole('button', { name: 'New chat', exact: true }).click()
const chatRow = (page, id) => page.locator(`#shell-sidebar a[href="/chats/${id}"]`)
const image = { name: 'draft.png', mimeType: 'image/png', buffer: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/b1sAAAAASUVORK5CYII=', 'base64') }

function deferred () {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { promise, resolve }
}

test('welcome offers provider setup for a confirmed empty model catalog', async ({ page, context }) => {
  const state = await mockAgents(context)
  state.catalog.models = []
  state.catalog.model_discovery_complete = true
  await page.goto('/')
  await expect(page.getByText('No chat models found.', { exact: false })).toBeVisible()
  await page.getByRole('link', { name: 'Model providers' }).click()
  await expect(page).toHaveURL('/settings/agents/providers')

  state.catalog.models = [{ id: 'test/plain', name: 'Plain' }]
  await page.goto('/')
  await message(page).fill('Ready to chat')
  await expect(send(page)).toBeEnabled()
  await expect(page.getByText('No chat models found.', { exact: false })).toHaveCount(0)
})

test('welcome does not ask users to connect a model while discovery is pending or incomplete', async ({ page, context }) => {
  const state = await mockAgents(context)
  state.catalog.models = []
  state.catalog.model_discovery_complete = false
  const gate = deferred()
  state.catalogGate = gate.promise
  const notice = page.getByText('No chat models found.', { exact: false })
  try {
    await page.goto('/')
    await expect.poll(() => state.catalogReads).toBeGreaterThan(0)
    await expect(notice).toHaveCount(0)
  } finally {
    gate.resolve()
  }
  await message(page).fill('A draft')
  await expect(send(page)).toBeEnabled()
  await expect(notice).toHaveCount(0)
  await expect(page.getByText('Couldn’t check which chat models are available.')).toBeVisible()

  state.catalog.model_discovery_complete = true
  await page.getByRole('button', { name: 'Retry model check' }).click()
  await expect(notice).toBeVisible()
  await expect(message(page)).toHaveValue('A draft')
})

test('welcome does not require a server model when a CLI is selected', async ({ page, context }) => {
  const state = await mockAgents(context)
  state.catalog.models = []
  state.catalog.model_discovery_complete = true
  await context.route('**/api/cli/v1/targets', route => route.fulfill({ json: { origin: '', devices: [
    { id: 'home', name: 'home-server', connected: true, can_start: true, last_seen_at: Date.now() / 1000 }
  ] } }))
  await page.goto('/')
  const notice = page.getByText('No chat models found.', { exact: false })
  await expect(notice).toBeVisible()
  await page.getByRole('button', { name: /^Run on: Denkzeug/ }).click()
  await page.getByRole('dialog', { name: 'Where this chat runs' }).getByRole('button', { name: /home-server/ }).click()
  await expect(page.getByRole('button', { name: 'Run on: CLI · home-server' })).toBeVisible()
  await expect(notice).toHaveCount(0)
})

async function pauseCreations (context) {
  const requests = []
  await context.route('**/api/chats', async route => {
    if (route.request().method() !== 'POST') return route.fallback()
    const gate = deferred()
    requests.push(gate)
    await gate.promise
    return route.fallback()
  })
  return requests
}

for (const width of [1440, 390, 320]) {
  test(`app launch opens a focused welcome composer without creating a chat at ${width}px`, async ({ page, context }) => {
    const state = await mockAgents(context)
    await page.setViewportSize({ width, height: 844 })
    await page.goto('/')
    await expect(page.getByRole('heading', { name: 'What should happen next?', exact: true })).toBeVisible()
    await expect(message(page)).toBeInViewport()
    await expect(message(page)).toBeFocused()
    if (width === 390) await page.screenshot({ path: '/tmp/mobile-chat-welcome.png' })
    expect(state.created).toEqual([])
    await message(page).fill('Ready to chat from launch')
    await expect(send(page)).toBeEnabled()
    await expect(page.getByRole('navigation', { name: 'Ways to work', includeHidden: true })).toHaveCount(0)
    if (width <= 900) {
      await expect(page.locator('#shell-sidebar')).toBeHidden()
      await expect(page.locator('.welcome__lead')).toBeHidden()
      // On mobile, the composer sits anchored near the bottom with a quiet centered welcome above it.
      const [headingBox, composerBox] = await Promise.all([
        page.getByRole('heading', { name: 'What should happen next?', exact: true }).boundingBox(),
        page.locator('.composer').boundingBox()
      ])
      expect(composerBox.y + composerBox.height).toBeGreaterThan(844 - 32)
      expect(headingBox.y + headingBox.height).toBeLessThan(composerBox.y - 40)
      // Approximate the viewport left above an on-screen keyboard.
      await page.setViewportSize({ width, height: 380 })
      await expect(message(page)).toBeInViewport()
      await expect(send(page)).toBeInViewport()
      if (width === 390) await page.screenshot({ path: '/tmp/mobile-chat-keyboard-viewport.png' })
      await page.getByRole('button', { name: 'Back to chats', exact: true }).click()
      await expect(page).toHaveURL(/\/chats$/)
      await expect(chatRow(page, 'alpha')).toBeVisible()
      await expect(message(page)).toBeHidden()
      // The welcome composer now sits above the list in real browser history.
      // Its back button pops to the list; forward restores the unsent draft.
      await page.goForward()
      await expect(message(page)).toBeFocused()
      await expect(message(page)).toHaveValue('Ready to chat from launch')
    }
    await send(page).click()
    await expect(page).toHaveURL(/\/chats\/created-1$/)
    await expect.poll(() => state.sent.length).toBe(1)
    expect(state.sent[0].text).toBe('Ready to chat from launch')
  })
}

for (const width of [1440, 390, 320]) {
  test(`welcome shows top 5 agent avatars below the heading with top 1 selected and quick-switching focuses the composer at ${width}px`, async ({ page, context }) => {
    const state = await mockAgents(context)
    const agents = ['Ada', 'Bram', 'Cleo', 'Dax', 'Elin', 'Finn'].map(name => state.addAgent(name))
    state.agentUsage7d = { [agents[2].id]: 40, [agents[4].id]: 30, [agents[0].id]: 20, [agents[5].id]: 10, [agents[1].id]: 5, [agents[3].id]: 1 }
    await page.setViewportSize({ width, height: 844 })
    await page.goto('/')
    const group = page.getByRole('group', { name: 'Quick switch agent', exact: true })
    await expect(group).toBeVisible()
    const buttons = group.getByRole('button')
    await expect(buttons).toHaveCount(5)
    // Top 5 by 7-day usage: Cleo, Elin, Ada, Finn, Bram (Dax is 6th and omitted).
    const names = await buttons.evaluateAll(els => els.map(el => el.getAttribute('aria-label')))
    expect(names).toEqual(['Cleo', 'Elin', 'Ada', 'Finn', 'Bram'])
    await expect(buttons.nth(0)).toHaveAttribute('aria-pressed', 'true')
    await expect(buttons.nth(1)).toHaveAttribute('aria-pressed', 'false')
    const agentPicker = page.getByRole('button', { name: 'Select agent', exact: true })
    await expect(agentPicker).toHaveAccessibleDescription('Current agent: Cleo')

    // Positioned below the heading and above the composer.
    const [headingBox, groupBox, composerBox] = await Promise.all([
      page.getByRole('heading', { name: 'What should happen next?', exact: true }).boundingBox(),
      group.boundingBox(),
      page.locator('.composer').boundingBox()
    ])
    expect(groupBox.y).toBeGreaterThanOrEqual(headingBox.y + headingBox.height)
    expect(groupBox.y + groupBox.height).toBeLessThanOrEqual(composerBox.y)

    // Each avatar must sit symmetrically inside its button border on every viewport.
    const insets = await buttons.evaluateAll(els => els.map(el => {
      const b = el.getBoundingClientRect()
      const a = el.querySelector('.agent-avatar').getBoundingClientRect()
      return {
        left: +(a.left - b.left).toFixed(2),
        right: +(b.right - a.right).toFixed(2),
        top: +(a.top - b.top).toFixed(2),
        bottom: +(b.bottom - a.bottom).toFixed(2)
      }
    }))
    for (const inset of insets) {
      expect(inset.left).toBe(inset.right)
      expect(inset.top).toBe(inset.bottom)
      expect(inset.left).toBe(inset.top)
    }

    // Switching to another agent updates selection, focuses the composer, and sends to that agent.
    await buttons.nth(2).click()
    await expect(buttons.nth(2)).toHaveAttribute('aria-pressed', 'true')
    await expect(buttons.nth(0)).toHaveAttribute('aria-pressed', 'false')
    await expect(agentPicker).toHaveAccessibleDescription('Current agent: Ada')
    await expect(message(page)).toBeFocused()

    await message(page).fill('Quick-switched to Ada')
    await send(page).click()
    await expect(page).toHaveURL(/\/chats\/created-1$/)
    await expect.poll(() => state.created.length).toBe(1)
    expect(state.created[0].agent_id).toBe(agents[0].id)
    expect(state.sent[0].text).toBe('Quick-switched to Ada')
  })
}

for (const width of [1440, 390]) {
  test(`first render opens the chat composer without flashing login UI while auth settles at ${width}px`, async ({ page, context }) => {
    const state = await mockAgents(context)
    const authReady = deferred()
    let nonAuthBeforeReady = []
    let ready = false
    await page.route('**/api/**', async route => {
      const path = new URL(route.request().url()).pathname
      if (path === '/api/auth/me') {
        await authReady.promise
        ready = true
        return route.fulfill({ json: fixtureAccount })
      }
      if (!ready && !path.startsWith('/api/auth/')) nonAuthBeforeReady.push(path)
      return route.fallback()
    })
    await page.setViewportSize({ width, height: 844 })
    await page.goto('/')
    // Immediately on first render: composer is focused and ready to type, no workspace login artifacts.
    await expect(message(page)).toBeVisible()
    await expect(message(page)).toBeFocused()
    await expect(page.getByText('Opening your workspace…')).toHaveCount(0)
    await expect(page.getByText('Your space')).toHaveCount(0)
    await expect(page.getByRole('heading', { name: 'Welcome back' })).toHaveCount(0)
    await message(page).fill('Typed before auth finished')
    expect(nonAuthBeforeReady).toEqual([])
    authReady.resolve()
    await expect(message(page)).toHaveValue('Typed before auth finished')
    await expect(send(page)).toBeEnabled()
    await send(page).click()
    await expect(page).toHaveURL(/\/chats\/created-1$/)
    await expect.poll(() => state.sent.length).toBe(1)
    expect(state.sent[0].text).toBe('Typed before auth finished')
  })
}

for (const width of [1440, 901]) {
  test(`welcome omits examples and session details while keeping chat controls at ${width}px`, async ({ page, context }) => {
    const state = await mockAgents(context)
    // Previously enabled suggestions must not restore the removed examples.
    await page.addInitScript(() => localStorage.setItem('nautionette.preferences.v1', JSON.stringify({ starterPrompts: true })))
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats')
    await expect(page.getByRole('heading', { name: 'What should happen next?', exact: true })).toBeVisible()
    await expect(message(page)).toBeEditable()
    await expect(page.getByLabel('Starter prompts', { exact: true })).toHaveCount(0)
    for (const name of ['Daily briefing', 'Watch for changes', 'Weekly digest', 'Follow a feed']) {
      await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0)
    }
    await expect(page.getByText('Session details', { exact: true })).toHaveCount(0)
    await openChatConfiguration(page)
    await closeChatConfiguration(page)
    await message(page).fill('Start from the simplified welcome screen')
    await send(page).click()
    await expect(page).toHaveURL(/\/chats\/created-1$/)
    await expect.poll(() => state.sent.length).toBe(1)
    expect(state.sent[0].text).toBe('Start from the simplified welcome screen')
  })
}

for (const width of [1440, 390]) {
  test(`new chat stays a draft while you type and configure it at ${width}px`, async ({ page, context }) => {
    const state = await mockAgents(context)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats')
    await newChat(page)
    await expect(page).toHaveURL('/chats?welcome=1')
    await expect(message(page)).toBeFocused()
    await expect(send(page)).toBeDisabled()
    await message(page).fill('Keep my draft when opening settings')
    await page.locator('input[type=file]').setInputFiles(image)
    await openChatConfiguration(page)
    await closeChatConfiguration(page)
    await expect(message(page)).toHaveValue('Keep my draft when opening settings')
    await expect(page.locator('.composer__attachments img')).toHaveCount(1)
    expect(state.created).toEqual([])
    expect(state.chatWrites).toEqual([])
    expect(state.sent).toEqual([])

    await page.getByRole('button', { name: 'Remove draft.png', exact: true }).click()
    await send(page).click()
    await expect(page).toHaveURL('/chats/created-1')
    await expect.poll(() => state.sent.map(item => item.text)).toEqual(['Keep my draft when opening settings'])
    await page.goBack()
    await expect(page).toHaveURL('/chats')
    expect(state.created).toHaveLength(1)
  })

  test(`existing chat details and composer settings are keyboard accessible at ${width}px`, async ({ page, context }) => {
    const state = await mockAgents(context)
    state.data.chat.title = 'Existing chat with a long title '.repeat(5)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/alpha')
    await message(page).fill('Keep the existing draft')
    const heading = page.getByRole('heading', { level: 1, name: /^Existing chat/ })
    await expect(heading).toBeInViewport()
    const details = heading.getByRole('button')
    await details.press('Enter')
    await expect(page.getByRole('dialog', { name: 'Chat details' })).toContainText(state.data.chat.title.trim())
    await page.keyboard.press('Escape')
    await expect(details).toBeFocused()
    const header = page.getByRole('button', { name: 'Chat configuration', exact: true })
    const panel = page.getByRole('region', { name: 'Chat preferences', exact: true })
    const workspace = width <= 900 ? page.getByRole('button', { name: 'Open Workspace' }) : page.getByRole('tab', { name: 'Workspace', exact: true })
    await workspace.click()
    await expect(header).toBeHidden()
    const chat = width <= 900 ? page.getByRole('button', { name: 'Return to chat' }) : page.getByRole('tab', { name: 'Chat', exact: true })
    await chat.click()
    await expect(workspace).toBeVisible()
    await header.focus()
    await header.press('Enter')
    await expect(panel).toBeVisible()
    await page.getByRole('button', { name: 'Select model', exact: true }).click()
    await expect(page.getByPlaceholder('Search models')).toBeFocused()
    await page.getByPlaceholder('Search models').fill('Plain')
    await page.getByRole('button', { name: /Plain Images unverified/ }).click()
    await expect.poll(() => state.data.chat.model).toBe('test/plain')
    await page.getByPlaceholder('Search models').press('Escape')
    await closeChatConfiguration(page)
    await expect(header).toBeFocused()
    await expect(message(page)).toHaveValue('Keep the existing draft')
    await header.press('Space')
    await expect(panel).toBeVisible()
    await page.getByRole('button', { name: 'Close chat preferences', exact: true }).press('Escape')
    await expect(header).toBeFocused()
    await expect(header).toHaveAttribute('aria-expanded', 'false')
    await expect(page).toHaveURL(/\/chats\/alpha$/)
    await expect(page.getByRole('button', { name: 'Chat options', exact: true })).toBeInViewport()
    expect(state.created).toEqual([])
    expect(state.sent).toEqual([])
  })

}

test('the legacy /chats/new link opens a draft without creating a chat', async ({ page, context }) => {
  const state = await mockAgents(context)
  const agent = state.addAgent('Draft agent')
  await page.goto(`/chats/new?agent=${agent.id}`)
  await expect(page).toHaveURL(`/chats?agent=${agent.id}&welcome=1`)
  await expect(message(page)).toBeFocused()
  await expect(page.getByRole('button', { name: 'Select agent', exact: true })).toHaveAccessibleDescription('Current agent: Draft agent')
  expect(state.created).toEqual([])
})

test('a failed first send keeps the draft and can be retried', async ({ page, context }) => {
  const state = await mockAgents(context)
  state.chatFailure = true
  await page.goto('/chats')
  await newChat(page)
  await message(page).fill('Keep this draft')
  await send(page).click()
  await expect(page.getByRole('alert')).toContainText('no longer ready')
  await expect(message(page)).toHaveValue('Keep this draft')
  expect(state.created).toEqual([])
  expect(state.sent).toEqual([])

  state.chatFailure = false
  await send(page).click()
  await expect(page).toHaveURL('/chats/created-1')
  await expect.poll(() => state.sent.map(item => item.text)).toEqual(['Keep this draft'])
  expect(state.created).toHaveLength(1)
})

for (const entry of ['sidebar', 'welcome']) {
  test(`${entry} creation and first send do not await a slow or failing chat-list refresh`, async ({ page, context }) => {
    const state = await mockAgents(context)
    await page.goto('/chats')
    await expect(chatRow(page, 'alpha')).toBeVisible()
    const list = deferred()
    await context.route('**/api/chats', async route => {
      if (route.request().method() !== 'GET') return route.fallback()
      await list.promise
      return route.fulfill({ status: 503, json: { detail: 'Chat list unavailable' } })
    })
    if (entry === 'sidebar') await newChat(page)
    await message(page).fill('Send without waiting for the list')
    await send(page).click()
    await expect(page).toHaveURL(/\/chats\/created-1$/)
    await expect.poll(() => state.sent.length).toBe(1)
    await expect(chatRow(page, 'created-1')).toBeVisible()
    expect(state.created).toHaveLength(1)
    const failedRefresh = page.waitForResponse(response => response.url().endsWith('/api/chats') && response.request().method() === 'GET' && response.status() === 503)
    list.resolve()
    await (await failedRefresh).finished()
    // A successful send must not produce a second outage warning for background discovery.
    await expect(page.getByRole('alert')).toHaveCount(0)
    await expect(chatRow(page, 'created-1')).toBeVisible()
    await expect(page).toHaveURL(/\/chats\/created-1$/)
    await expect(page.getByRole('button', { name: 'Retry creation', exact: true })).toHaveCount(0)
  })
}

for (const entry of ['sidebar', 'welcome']) {
  test(`a late ${entry} creation cannot navigate away from or overwrite another chat`, async ({ page, context }) => {
    const state = await mockAgents(context)
    const requests = await pauseCreations(context)
    await page.goto('/chats')
    if (entry === 'sidebar') await newChat(page)
    await message(page).fill('Do not send this to another chat')
    await send(page).click()
    await expect.poll(() => requests.length).toBe(1)
    await chatRow(page, 'alpha').click()
    await message(page).fill('Keep the existing chat draft')
    requests[0].resolve()
    await expect(chatRow(page, 'created-1')).toBeVisible()
    await expect(page).toHaveURL(/\/chats\/alpha$/)
    await expect(message(page)).toHaveValue('Keep the existing chat draft')
    expect(state.sent).toEqual([])
  })
}

test('a superseded creation does not claim a newer pending draft', async ({ page, context }) => {
  const state = await mockAgents(context)
  const requests = await pauseCreations(context)
  await page.goto('/chats')
  await newChat(page)
  await message(page).fill('First draft')
  await send(page).click()
  await expect.poll(() => requests.length).toBe(1)
  await chatRow(page, 'alpha').click()
  await newChat(page)
  await message(page).fill('This belongs to the second new chat')
  await send(page).click()
  await expect.poll(() => requests.length).toBe(2)
  requests[0].resolve()
  await expect(chatRow(page, 'created-1')).toBeVisible()
  await expect(page).toHaveURL('/chats?welcome=1')
  await expect(message(page)).toHaveValue('This belongs to the second new chat')
  await expect(page.getByRole('list', { name: 'Chat progress' }).getByText('Starting chat…')).toBeVisible()
  await expect(send(page)).toBeVisible()
  await expect(send(page)).toBeDisabled()
  requests[1].resolve()
  await expect(page).toHaveURL('/chats/created-2')
  await expect.poll(() => state.sent.map(item => item.text)).toEqual(['This belongs to the second new chat'])
})

test('leaving the draft for settings invalidates its pending creation', async ({ page, context }) => {
  const state = await mockAgents(context)
  const requests = await pauseCreations(context)
  await page.goto('/chats')
  await newChat(page)
  await message(page).fill('Do not send after leaving')
  await send(page).click()
  await expect.poll(() => requests.length).toBe(1)
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Settings', exact: true }).click()
  await expect(page).toHaveURL(/\/settings/)
  requests[0].resolve()
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Chats', exact: true }).click()
  await expect(chatRow(page, 'created-1')).toBeVisible()
  await expect(page).toHaveURL('/chats')
  await expect(message(page)).toHaveValue('Do not send after leaving')
  expect(state.sent).toEqual([])
})
