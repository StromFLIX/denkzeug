import { test, expect } from './account-fixture.js'
import { mockAgents } from './agent-fixture.js'
import { mockDesign } from './design-fixture.js'
import { PREFERENCES_KEY } from '../src/preferences-schema.js'
import { workspaceSearch } from './helpers.js'

const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=', 'base64')
test.use({ hasTouch: true, isMobile: true, viewport: { width: 320, height: 568 } })

test('native first launch tests the server before offering invitation and reset paths', async ({ context, page }) => {
  const server = 'https://workspace.example.test'
  await context.addInitScript(() => { window.Capacitor = { isNativePlatform: () => true, getPlatform: () => 'ios' } })
  const calls = []
  let available = false
  await page.route(`${server}/api/auth/**`, route => {
    calls.push(new URL(route.request().url()).pathname)
    return route.fulfill({ status: available ? 200 : 503, headers: { 'Access-Control-Allow-Origin': '*' }, json: available
      ? { setup_required: false, registration_mode: 'invite_only', mail_available: true, native_min_version: 1 }
      : { detail: 'Workspace is not reachable' } })
  })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'Connect to your workspace' })).toBeVisible()
  await expect(page.getByLabel('Username', { exact: true })).toHaveCount(0)
  const address = page.getByLabel('Server address')
  await address.fill(server)
  await page.getByRole('button', { name: 'Connect', exact: true }).tap()
  await expect(page.getByRole('alert')).toHaveText('Workspace is not reachable')
  expect(await page.evaluate(() => localStorage.getItem('nautionette.server'))).toBeNull()
  await expect(address).toHaveValue(server)
  available = true
  await page.getByRole('button', { name: 'Connect', exact: true }).tap()
  const invite = page.getByRole('button', { name: 'Use an invitation', exact: true })
  await expect(invite).toBeInViewport({ ratio: 1 })
  await invite.tap()
  await expect(page.getByLabel('Invitation code or link')).toBeVisible()
  await page.getByRole('button', { name: 'Back to sign in' }).tap()
  await page.getByRole('button', { name: 'Forgot password?' }).tap()
  await expect(page.getByLabel('Recovery email', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Use a reset code' })).toBeVisible()
  expect(calls).toEqual(['/api/auth/meta', '/api/auth/meta'])
  await page.getByRole('button', { name: 'Change server' }).tap()
  await expect(address).toBeVisible()
})

test('long drafts with attachments keep previews, Send and chat visible even with a notice', async ({ page, context }, testInfo) => {
  const state = await mockDesign(context)
  await context.addInitScript(() => {
    const write = Storage.prototype.setItem
    Storage.prototype.setItem = function (key, value) {
      if (key.startsWith('nautionette.composer-drafts.')) throw new DOMException('Draft journal is full', 'QuotaExceededError')
      return write.call(this, key, value)
    }
  })
  await context.route('**/api/chats/alpha/draft', route => route.fulfill({ json: { revision: 0, text: '', attachments: [] } }))
  await page.goto('/chats/alpha')
  const editor = page.getByRole('textbox', { name: 'Message', exact: true })
  await editor.fill('Please summarize the decisions we made and link to the supporting notes. '.repeat(16))
  await page.locator('.composer input[type=file]').setInputFiles(Array.from({ length: 4 }, (_, i) => ({ name: `review-${i}.png`, mimeType: 'image/png', buffer: png })))
  await expect(page.getByRole('region', { name: 'Chat notices' })).toContainText('Could not save this draft on this device')
  await page.setViewportSize({ width: 320, height: 300 })
  const send = page.getByRole('button', { name: 'Send message', exact: true })
  await expect(send).toBeEnabled()
  await expect(send).toBeInViewport({ ratio: 1 })
  await expect(editor).toBeInViewport({ ratio: 1 })
  await expect(page.locator('.thread__body')).toBeInViewport({ ratio: 1 })
  expect((await page.locator('.thread__body').boundingBox()).height).toBeGreaterThanOrEqual(44)
  const strip = page.locator('.composer__attachments')
  await expect(strip).toHaveCSS('flex-wrap', 'nowrap')
  await expect(strip).toBeInViewport({ ratio: 1 })
  await expect(strip.locator('.composer__attachment')).toHaveCount(4)
  expect((await strip.boundingBox()).height).toBeLessThan(80)
  await page.screenshot({ path: testInfo.outputPath('keyboard-composer.png') })
  expect(state.sent).toEqual([])
})

test('workflow title, run action and settings tab fit on a narrow phone', async ({ page, context }, testInfo) => {
  const state = await mockDesign(context)
  state.workflow.schedule = { description: 'Every weekday at 09:00', timezone: 'Europe/Berlin', next_run: Date.now() / 1000 + 300 }
  await page.goto('/workflows/digest')
  const title = page.locator('.workflow-head__identity .pane-head__title')
  await expect(title).toHaveText('Morning digest')
  expect(await title.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await expect(page.getByRole('button', { name: 'Run workflow' })).toBeInViewport({ ratio: 1 })
  const settings = page.getByRole('navigation', { name: 'Workflow views' }).getByRole('button', { name: 'Settings', exact: true })
  await expect(settings).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: testInfo.outputPath('workflow-320.png') })
  await settings.tap()
  await expect(page.getByRole('heading', { name: 'Schedules', exact: true })).toBeVisible()
})

test('mobile keeps contextual list search, bottom navigation and focused chat detail', async ({ page, context }, testInfo) => {
  await mockDesign(context)
  await page.goto('/chats')
  const list = page.locator('.side__list')
  const nav = page.getByRole('navigation', { name: 'Main navigation' })
  await expect(page.getByRole('button', { name: 'Group', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Search chats', exact: true })).toBeInViewport({ ratio: 1 })
  const workflows = nav.getByRole('link', { name: 'Workflows', exact: true })
  await expect(workflows).toBeInViewport({ ratio: 1 })
  await expect(nav.getByRole('link', { name: 'Chats', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(page.locator('.side__head').getByRole('link', { name: 'Settings', exact: true })).toHaveCount(0)
  await workflows.tap()
  await expect(workflows).toHaveAttribute('aria-current', 'page')
  await expect(list.getByRole('link', { name: /Morning digest/ })).toBeVisible()
  await expect(page.getByRole('button', { name: 'New chat', exact: true })).toHaveCount(0)
  await nav.getByRole('link', { name: 'Chats', exact: true }).tap()
  await expect(nav.getByRole('link', { name: 'Chats', exact: true })).toHaveAttribute('aria-current', 'page')
  await page.screenshot({ path: testInfo.outputPath('mobile-chat-list.png') })
  await list.getByText('Design review', { exact: true }).tap()
  await expect(page.getByRole('button', { name: 'Back to chats', exact: true })).toBeInViewport({ ratio: 1 })
  await expect(nav).toBeHidden()
  await expect(page.getByRole('button', { name: 'Search workspace', exact: true })).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('mobile-chat-detail.png') })
})

for (const [width, interfaceSize] of [[390, 125], [320, 150]]) {
  test(`floating chat controls clear the last row at ${width}px and ${interfaceSize}%`, async ({ page, context }, testInfo) => {
    const { data } = await mockDesign(context)
    const chats = Array.from({ length: 28 }, (_, index) => ({
      ...data.chat, id: `chat-${index + 1}`, title: `Chat ${index + 1}`, last_activity_at: data.chat.updated_at - index * 60
    }))
    let finishCreation
    const pendingCreation = new Promise(resolve => { finishCreation = resolve })
    const created = { ...data.chat, id: 'new-from-dock', title: 'New chat' }
    await context.route('**/api/chats', async route => {
      if (route.request().method() !== 'POST') return route.fulfill({ json: { chats } })
      await pendingCreation
      return route.fulfill({ json: created })
    })
    await context.route('**/api/chats/new-from-dock', route => route.fulfill({ json: { ...data, chat: created } }))
    await context.addInitScript(({ key, interfaceSize }) => {
      localStorage.setItem(key, JSON.stringify({ interfaceSize, theme: 'orbit', chatGroupBy: 'date' }))
    }, { key: PREFERENCES_KEY, interfaceSize })
    await page.setViewportSize({ width, height: 640 })
    await page.goto('/chats')
    const list = page.locator('.side__list')
    const last = list.getByRole('link', { name: 'Chat 28', exact: true })
    const nav = page.getByRole('navigation', { name: 'Main navigation' })
    const compose = page.getByRole('button', { name: 'New chat', exact: true })
    await expect(list.locator('.chat-list-item .row-item').last()).toHaveAccessibleName('Chat 28')
    await expect(last).not.toBeInViewport()
    await expect(compose).toBeInViewport({ ratio: 1 })
    await expect(nav).toBeInViewport({ ratio: 1 })
    await expect(page.locator('.side__head').getByRole('button', { name: 'New chat', exact: true })).toHaveCount(0)
    const [dock, button, scrollport] = await Promise.all([nav.boundingBox(), compose.boundingBox(), list.boundingBox()])
    expect(dock.x).toBeGreaterThan(0)
    expect(dock.x + dock.width).toBeLessThan(width)
    expect(dock.y + dock.height).toBeLessThan(scrollport.y + scrollport.height)
    expect(button.x + button.width).toBeGreaterThan(width - 32)
    expect(button.y + button.height).toBeLessThan(dock.y)
    expect(button.width).toBeGreaterThanOrEqual(44)
    await page.screenshot({ path: testInfo.outputPath('mobile-dock-top.png') })

    await list.evaluate(el => { el.scrollTop = el.scrollHeight })
    await expect(last).toBeInViewport({ ratio: 1 })
    const row = await last.boundingBox()
    expect(row.y + row.height).toBeLessThan(button.y)
    expect(await nav.boundingBox()).toEqual(dock)
    expect(await compose.boundingBox()).toEqual(button)
    await page.screenshot({ path: testInfo.outputPath('mobile-dock-end.png') })

    await compose.tap()
    try {
      await expect(page).toHaveURL('/chats/new')
      await expect(nav).toBeHidden()
      await expect(compose).toBeHidden()
      await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toBeVisible()
    } finally { finishCreation() }
    await expect(page).toHaveURL('/chats/new-from-dock')
  })
}

for (const [width, interfaceSize] of [[320, 100], [390, 100], [390, 150], [900, 100]]) {
  test(`mobile tabs fill the dock evenly at ${width}px and ${interfaceSize}%`, async ({ page, context }, testInfo) => {
    await mockDesign(context)
    await context.addInitScript(({ key, interfaceSize }) => localStorage.setItem(key, JSON.stringify({ interfaceSize })), { key: PREFERENCES_KEY, interfaceSize })
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats')
    const nav = page.getByRole('navigation', { name: 'Main navigation' })
    for (const label of ['Chats', 'Workflows', 'Settings']) {
      await nav.getByRole('link', { name: label, exact: true }).click()
      await expect(nav).toBeInViewport({ ratio: 1 })
      const box = await nav.boundingBox()
      const tabs = await nav.getByRole('link').all()
      expect(tabs).toHaveLength(3)
      const bounds = await Promise.all(tabs.map(tab => tab.boundingBox()))
      const left = bounds[0].x - box.x
      const last = bounds.at(-1)
      const right = box.x + box.width - last.x - last.width
      expect(left).toBeLessThanOrEqual(5)
      expect(right).toBeLessThanOrEqual(5)
      expect(Math.abs(left - right)).toBeLessThan(1)
      for (const tab of bounds) expect(Math.abs(tab.width - bounds[0].width)).toBeLessThan(1)
    }
    await page.screenshot({ path: testInfo.outputPath('mobile-dock-even-tabs.png') })
    const before = await nav.getByRole('link').evaluateAll(tabs => tabs.map(tab => ({ x: tab.getBoundingClientRect().x, width: tab.getBoundingClientRect().width })))
    await page.evaluate(() => {
      Object.defineProperty(navigator, 'onLine', { configurable: true, get: () => false })
      window.dispatchEvent(new Event('offline'))
    })
    const connection = nav.getByRole('button', { name: 'Offline. Connection details', exact: true })
    await expect(connection).toBeVisible({ timeout: 6000 })
    const [status, dock] = await Promise.all([connection.boundingBox(), nav.boundingBox()])
    expect(status.y + status.height).toBeLessThan(dock.y)
    expect(status.x).toBeGreaterThanOrEqual(dock.x)
    expect(status.x + status.width).toBeLessThanOrEqual(dock.x + dock.width)
    expect(await nav.getByRole('link').evaluateAll(tabs => tabs.map(tab => ({ x: tab.getBoundingClientRect().x, width: tab.getBoundingClientRect().width })))).toEqual(before)
  })
}

test('settings Back restores agent query and sign-out actions fit at 150%', async ({ page, context }) => {
  const state = await mockAgents(context)
  const agent = state.addAgent('Research Assistant')
  await context.addInitScript(key => localStorage.setItem(key, JSON.stringify({ interfaceSize: 150 })), PREFERENCES_KEY)
  await page.goto(`/chats?agent=${agent.id}`)
  await expect(page.getByRole('heading', { name: agent.name, exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'Settings', exact: true }).tap()
  await page.getByRole('button', { name: 'Search settings', exact: true }).tap()
  const search = workspaceSearch(page)
  await search.getByRole('combobox').fill('devices sessions')
  await search.getByRole('option', { name: 'Devices & sessions', exact: true }).tap()
  await expect(page).toHaveURL('/settings/account/devices')
  const nav = page.getByRole('navigation', { name: 'Main navigation' })
  await expect(nav).toBeInViewport({ ratio: 1 })
  await expect(nav.locator('.rail__label')).toHaveText(['Chats', 'Workflows', 'Settings'])
  await expect(nav.getByRole('link', { name: 'Settings', exact: true })).toHaveAttribute('aria-current', 'page')
  const signOut = page.getByRole('button', { name: 'Sign out all devices', exact: true })
  await signOut.scrollIntoViewIfNeeded()
  await expect(signOut).toBeInViewport({ ratio: 1 })
  const [action, dock] = await Promise.all([signOut.boundingBox(), nav.boundingBox()])
  expect(action.y + action.height).toBeLessThan(dock.y)
  expect(await page.locator('.settings__body').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await page.getByRole('button', { name: 'Back to Profile & security', exact: true }).tap()
  await expect(page).toHaveURL('/settings/account')
  await page.goBack()
  await expect(page).toHaveURL('/settings/account/devices')
  await page.goBack()
  await expect(page).toHaveURL('/settings')
  await page.goBack()
  await expect(page).toHaveURL(`/chats?agent=${agent.id}`)
  await expect(page.getByRole('button', { name: `Chats with ${agent.name}` })).toHaveAttribute('aria-pressed', 'true')
})
