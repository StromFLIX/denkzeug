import { test, expect, fixtureAccount, fulfillAccount } from './account-fixture.js'

const chrome = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36'
const iphone = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_3 like Mac OS X) AppleWebKit/605.1.15 Version/18.3 Mobile/15E148 Safari/604.1'
async function fixture (page, context, options = {}) {
  const now = Date.now() / 1000
  const state = { calls: [], failed: false, delayed: false, logoutFailed: false, user: structuredClone(fixtureAccount.user), sessions: [
    { id: fixtureAccount.session_id, current: true, device: chrome, created_at: now - 86400, last_seen_at: now - 120, expires_at: now + 86400 },
    { id: 'iphone', current: false, device: iphone, created_at: now - 7200, last_seen_at: now - 3600, expires_at: now + 86400 },
    { id: 'native', native: true, current: false, device: 'Mozilla/5.0 (Linux; Android 10; K) Chrome/133 Mobile Safari/537.36', last_seen_at: now - 86400 },
    { id: 'unknown', current: false, device: '<img src=x onerror=alert(1)>', last_seen_at: 'invalid' }
  ], ...options }
  await context.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/events') return route.fulfill({ contentType: 'text/event-stream', body: ': connected\n\n' })
    const key = path.split('/').pop()
    return route.fulfill({ json: key === 'catalog' ? { models: [], tools: [], agent_sets: [] } : { [key]: [] } })
  })
  await page.route('**/api/auth/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname
    state.calls.push({ path, method: request.method(), body: request.postData() ? request.postDataJSON() : null, headers: request.headers() })
    if (path === '/api/auth/me') return route.fulfill({ json: { ...fixtureAccount, user: state.user } })
    if (path === '/api/auth/profile') {
      if (state.profileFailed) return route.fulfill({ status: 503, json: { detail: 'Profile could not be saved.' } })
      Object.assign(state.user, request.postDataJSON()); return route.fulfill({ json: {} })
    }
    if (path === '/api/auth/sessions') {
      if (state.delayed) await new Promise(resolve => { state.releaseLoad = resolve })
      return route.fulfill(state.failed ? { status: 503, json: { detail: 'Could not load devices.' } } : { json: { sessions: state.sessions } })
    }
    if (path === '/api/auth/logout' && request.postDataJSON()?.other_devices) { state.sessions = state.sessions.filter(session => session.current); return route.fulfill({ json: { revoked: true } }) }
    if (path.startsWith('/api/auth/sessions/')) { state.sessions = state.sessions.filter(session => !path.endsWith(session.id)); return route.fulfill({ json: { revoked: true } }) }
    if (path === '/api/auth/logout' && state.logoutFailed) return route.fulfill({ status: 503, json: { detail: 'Sign out failed. Try again.' } })
    return fulfillAccount(route)
  })
  return state
}

for (const [hash, heading, tab] of [['profile', 'Profile', 'profile'], ['password', 'Password', 'password'], ['sessions', 'Devices & sessions', 'devices']]) {
  test(`account deep link #account-${hash} reveals the ${tab} subview`, async ({ page, context }) => {
    await fixture(page, context)
    await page.goto(`/settings/account#account-${hash}`)
    await expect(page.getByRole('heading', { name: heading, exact: true, level: 1 })).toBeVisible()
    await expect(page).toHaveURL(`/settings/account/${tab}`)
    await expect(page.getByRole('navigation', { name: 'Settings categories' }).getByRole('link', { name: heading, exact: true })).toHaveAttribute('aria-current', 'page')
    await expect(page.locator('.account-form')).toHaveCount(hash === 'sessions' ? 0 : 1)
  })
}

test('initial loading, failed loading and successful empty list are distinct and retryable', async ({ page, context }) => {
  const state = await fixture(page, context, { delayed: true, failed: true, sessions: [] })
  await page.goto('/settings/account#account-sessions')
  await expect(page.getByRole('status').filter({ hasText: 'Loading account settings' })).toBeVisible()
  await expect(page.getByText('No active sessions found.')).toBeHidden()
  await expect.poll(() => !!state.releaseLoad).toBeTruthy()
  state.delayed = false; state.releaseLoad()
  await expect(page.getByRole('alert')).toHaveText('Could not load devices.')
  await expect(page.getByText('No active sessions found.')).toBeHidden()
  await expect(page.getByRole('button', { name: 'Sign out all devices' })).toBeHidden()
  state.failed = false
  await page.getByRole('button', { name: 'Retry loading' }).click()
  await expect(page.getByText('No active sessions found.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Retry loading' })).toBeHidden()
  await expect(page.getByRole('button', { name: 'Sign out other devices' })).toBeDisabled()
})

test('device summaries keep raw untrusted UA and exact dates in Details', async ({ page, context }, testInfo) => {
  await fixture(page, context)
  await page.goto('/settings/account#account-sessions')
  const current = page.locator('.device-row').filter({ hasText: 'This device' })
  await expect(current.getByText('Chrome on Mac', { exact: true })).toBeVisible()
  await expect(current.getByText('Active 2 minutes ago')).toBeVisible()
  await expect(page.getByText('Safari on iPhone', { exact: true })).toBeVisible()
  await expect(page.getByText('Denkzeug app on Android', { exact: true })).toBeVisible()
  await expect(page.getByText('Unknown browser on Unknown device', { exact: true })).toBeVisible()
  await page.locator('.settings__body').evaluate(node => { node.scrollTop = 0 })
  await page.screenshot({ path: testInfo.outputPath('devices-desktop.png') })
  await expect(current.locator('.device-agent')).toBeHidden()
  await current.locator('summary').click()
  await expect(current.locator('.device-agent')).toHaveText(chrome)
  await expect(current.locator('dt')).toHaveText(['Signed in', 'Last active', 'Expires', 'Session type', 'User agent'])
  await expect(current.locator('dd').first()).not.toHaveText('Unknown')
  const unknown = page.locator('.device-row').filter({ hasText: 'Unknown browser' })
  await unknown.locator('summary').click()
  await expect(unknown.locator('.device-agent')).toHaveText('<img src=x onerror=alert(1)>')
  await expect(unknown.locator('img')).toHaveCount(0)
})

test('other device sign out and bulk sign out preserve this account; current uses existing logout', async ({ page, context }) => {
  const state = await fixture(page, context)
  await page.goto('/settings/account#account-sessions')
  await page.getByRole('button', { name: 'Sign out Safari on iPhone', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Device signed out.' })).toBeVisible()
  expect(state.calls.find(call => call.path === '/api/auth/sessions/iphone').headers['x-csrf-token']).toBe('fixture-csrf')
  page.once('dialog', dialog => dialog.accept())
  await page.getByRole('button', { name: 'Sign out other devices' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'This device is still signed in.' })).toBeVisible()
  await expect(page.locator('.device-row')).toHaveCount(1)
  expect(state.calls.find(call => call.path === '/api/auth/logout' && call.body.other_devices).headers['x-csrf-token']).toBe('fixture-csrf')
  await page.getByRole('button', { name: 'Sign out this device' }).click()
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible()
  expect(state.calls.find(call => call.path === '/api/auth/logout' && !call.body.other_devices).body).toEqual({ all_devices: false })
  expect(state.calls.some(call => call.path === `/api/auth/sessions/${fixtureAccount.session_id}`)).toBeFalsy()
})

test('all-device logout retains its existing payload and failures do not close the account', async ({ page, context }) => {
  const state = await fixture(page, context, { logoutFailed: true })
  await page.goto('/settings/account#account-sessions')
  page.once('dialog', dialog => dialog.accept())
  await page.getByRole('button', { name: 'Sign out all devices' }).click()
  await expect(page.getByRole('alert')).toHaveText('Sign out failed. Try again.')
  await expect(page.getByText('This device', { exact: true })).toBeVisible()
  state.logoutFailed = false
  page.once('dialog', dialog => dialog.accept())
  await page.getByRole('button', { name: 'Sign out all devices' }).click()
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible()
  expect(state.calls.filter(call => call.path === '/api/auth/logout').every(call => call.body.all_devices === true)).toBeTruthy()
})

test('account drafts survive subviews, block accidental leave and logout, and reset after saving', async ({ page, context }) => {
  const state = await fixture(page, context)
  await page.goto('/settings/account/profile')
  await page.getByLabel('Display name', { exact: true }).fill('Unsaved name')
  const tabs = page.getByRole('navigation', { name: 'Settings categories' })
  await tabs.getByRole('link', { name: 'Password', exact: true }).click()
  await page.getByLabel('New password', { exact: true }).fill('a private unsaved password')
  await tabs.getByRole('link', { name: 'Profile', exact: true }).click()
  await expect(page.getByLabel('Display name', { exact: true })).toHaveValue('Unsaved name')
  expect(await page.evaluate(() => { const event = new Event('beforeunload', { cancelable: true }); dispatchEvent(event); return event.defaultPrevented })).toBeTruthy()
  page.once('dialog', dialog => dialog.dismiss())
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Chats', exact: true }).click()
  await expect(page).toHaveURL(/\/settings\/account/)
  await tabs.getByRole('link', { name: 'Profile & security', exact: true }).click()
  page.once('dialog', dialog => dialog.dismiss())
  await page.getByRole('button', { name: 'Sign out', exact: true }).click()
  await page.getByRole('navigation', { name: 'Profile & security pages' }).getByRole('link', { name: /^Profile / }).click()
  expect(state.calls.some(call => call.path === '/api/auth/logout')).toBeFalsy()
  await page.getByRole('button', { name: 'Save profile', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Profile saved.' })).toBeVisible()
  // The separate password draft is still protected even after saving Profile.
  await tabs.getByRole('link', { name: 'Password', exact: true }).click()
  await expect(page.getByLabel('New password', { exact: true })).toHaveValue('a private unsaved password')
  page.once('dialog', dialog => dialog.accept())
  await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Chats', exact: true }).click()
  await expect(page).toHaveURL(/\/chats/)
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain('a private unsaved password')
})

test('failed profile saves preserve drafts; saving clears the leave warning', async ({ page, context }) => {
  const state = await fixture(page, context, { profileFailed: true })
  await page.goto('/settings/account/profile')
  await page.getByLabel('Display name', { exact: true }).fill('Updated profile')
  await page.getByRole('button', { name: 'Save profile', exact: true }).click()
  await expect(page.getByRole('alert')).toHaveText('Profile could not be saved.')
  await expect(page.getByLabel('Display name', { exact: true })).toHaveValue('Updated profile')
  page.once('dialog', dialog => dialog.dismiss())
  await page.getByRole('navigation', { name: 'Settings categories' }).getByRole('link', { name: 'Users', exact: true }).click()
  await expect(page).toHaveURL(/\/settings\/account/)
  state.profileFailed = false
  await page.getByRole('button', { name: 'Save profile', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Profile saved.' })).toBeVisible()
  expect(await page.evaluate(() => { const event = new Event('beforeunload', { cancelable: true }); dispatchEvent(event); return event.defaultPrevented })).toBeFalsy()
})

test('password subview validates confirmation and preserves the existing sign-out-on-change behavior', async ({ page, context }) => {
  const state = await fixture(page, context)
  await page.goto('/settings/account#account-password')
  await page.getByLabel('Current password', { exact: true }).fill('old account passphrase')
  await page.getByLabel('New password', { exact: true }).fill('a different private password')
  await page.getByLabel('Confirm new password', { exact: true }).fill('a mismatching private password')
  await page.getByRole('button', { name: 'Change password', exact: true }).click()
  await expect(page.getByRole('alert')).toHaveText('Passwords do not match.')
  expect(state.calls.some(call => call.path === '/api/auth/change-password')).toBeFalsy()
  await page.getByLabel('Confirm new password', { exact: true }).fill('a different private password')
  await page.getByRole('button', { name: 'Change password', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible()
  expect(state.calls.find(call => call.path === '/api/auth/change-password').headers['x-csrf-token']).toBe('fixture-csrf')
})

for (const width of [320, 390]) test(`mobile devices fit at ${width}px with 44px targets in light and dark`, async ({ page, context }, testInfo) => {
  await fixture(page, context)
  await page.setViewportSize({ width, height: 800 })
  await page.goto('/settings/account#account-sessions')
  await expect(page.locator('.device-row')).toHaveCount(4)
  for (const scheme of ['light', 'dark']) {
    await page.goto('/settings/appearance/themes')
    await page.getByRole('button', { name: scheme === 'dark' ? 'Denkzeug night theme' : 'Denkzeug theme', exact: true }).click()
    await expect(page.locator('html')).toHaveAttribute('data-color-scheme', scheme)
    await page.goto('/settings/account#account-sessions')
    await page.locator('.device-row').first().locator('summary').click()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
    const sizes = await page.locator('.account-settings button, .settings__parent, .device-details summary').evaluateAll(nodes => nodes.filter(node => node.getClientRects().length).map(node => node.getBoundingClientRect().height))
    expect(sizes.every(height => height >= 44)).toBeTruthy()
    await page.locator('.device-row').first().locator('summary').click()
    await page.locator('#account-sessions').evaluate(node => node.scrollIntoView({ block: 'start' }))
    await expect(page.getByRole('button', { name: 'Back to Profile & security', exact: true })).toBeInViewport()
    await expect(page.getByText('Chrome on Mac', { exact: true })).toBeInViewport()
    await page.screenshot({ path: testInfo.outputPath(`devices-mobile-${width}-${scheme}.png`) })
  }
  await page.getByRole('button', { name: 'Back to Profile & security', exact: true }).click()
  await page.getByRole('navigation', { name: 'Profile & security pages' }).getByRole('link', { name: /^Profile / }).click()
  await expect(page.getByLabel('Display name', { exact: true })).toHaveCSS('font-size', '16px')
})
