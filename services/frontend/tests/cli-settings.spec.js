import { test, expect } from '@playwright/test'

const original = { enabled: true, default_agent_id: null, browser_prompts: true, share_tool_details: true }
const unixCommand = "curl -fsSL 'https://example.denkzeug.ai/install.sh' | sh -s -- --launch"
const windowsCommand = "& ([scriptblock]::Create((Invoke-WebRequest -UseBasicParsing 'https://example.denkzeug.ai/install.ps1').Content)) -Launch"
const fixtures = [
  { id: 'key_1', name: 'CLI · Studio Mac', status: 'Online', created_at: 1779253000, last_seen_at: 1781008400, expires_at: 1787029000 },
  { id: 'key_2', name: 'Home server', status: 'Offline', created_at: 1779254000, last_seen_at: 1781007400, expires_at: null },
  { id: 'key_3', name: 'Old laptop', status: 'Revoked', created_at: 1779256400, last_seen_at: 1781006400, expires_at: 1787029000 }
]

async function mockSettings (page, devices = fixtures, origin = 'https://example.denkzeug.ai') {
  const user = { id: 'alice', username: 'alice', display_name: 'Alice', role: 'member', status: 'active', must_change_password: false }
  let preferences = { ...original }
  devices = structuredClone(devices)
  const saved = []
  const revoked = []
  await page.route('**/api/**', route => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    const json = value => route.fulfill({ json: value })
    if (path === '/api/auth/meta') return json({ setup_required: false, registration_mode: 'invite_only', providers: [], native_min_version: 1 })
    if (path === '/api/auth/me') return json({ user, csrf_token: 'fixture-csrf', session_id: 'fixture-session' })
    if (path === '/api/settings/cli') {
      if (request.method() === 'PUT') {
        preferences = request.postDataJSON()
        saved.push(preferences)
        return json(preferences)
      }
      return json({ preferences, devices, origin, agents: [{ id: 'reviewer', name: 'Code reviewer' }] })
    }
    if (request.method() === 'DELETE' && path.startsWith('/api/tokens/')) {
      revoked.push(path.split('/').at(-1))
      return json({ ok: true })
    }
    if (path === '/api/events') return route.fulfill({ contentType: 'text/event-stream', body: 'data: {"kind":"connected"}\n\n' })
    return json({ chats: [], agents: [], models: [], tools: [], workflows: [], runs: [], projects: [] })
  })
  return { saved, revoked, setDevices: next => { devices = next } }
}

test('member manages account defaults and revokes an individual CLI key', async ({ page }) => {
  const { saved, revoked } = await mockSettings(page)
  await page.goto('/settings/cli')
  await expect(page.getByRole('heading', { name: 'CLI access', exact: true })).toBeVisible()
  const access = page.getByRole('switch', { name: 'Allow CLI access' })
  await expect(access).toBeChecked()
  await access.uncheck()
  await page.getByRole('combobox', { name: 'Default agent' }).selectOption('reviewer')
  await page.getByRole('switch', { name: 'Share local tool previews by default' }).uncheck()
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByText('CLI settings saved.')).toBeVisible()
  expect(saved).toEqual([{ ...original, enabled: false, default_agent_id: 'reviewer', share_tool_details: false }])
  await expect(page.getByText('Enable CLI access to pair a terminal.')).toBeVisible()
  const table = page.getByRole('table', { name: 'CLI devices' })
  const mac = table.getByRole('row').filter({ hasText: 'Studio Mac' })
  await expect(mac.getByText('Offline')).toBeVisible()
  await mac.getByRole('button', { name: /Actions for/ }).press('ArrowDown')
  await expect(page.getByRole('menuitem', { name: 'View key activity' })).toBeFocused()
  page.once('dialog', dialog => dialog.accept())
  await page.getByRole('menuitem', { name: 'Revoke key' }).click()
  await expect(mac.getByText('Revoked')).toBeVisible()
  expect(revoked).toEqual(['key_1'])
})

test('devices show five at a time and clamp the page after refresh', async ({ page }) => {
  const { setDevices } = await mockSettings(page, [...fixtures, ...[4, 5, 6, 7].map(n => ({ ...fixtures[1], id: `key_${n}`, name: `Device ${n}` }))])
  await page.goto('/settings/cli')
  const rows = page.getByRole('table', { name: 'CLI devices' }).locator('tbody tr')
  const pagination = page.getByRole('navigation', { name: 'CLI device pages' })
  const previous = pagination.getByRole('button', { name: 'Previous' })
  const next = pagination.getByRole('button', { name: 'Next' })
  await expect(rows).toHaveCount(5)
  await expect(pagination.getByRole('status')).toHaveText('1–5 of 7')
  await expect(previous).toBeDisabled()
  if (process.env.CLI_PREVIEW_DIR) {
    await page.setViewportSize({ width: 1440, height: 1600 })
    await page.screenshot({ path: `${process.env.CLI_PREVIEW_DIR}/cli-access-desktop.png`, animations: 'disabled' })
  }
  await next.click()
  await expect(next).toBeFocused()
  await expect(next).toBeDisabled()
  await expect(pagination.getByRole('status')).toHaveText('6–7 of 7')
  await expect(rows).toHaveCount(2)
  await expect(rows.first()).toContainText('Device 6')
  await previous.click()
  await expect(rows.first()).toContainText('Studio Mac')
  await next.click()
  setDevices(fixtures)
  await page.getByRole('button', { name: 'Refresh CLI devices' }).click()
  await expect(rows).toHaveCount(3)
  await expect(pagination).toBeHidden()
})

test('CLI access adapts its device table to narrow screens', async ({ page }) => {
  await mockSettings(page)
  await page.goto('/settings/cli')
  const table = page.getByRole('table', { name: 'CLI devices' })
  await expect(table.getByRole('row').filter({ hasText: 'Studio Mac' })).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(table.getByRole('row').filter({ hasText: 'Studio Mac' })).toContainText('Last seen')
  expect(await table.evaluate(el => el.getBoundingClientRect().width)).toBeLessThan(390)
  if (process.env.CLI_PREVIEW_DIR) {
    await table.scrollIntoViewIfNeeded()
    await page.screenshot({ path: `${process.env.CLI_PREVIEW_DIR}/cli-access-mobile.png` })
  }
})

test('setup tabs expose platform install, pairing, manual login and listener on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', {
    value: { writeText: async command => { window.copiedCommand = command } }
  }))
  await mockSettings(page)
  await page.goto('/settings/cli#cli-setup')
  const panel = page.getByRole('tabpanel')
  const command = panel.locator('pre code')
  const copy = panel.getByRole('button', { name: 'Copy command' })
  await expect(command).toHaveJSProperty('textContent', unixCommand)
  await expect(panel.getByRole('link', { name: 'Enter the device code' })).toHaveAttribute('href', '/cli/connect')
  await copy.click()
  await expect(copy).toContainText('Copied')
  expect(await page.evaluate(() => window.copiedCommand)).toBe(unixCommand)
  if (process.env.CLI_PREVIEW_DIR) await page.screenshot({ path: `${process.env.CLI_PREVIEW_DIR}/cli-setup-mobile.png`, animations: 'disabled' })
  const tabs = page.getByRole('tablist', { name: 'CLI setup options' })
  await tabs.getByRole('tab', { name: 'Windows' }).click()
  await expect(command).toHaveJSProperty('textContent', windowsCommand)
  await expect(copy).not.toContainText('Copied')
  await tabs.getByRole('tab', { name: 'API key' }).click()
  await expect(command).toHaveJSProperty('textContent', 'denkzeug login "https://example.denkzeug.ai" --open')
  const listener = tabs.getByRole('tab', { name: 'Listener' })
  await listener.click()
  await expect(listener).toHaveAttribute('aria-selected', 'true')
  await expect(command).toHaveJSProperty('textContent', 'denkzeug listen --name my-terminal')
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})

test('installer is not offered without a configured public URL', async ({ page }) => {
  await mockSettings(page, fixtures, '')
  await page.goto('/settings/cli#cli-setup')
  const panel = page.getByRole('tabpanel')
  await expect(panel).toContainText('set this instance’s public URL')
  await expect(panel.getByRole('button', { name: 'Copy command' })).toBeHidden()
})
