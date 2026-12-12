import { test, expect } from '@playwright/test'

for (const width of [1440, 390]) {
  test(`pair a local CLI through browser sign-in at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 })
    const user = { id: 'alice', username: 'alice', display_name: 'Alice', role: 'member', status: 'active', must_change_password: false }
    let signedIn = false
    const decisions = []
    await page.route('**/api/**', route => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      const json = (value, status = 200) => route.fulfill({ json: value, status })
      if (path === '/api/auth/meta') return json({ setup_required: false, registration_mode: 'invite_only', providers: [], native_min_version: 1 })
      if (path === '/api/auth/login') signedIn = true
      if (['/api/auth/me', '/api/auth/login'].includes(path)) {
        return signedIn ? json({ user, csrf_token: 'fixture-csrf', session_id: 'fixture-session' }) : json({}, 401)
      }
      if (path === '/api/cli/v1/device/review') {
        expect(request.headers()['x-csrf-token']).toBe('fixture-csrf')
        if (request.postDataJSON().user_code !== 'ABCD-EFGH') return json({ detail: 'That code is invalid or expired.' }, 404)
        return json({ name: 'workstation', credential_days: 90, permissions: [
          { scope: 'cli:connect', description: 'Run accessible agents from this device and sync its chats.' },
          { scope: 'cli:tools', description: 'Call the selected agent’s permitted remote tools.' }
        ] })
      }
      if (path === '/api/cli/v1/device/decide') {
        decisions.push(request.postDataJSON())
        return json({ approved: true })
      }
      if (path === '/api/events') return route.fulfill({ contentType: 'text/event-stream', body: 'data: {"kind":"connected"}\n\n' })
      return json({ chats: [], agents: [], models: [], tools: [], workflows: [], runs: [], projects: [] })
    })
    await page.goto('/cli/connect')
    await expect(page.getByRole('heading', { name: 'Connect Denkzeug CLI' })).toHaveCount(0)
    await page.getByLabel('Username', { exact: true }).fill('alice')
    await page.getByLabel('Password', { exact: true }).fill('long-password-123')
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
    await expect(page).toHaveURL(/\/cli\/connect$/)
    await page.getByLabel('Device code').fill('WWWW-AAAA')
    await page.getByRole('button', { name: 'Review permissions' }).click()
    await expect(page.getByRole('alert')).toHaveText('That code is invalid or expired.')
    await page.getByLabel('Device code').fill('ABCD-EFGH')
    await page.getByRole('button', { name: 'Review permissions' }).click()
    await expect(page.getByRole('heading', { name: 'Requested permissions' })).toBeVisible()
    await expect(page.getByText('cli:connect', { exact: true })).toBeVisible()
    await expect(page.getByText('cli:tools', { exact: true })).toBeVisible()
    await expect(page.getByText('Connect workstation as Alice.')).toBeVisible()
    expect(await page.locator('body').evaluate(body => body.scrollWidth <= innerWidth)).toBe(true)
    await page.screenshot({ path: testInfo.outputPath('cli-consent.png'), scale: 'css' })
    await page.getByRole('checkbox', { name: /Use remote tools/ }).uncheck()
    expect(decisions).toEqual([])
    await page.getByRole('button', { name: 'Approve device' }).click()
    await expect(page.getByText(/Device approved. Return to your terminal/)).toBeVisible()
    expect(decisions).toEqual([{ user_code: 'ABCD-EFGH', approve: true, allow_tools: false }])
  })
}
