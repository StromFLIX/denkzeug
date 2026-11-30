import { test, expect } from './account-fixture.js'
import { PREFERENCES_KEY } from '../src/preferences-schema.js'

async function mockApi (context, health) {
  await context.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/system') return route.fulfill({ json: {
      components: health === 'unknown' ? [] : [{ name: 'temporal', status: health }]
    } })
    if (path === '/api/events') return route.fulfill({ contentType: 'text/event-stream', body: ': connected\n\n' })
    const key = path.split('/').pop()
    return route.fulfill({ json: key === 'catalog' ? { models: [], tools: [], agent_sets: [] } : { [key]: [] } })
  })
}

for (const width of [1440, 901, 900, 390]) {
  for (const health of ['ok', 'degraded', 'unknown']) {
    test(`settings navigation at ${width}px with ${health} health`, async ({ page, context }) => {
      await mockApi(context, health)
      await page.setViewportSize({ width, height: 900 })
      await page.goto('/chats')

      const desktop = width > 900
      const settings = page.getByRole('link', { name: 'Settings', exact: true })
      await expect(settings).toHaveCount(1)
      await expect(settings).toBeVisible()
      await expect(page.getByRole('button', { name: 'Account menu' })).toHaveCount(0)
      const rail = page.getByRole('navigation', { name: 'Main navigation' })
      await expect(rail.getByRole('link', { name: 'Settings', exact: true })).toBeVisible()
      await expect(settings).toHaveCSS('text-decoration-line', 'none')
      await settings.hover()
      await expect(settings).toHaveCSS('text-decoration-line', 'none')
      await settings.focus()
      await expect(settings).toHaveCSS('text-decoration-line', 'none')
      await expect(settings).toHaveAttribute('href', `/settings/${health === 'degraded' ? 'system' : 'account'}`)
      await expect(settings.locator('.dot')).toHaveCount(health === 'ok' ? 0 : 1)
      if (health === 'degraded') await expect(settings.locator('.dot')).toHaveClass(/dot--bad/)

      if (!desktop) {
        await expect(rail.locator('.rail__label')).toHaveText(['Chats', 'Workflows', 'Settings'])
        const dock = await rail.boundingBox()
        expect(dock.y).toBeGreaterThan(800)
        expect(dock.width).toBeLessThan(width)
      }

      await settings.press('Enter')
      await expect(page).toHaveURL(`/settings/${health === 'degraded' ? 'system' : 'account'}`)
      await expect(rail).toBeInViewport({ ratio: 1 })
      await expect(settings).toHaveAttribute('aria-current', 'page')
      if (health !== 'degraded') {
        await expect(page.getByRole('button', { name: 'Sign out', exact: true })).toBeInViewport()
        await expect(page.getByRole('button', { name: 'Switch workspace' })).toHaveCount(0)
      }
    })
  }
}

for (const width of [320, 900]) {
  test(`mobile settings deep links and categories keep the dock at ${width}px`, async ({ page, context }, testInfo) => {
    await mockApi(context, 'ok')
    await context.addInitScript(key => localStorage.setItem(key, JSON.stringify({ interfaceSize: 150 })), PREFERENCES_KEY)
    await page.setViewportSize({ width, height: 640 })
    await page.goto('/settings/account#account-sessions')
    const nav = page.getByRole('navigation', { name: 'Main navigation' })
    const body = page.locator('.settings__body')
    await expect(nav).toBeInViewport({ ratio: 1 })
    await expect(nav.locator('.rail__label')).toHaveText(['Chats', 'Workflows', 'Settings'])
    const [content, dock] = await Promise.all([body.boundingBox(), nav.boundingBox()])
    expect(content.y + content.height).toBeLessThan(dock.y)
    if (width < 760) {
      await page.getByRole('button', { name: /^Settings category:/ }).click()
      const categories = page.getByRole('navigation', { name: 'Settings categories' })
      await expect(categories).toBeVisible()
      const box = await categories.boundingBox()
      expect(box.y + box.height).toBeLessThan(dock.y)
      await categories.getByRole('link', { name: 'Chat defaults', exact: true }).click()
      await expect(nav).toBeInViewport({ ratio: 1 })
    }
    await page.reload()
    await expect(nav).toBeInViewport({ ratio: 1 })
    await page.screenshot({ path: testInfo.outputPath('mobile-settings-dock.png') })
    await nav.getByRole('link', { name: 'Workflows', exact: true }).click()
    await expect(page).toHaveURL('/workflows')
    await nav.getByRole('link', { name: 'Settings', exact: true }).click()
    await expect(nav).toBeInViewport({ ratio: 1 })
    await nav.getByRole('link', { name: 'Chats', exact: true }).click()
    await expect(page).toHaveURL('/chats')
  })
}

test('native workspace switching is available from the Settings session section', async ({ context, page }) => {
  await mockApi(context, 'ok')
  await context.addInitScript(() => {
    globalThis.denkzeugDesktop = {}
    localStorage.setItem('nautionette.server', location.origin)
  })
  await page.goto('/settings/account')
  const logout = page.waitForRequest(request => new URL(request.url()).pathname === '/api/auth/logout')
  await page.getByRole('button', { name: 'Switch workspace' }).click()
  expect((await logout).postDataJSON()).toEqual({ all_devices: false })
  await expect(page.getByRole('textbox', { name: 'Server address' })).toBeVisible()
  await expect.poll(() => page.evaluate(() => localStorage.getItem('nautionette.server'))).toBeNull()
})

test('settings stays in the navigation when it moves between the top bar and floating dock', async ({ page, context }) => {
  await mockApi(context, 'ok')
  await page.goto('/chats')
  for (const width of [1440, 390, 1440]) {
    await page.setViewportSize({ width, height: 900 })
    await expect(page.getByRole('link', { name: 'Settings', exact: true })).toHaveCount(1)
    const links = page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link')
    await expect(links.last()).toHaveAccessibleName('Settings')
  }
})
