import { test, expect, fixtureAccount } from './account-fixture.js'
import { mockAgents } from './agent-fixture.js'
import { LAST_CHAT_SETTINGS_KEY } from '../src/new-chat-settings.js'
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
  test(`composer opens chat settings during and after creation at ${width}px`, async ({ page, context }) => {
    const state = await mockAgents(context)
    const agent = state.addAgent('Header agent')
    state.settings.default_agent_id = agent.id
    const requests = await pauseCreations(context)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats')
    await expect(page.getByRole('button', { name: 'Chats with Header agent', exact: true })).toBeVisible()
    await newChat(page)
    await expect.poll(() => requests.length).toBe(1)
    await message(page).fill('Keep my draft when opening settings')
    await page.locator('input[type=file]').setInputFiles(image)
    const header = page.getByRole('button', { name: 'Chat configuration', exact: true })
    const panel = page.getByRole('region', { name: 'Chat preferences', exact: true })
    await expect(header).toHaveAttribute('aria-expanded', 'false')
    await header.click()
    await expect(panel).toBeVisible()
    await expect(page.locator('.composer__config-toggle')).toHaveAttribute('aria-expanded', 'true')
    await expect(page.locator('.composer__config-toggle')).toHaveAttribute('aria-controls', await panel.getAttribute('id'))
    await expect(page.getByRole('button', { name: 'Close chat preferences', exact: true })).toBeFocused()
    await expect(page).toHaveURL(/\/chats\/new$/)
    expect(state.created).toEqual([])

    requests[0].resolve()
    await expect(page).toHaveURL(/\/chats\/created-1$/)
    await expect(panel).toBeVisible()
    await closeChatConfiguration(page)
    await expect(header).toBeFocused()
    await expect(header).toHaveAttribute('aria-expanded', 'false')
    await expect(message(page)).toHaveValue('Keep my draft when opening settings')
    await expect(page.locator('.composer__attachments img')).toHaveCount(1)
    await header.click()
    await expect(panel).toBeVisible()
    await page.getByRole('button', { name: 'Close chat preferences', exact: true }).press('Escape')
    await expect(panel).toHaveCount(0)
    await expect(header).toBeFocused()
    expect(state.created).toHaveLength(1)
    expect(state.chatWrites).toEqual([])
    expect(state.sent).toEqual([])
  })

  test(`existing chat title is plain text and composer settings are keyboard accessible at ${width}px`, async ({ page, context }) => {
    const state = await mockAgents(context)
    state.data.chat.title = 'Existing chat with a long title '.repeat(5)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/alpha')
    await message(page).fill('Keep the existing draft')
    const heading = page.getByRole('heading', { level: 1, name: /^Existing chat/ })
    await expect(heading).toBeInViewport()
    await expect(heading.getByRole('button').or(heading.getByRole('link'))).toHaveCount(0)
    const header = page.getByRole('button', { name: 'Chat configuration', exact: true })
    const panel = page.getByRole('region', { name: 'Chat preferences', exact: true })
    await page.getByRole('tab', { name: 'Workspace', exact: true }).click()
    await expect(header).toBeHidden()
    await page.getByRole('tab', { name: 'Chat', exact: true }).click()
    await header.focus()
    await header.press('Enter')
    await expect(page.getByRole('tab', { name: 'Chat', exact: true })).toHaveAttribute('aria-selected', 'true')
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

  test(`new chat is editable before creation finishes and keeps the same editor at ${width}px`, async ({ page, context }) => {
    const state = await mockAgents(context)
    const requests = await pauseCreations(context)
    const errors = []
    const temporaryRequests = []
    page.on('pageerror', error => errors.push(error.message))
    page.on('request', request => {
      if (new URL(request.url()).pathname.startsWith('/api/chats/new')) temporaryRequests.push(request.url())
    })
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats')
    await expect(chatRow(page, 'alpha')).toBeVisible()
    await newChat(page)
    await expect(page).toHaveURL(/\/chats\/new$/)
    await expect(message(page)).toBeEditable()
    await expect(message(page)).toBeFocused()
    await expect(page.locator('.thread__creation')).toContainText('Creating chat')
    await expect.poll(() => requests.length).toBe(1)
    const input = await message(page).elementHandle()
    await message(page).fill('A draft written\nbefore creation finishes')
    await page.locator('input[type=file]').setInputFiles(image)
    await expect(page.locator('.composer img')).toHaveCount(1)
    await expect(send(page)).toBeDisabled()
    await message(page).press('Enter') // No message may be sent to the temporary route.
    await message(page).evaluate(el => el.setSelectionRange(2, 9))
    const height = await message(page).evaluate(el => el.style.height)
    expect(state.sent).toEqual([])
    expect(state.created).toEqual([])
    if (width > 900) await expect(page.getByRole('button', { name: 'New chat', exact: true })).toBeDisabled()

    requests[0].resolve()
    await expect(page).toHaveURL(/\/chats\/created-1$/)
    expect(await input.evaluate(el => el.isConnected)).toBe(true)
    await expect(message(page)).toHaveValue('A draft written\nbefore creation finishes')
    await expect(message(page)).toBeFocused()
    expect(await message(page).evaluate(el => [el.selectionStart, el.selectionEnd, el.style.height])).toEqual([2, 9, height])
    await expect(page.locator('.composer img')).toHaveCount(1)
    await expect(send(page)).toBeEnabled()
    expect(state.created).toHaveLength(1)
    expect(temporaryRequests).toEqual([])
    expect(errors).toEqual([])

    await page.getByRole('button', { name: 'Remove draft.png', exact: true }).click()
    await send(page).click()
    await expect.poll(() => state.sent.length).toBe(1)
    expect(state.sent[0].text).toBe('A draft written\nbefore creation finishes')
    expect(await page.evaluate(() => window.history.state.back)).toBe('/chats')
    await page.goBack()
    await expect(page).toHaveURL(/\/chats$/) // Back must not recreate the temporary chat.
    expect(requests).toHaveLength(1)
  })
}

test('catalog discovery for remembered settings does not block typing or use an invalid agent', async ({ page, context }) => {
  const state = await mockAgents(context)
  const catalog = deferred()
  state.catalogGate = catalog.promise
  const requests = await pauseCreations(context)
  const settings = { agent_id: 'removed-agent', model: 'test/model', agent_set: 'research', reasoning_effort: 'high', tools: [], project_ids: [], packages: [] }
  await page.addInitScript(({ key, settings, accountId }) => {
    localStorage.setItem(`${key}:${encodeURIComponent(`${location.origin}/account/${encodeURIComponent(accountId)}`)}`, JSON.stringify(settings))
  }, { key: LAST_CHAT_SETTINGS_KEY, settings, accountId: fixtureAccount.user.id })
  await page.goto('/chats')
  await newChat(page)
  await expect(message(page)).toBeFocused()
  await message(page).fill('Typing while defaults are loading')
  await expect(send(page)).toBeDisabled()
  expect(requests).toHaveLength(0)
  catalog.resolve()
  await expect.poll(() => requests.length).toBe(1)
  await expect(message(page)).toHaveValue('Typing while defaults are loading')
  requests[0].resolve()
  await expect(page).toHaveURL(/\/chats\/created-1$/)
  await expect(message(page)).toHaveValue('Typing while defaults are loading')
  expect(state.created[0]).toEqual({ ...settings, agent_id: null, system_prompt: '', agent_customized: false })
})

test('a direct draft route tolerates initial discovery being superseded by a live refresh', async ({ page, context }) => {
  const state = await mockAgents(context)
  const catalog = deferred()
  state.catalogGate = catalog.promise
  state.pendingEvents.push('connected')
  const settings = { agent_id: null, model: 'test/model', agent_set: 'research', tools: [], project_ids: [] }
  await page.addInitScript(({ key, settings, accountId }) => {
    localStorage.setItem(`${key}:${encodeURIComponent(`${location.origin}/account/${encodeURIComponent(accountId)}`)}`, JSON.stringify(settings))
  }, { key: LAST_CHAT_SETTINGS_KEY, settings, accountId: fixtureAccount.user.id })
  await page.goto('/chats/new')
  await message(page).fill('Keep typing during initial discovery')
  await expect.poll(() => state.catalogReads).toBeGreaterThanOrEqual(2)
  catalog.resolve()
  await expect(page).toHaveURL(/\/chats\/created-1$/)
  await expect(message(page)).toHaveValue('Keep typing during initial discovery')
  await expect(send(page)).toBeEnabled()
  expect(state.created).toHaveLength(1)
  expect(state.created[0]).toMatchObject(settings)
})

test('failed creation keeps text and images editable and retry creates only one chat', async ({ page, context }) => {
  const state = await mockAgents(context)
  state.chatFailure = true
  const requests = await pauseCreations(context)
  await page.goto('/chats')
  await newChat(page)
  await message(page).fill('Keep this draft')
  await page.locator('input[type=file]').setInputFiles(image)
  await expect.poll(() => requests.length).toBe(1)
  requests[0].resolve()
  await expect(page.getByRole('alert')).toContainText('Could not create chat')
  await expect(page.getByRole('link', { name: 'Review defaults', exact: true })).toBeVisible()
  await expect(message(page)).toBeEditable()
  await expect(message(page)).toHaveValue('Keep this draft')
  await expect(page.locator('.composer img')).toHaveCount(1)
  await expect(send(page)).toBeDisabled()
  await message(page).fill('Keep this edited draft')
  state.chatFailure = false
  await page.getByRole('button', { name: 'Retry creation', exact: true }).click()
  await expect(message(page)).toBeFocused()
  await expect(page.getByRole('button', { name: 'Retry creation', exact: true })).toHaveCount(0)
  await expect.poll(() => requests.length).toBe(2)
  await message(page).press('End')
  await message(page).pressSequentially(' during retry')
  requests[1].resolve()
  await expect(page).toHaveURL(/\/chats\/created-1$/)
  await expect(message(page)).toHaveValue('Keep this edited draft during retry')
  await expect(page.locator('.composer img')).toHaveCount(1)
  await expect(send(page)).toBeEnabled()
  expect(state.created).toHaveLength(1)
  expect(state.sent).toEqual([])
})

test('catalog failure is retryable without losing the new-chat draft', async ({ page, context }) => {
  const state = await mockAgents(context)
  state.catalogFailure = true
  const settings = { agent_id: null, model: 'test/model', agent_set: 'default', tools: null, project_ids: [] }
  await page.addInitScript(({ key, settings, accountId }) => {
    localStorage.setItem(`${key}:${encodeURIComponent(`${location.origin}/account/${encodeURIComponent(accountId)}`)}`, JSON.stringify(settings))
  }, { key: LAST_CHAT_SETTINGS_KEY, settings, accountId: fixtureAccount.user.id })
  await page.goto('/chats')
  await newChat(page)
  await message(page).fill('Still here after failed discovery')
  await expect(page.getByRole('alert')).toContainText('Catalog unavailable')
  expect(state.created).toEqual([])
  state.catalogFailure = false
  await page.getByRole('button', { name: 'Retry creation', exact: true }).click()
  await expect(page).toHaveURL(/\/chats\/created-1$/)
  await expect(message(page)).toHaveValue('Still here after failed discovery')
  await expect(send(page)).toBeEnabled()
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
    else {
      await message(page).fill('Do not send this to another chat')
      await send(page).click()
    }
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
  await mockAgents(context)
  const requests = await pauseCreations(context)
  await page.goto('/chats')
  await newChat(page)
  await expect.poll(() => requests.length).toBe(1)
  await chatRow(page, 'alpha').click()
  await newChat(page)
  await expect.poll(() => requests.length).toBe(2)
  await message(page).fill('This belongs to the second new chat')
  requests[0].resolve()
  await expect(chatRow(page, 'created-1')).toBeVisible()
  await expect(page).toHaveURL(/\/chats\/new$/)
  await expect(message(page)).toHaveValue('This belongs to the second new chat')
  await expect(send(page)).toBeDisabled()
  requests[1].resolve()
  await expect(page).toHaveURL(/\/chats\/created-2$/)
  await expect(message(page)).toHaveValue('This belongs to the second new chat')
  await expect(send(page)).toBeEnabled()
})

test('leaving the chat view invalidates its pending creation', async ({ page, context }) => {
  await mockAgents(context)
  const requests = await pauseCreations(context)
  await page.goto('/chats')
  await newChat(page)
  await expect.poll(() => requests.length).toBe(1)
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Settings', exact: true }).click()
  requests[0].resolve()
  // Returning to the list after the response must not resurrect its old draft.
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Chats', exact: true }).click()
  await expect(chatRow(page, 'created-1')).toBeVisible()
  await expect(page).toHaveURL(/\/chats$/)
  await expect(message(page)).toHaveValue('')
})
