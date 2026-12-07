import { test, expect, fulfillAccount } from './account-fixture.js'
import { PREFERENCES_KEY } from '../src/preferences-schema.js'
const url = 'https://workiq.svc.cloud.microsoft/mcp'
const config = { transport: 'http', url, client_id: 'public-client', scope: 'read offline_access',
  issuer: 'https://login.example.test', redirect_uri: 'http://localhost:12798', response_mode: 'query',
  discovery_fingerprint: 'f'.repeat(64), share_account: true }
const fields = [{ key: 'name', label: 'Name', pattern: '[a-z0-9][a-z0-9-]{0,23}', placeholder: 'linear' },
  { key: 'url', label: 'Endpoint URL', pattern: 'https?://.+', placeholder: 'https://mcp.example.com/mcp' },
  { key: 'token', label: 'Access token', kind: 'secret', optional: true, pattern: '.+' }]
async function mock (context) {
  const state = { starts: [], prepares: [], connects: [], callbacks: [], servers: [], profiles: {}, dismissed: [], demand: true, failConnect: false, failLogin: false, clientRequired: false, config: { ...config }, polls: 0, autoComplete: false }
  await context.route('**/api/**', route => {
    if (new URL(route.request().url()).pathname.startsWith('/api/auth/')) return fulfillAccount(route)
    const path = new URL(route.request().url()).pathname, method = route.request().method()
    if (path === '/api/mcp-oauth/status') return route.fulfill({ json: {
      connections: Object.entries(state.profiles).map(([name, item]) => ({ name, ...item })),
      requests: state.demand ? Object.entries(state.profiles).filter(([name, item]) => item.status === 'reauth_required' && !state.dismissed.includes(`${name}:${item.revision}`))
        .map(([name, item]) => ({ id: `${name}:${item.revision}`, server: name, deadline: Date.now() / 1000 + 180 })) : []
    } })
    if (path === '/api/mcp-oauth/dismiss') {
      state.dismissed.push(...route.request().postDataJSON().requests)
      return route.fulfill({ json: { status: 'failed' } })
    }
    if (path === '/api/mcp-oauth/capabilities') return route.fulfill({ json: { available: false, http: { available: true, web_callback: state.webCallback } } })
    if (path.startsWith('/api/mcp-oauth/connect/')) {
      const payload = route.request().postDataJSON()
      state.connects.push(payload)
      if (state.clientRequired && !payload.client_id) return route.fulfill({ status: 400, json: { detail: { code: 'oauth_client_required', message: 'Enter your approved public client ID once in Advanced settings.' } } })
      if (state.failConnect) return route.fulfill({ status: 502, json: { detail: 'Connection temporarily unavailable' } })
      return route.fulfill({ json: { status: 'oauth_required', config: { ...state.config, url: payload.url } } })
    }
    if (path.startsWith('/api/mcp-oauth/prepare/')) {
      state.prepares.push(route.request().postDataJSON())
      return route.fulfill({ json: state.config })
    }
    if (path.startsWith('/api/mcp-oauth/start/')) { state.starts.push(route.request().postDataJSON()); return route.fulfill({ json: { id: 'http-login' } }) }
    if (path === '/api/mcp-oauth/login/http-login') {
      if (method === 'DELETE') return route.fulfill({ status: 204 })
      if (state.failLogin) return route.fulfill({ json: { status: 'failed', message: 'Provider unavailable; try again' } })
      state.polls++
      if (state.callbacks.length || state.autoComplete && state.polls > 2) {
        state.profiles.workiq = { ...state.config, mode: 'https', status: 'connected', revision: 'new', refreshable: true }
        state.servers = [{ name: 'workiq', url, transport: 'http', managed: true, tool_count: 1, oauth: state.profiles.workiq, credential: { mode: 'stored' } }]
        return route.fulfill({ json: { status: 'complete' } })
      }
      if (state.config.grant_type === 'device_code') return route.fulfill({ json: { status: 'authorizing', device: { verification_uri: 'https://login.example.test/device', verification_uri_complete: 'https://login.example.test/device?code=ABCD', user_code: 'ABCD-EFGH', expires_in: 600, interval: 1 } } })
      if (state.config.grant_type === 'client_credentials') return route.fulfill({ json: { status: 'authorizing', message: 'Authenticating service account…' } })
      if (state.config.callback_mode === 'web') return route.fulfill({ json: { status: 'authorizing', authorization: { id: 'web-capture', callback_mode: 'web', authorization_url: 'https://login.example.test/authorize' } } })
      return route.fulfill({ json: { status: 'authorizing', authorization: { id: 'capture', port: 12798, redirect_uri: config.redirect_uri,
        authorization_url: 'https://login.example.test/authorize', state: 'state', response_mode: 'query' } } })
    }
    if (path === '/api/mcp-oauth/callback/http-login') { state.callbacks.push(route.request().postDataJSON()); return route.fulfill({ json: { status: 'forwarded' } }) }
    if (path.startsWith('/api/mcp-servers')) {
      if (method === 'DELETE') { state.servers = []; state.profiles = {} }
      return route.fulfill({ json: { servers: state.servers, oauth_connections: state.profiles, fields, stdio_fields: [], writable: true } })
    }
    if (path === '/api/events') return route.fulfill({ contentType: 'text/event-stream', body: ': connected\n\n' })
    if (path === '/api/system') return route.fulfill({ json: { version: 'test', components: [] } })
    if (path === '/api/settings') return route.fulfill({ json: { defaults: {}, settings: {} } })
    const key = path.split('/').pop()
    return route.fulfill({ json: key === 'catalog' ? { models: [], tools: [], agent_sets: [{ name: 'default' }] } : { [key]: [] } })
  })
  return state
}
async function native (context) {
  await context.addInitScript(() => {
    localStorage.setItem('nautionette.server', location.origin)
    localStorage.setItem('nautionette.token', 'test-token')
    globalThis.preparedPorts = []
    globalThis.nautionetteDesktop = { oauth: { version: 1,
      prepare: async redirect => { globalThis.preparedPorts.push(redirect); return { id: 'receiver', port: 12798, redirect_uri: redirect } },
      authorize: () => new Promise(resolve => { globalThis.finishLogin = () => resolve({ method: 'GET', fields: { state: 'state', code: 'synthetic-code' } }) }),
      cancel: async () => {}
    } }
  })
}
async function add (page) {
  await page.goto('/settings/mcp/servers')
  await page.getByRole('button', { name: 'Add server', exact: true }).click()
  await page.getByPlaceholder('linear').fill('workiq')
  await page.getByPlaceholder('https://mcp.example.com/mcp').fill(url)
}
for (const width of [1440, 390]) {
  test(`one Connect action discovers and signs in at ${width}px`, async ({ page, context }) => {
    const state = await mock(context); await native(context)
    await page.setViewportSize({ width, height: 1000 }); await add(page)
    await expect(page.getByRole('button', { name: 'Use WorkIQ HTTPS' })).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Discover OAuth' })).toHaveCount(0)
    await expect(page.getByRole('checkbox')).toHaveCount(0)
    await expect(page.getByLabel('OAuth client ID')).toBeHidden()
    if (width === 1440) await page.screenshot({ path: test.info().outputPath('mcp-simple-connect.png') })
    await page.locator('.integration-add').getByRole('button', { name: 'Connect', exact: true }).click()
    await expect(page.locator('.integration-add [role=status]')).toContainText('local port 12798')
    await page.evaluate(() => globalThis.finishLogin())
    await expect(page.getByText('workiq connected', { exact: true })).toBeVisible()
    expect(state.connects).toHaveLength(1); expect(state.starts).toHaveLength(1)
    expect(state.starts[0].client_id).toBe('public-client')
    expect(state.callbacks).toHaveLength(1)
  })
}

test('retry keeps the endpoint and last configuration without extra buttons', async ({ page, context }) => {
  const state = await mock(context); await native(context); await add(page)
  state.failConnect = true
  await page.locator('.integration-add').getByRole('button', { name: 'Connect', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('temporarily unavailable')
  await expect(page.getByPlaceholder('https://mcp.example.com/mcp')).toHaveValue(url)
  state.failConnect = false
  await page.getByRole('button', { name: 'Try again', exact: true }).click()
  await expect(page.locator('.integration-add [role=status]')).toContainText('local port')
  expect(state.connects[0]).toEqual(state.connects[1])
  await page.evaluate(() => globalThis.finishLogin())
  await expect(page.getByText('workiq connected', { exact: true })).toBeVisible()
})

test('a waiting tool shows a compact Login prompt and reuses saved settings', async ({ page, context }) => {
  const state = await mock(context); await native(context)
  state.profiles.workiq = { ...config, mode: 'https', status: 'reauth_required', revision: 'expired-1' }
  await page.goto('/chats')
  const dialog = page.locator('.mcp-login-dialog')
  await expect(dialog.getByRole('heading')).toHaveText('Sign in to workiq')
  await page.screenshot({ path: test.info().outputPath('mcp-relogin-dialog.png'), animations: 'disabled' })
  await expect(page.locator('.integration-add')).toHaveCount(0)
  await dialog.getByRole('button', { name: 'Login', exact: true }).click()
  await expect(dialog.getByRole('status')).toContainText('sign-in in your browser')
  await expect(dialog.getByRole('status')).not.toContainText('12798')
  await expect(dialog.getByRole('region', { name: 'Login reminder options' })).toHaveCount(0)
  await expect(dialog.getByRole('button', { name: 'Cancel', exact: true })).toBeVisible()
  await dialog.screenshot({ path: test.info().outputPath('mcp-relogin-busy.png'), animations: 'disabled' })
  expect(state.prepares).toEqual([{}])
  await page.evaluate(() => globalThis.finishLogin())
  await expect(dialog).toHaveCount(0)
  await expect(page).toHaveURL('/chats')
  expect(state.dismissed).toEqual([])
})

test('expiry alone does not interrupt the user; a tool demand is required', async ({ page, context }) => {
  const state = await mock(context); await native(context)
  state.profiles.workiq = { ...config, mode: 'https', status: 'reauth_required', revision: 'expired' }
  state.demand = false
  await page.goto('/chats')
  await expect(page.locator('.mcp-login-dialog')).toHaveCount(0)
  await page.reload()
  await expect(page.locator('.mcp-login-dialog')).toHaveCount(0)
  expect(state.starts).toEqual([])
  state.demand = true
  await page.reload()
  const dialog = page.locator('.mcp-login-dialog')
  await expect(dialog).toContainText('A tool is waiting')
  await dialog.getByRole('button', { name: 'Skip', exact: true }).click()
  await expect.poll(() => state.dismissed).toEqual(['workiq:expired'])
  await page.reload()
  await expect(dialog).toHaveCount(0)
})

for (const [width, theme, interfaceSize] of [[1440, 'orbit', 125], [390, 'orbit', 125], [320, 'orbit', 150], [1440, 'daylight', 125], [390, 'daylight', 150]]) {
  test(`login reminder layout stays separated at ${width}px, ${theme}, ${interfaceSize}%`, async ({ page, context }) => {
    const state = await mock(context); await native(context)
    await context.addInitScript(({ key, theme, interfaceSize }) => {
      localStorage.setItem(key, JSON.stringify({ theme, interfaceSize, motion: 'reduced' }))
    }, { key: PREFERENCES_KEY, theme, interfaceSize })
    state.profiles.workiq = { ...config, mode: 'https', status: 'reauth_required', revision: 'expired' }
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats')
    const dialog = page.locator('.mcp-login-dialog')
    const duration = dialog.getByRole('combobox', { name: 'Snooze login reminders on this device' })
    await expect(page.getByRole('dialog', { name: 'Sign in to workiq' })).toBeVisible()
    await expect(duration).toBeVisible()
    await expect(duration).toHaveCSS('appearance', 'none')
    await expect(dialog.getByRole('button', { name: 'Login', exact: true })).toBeEnabled()
    await expect(dialog.getByRole('button', { name: 'Snooze', exact: true })).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Snooze', exact: true })).toHaveCSS('white-space', 'nowrap')
    await page.evaluate(() => document.fonts.ready)
    await dialog.screenshot({ path: test.info().outputPath(`login-reminder-${width}-${theme}-${interfaceSize}.png`), animations: 'disabled' })
    const layout = await dialog.evaluate(card => {
      const rect = selector => {
        const { top, right, bottom, left, height } = card.querySelector(selector).getBoundingClientRect()
        return { top, right, bottom, left, height }
      }
      return { heading: rect('h2'), nameLines: card.querySelector('.mcp-login-name').getClientRects().length,
        description: rect('.mcp-login-description'), label: rect('label'), select: rect('select'), hint: rect('#mcp-login-snooze-hint'),
        actions: rect('footer'), buttons: [...card.querySelectorAll('footer button')].map(button => button.getBoundingClientRect().height),
        width: card.clientWidth, scrollWidth: card.scrollWidth, card: card.getBoundingClientRect().toJSON(), viewport: innerWidth }
    })
    expect(layout.description.top).toBeGreaterThanOrEqual(layout.heading.bottom)
    expect(layout.nameLines).toBe(1)
    expect(layout.label.bottom <= layout.select.top || layout.label.right <= layout.select.left).toBe(true)
    expect(layout.hint.top).toBeGreaterThanOrEqual(Math.max(layout.label.bottom, layout.select.bottom))
    expect(layout.actions.top).toBeGreaterThanOrEqual(layout.hint.bottom)
    expect(layout.select.height).toBeGreaterThanOrEqual(44)
    expect(layout.buttons.every(height => height >= 44)).toBe(true)
    expect(layout.scrollWidth).toBeLessThanOrEqual(layout.width)
    expect(layout.card.left).toBeGreaterThanOrEqual(0)
    expect(layout.card.right).toBeLessThanOrEqual(layout.viewport)
    expect(errors).toEqual([])
  })
}

test('long connection names wrap within the reminder without covering controls', async ({ page, context }) => {
  const state = await mock(context); await native(context)
  const name = 'team-directory-connector'
  state.profiles[name] = { ...config, mode: 'https', status: 'reauth_required', revision: 'expired' }
  await page.setViewportSize({ width: 320, height: 900 })
  await page.goto('/chats')
  const dialog = page.locator('.mcp-login-dialog')
  await expect(dialog.getByRole('heading')).toHaveText(`Sign in to ${name}`)
  await expect(dialog.getByRole('button', { name: 'Dismiss login reminder' })).toBeVisible()
  await dialog.screenshot({ path: test.info().outputPath('login-reminder-long-name.png'), animations: 'disabled' })
  const layout = await dialog.evaluate(card => ({ width: card.clientWidth, scrollWidth: card.scrollWidth,
    headingBottom: card.querySelector('h2').getBoundingClientRect().bottom,
    descriptionTop: card.querySelector('.mcp-login-description').getBoundingClientRect().top }))
  expect(layout.scrollWidth).toBeLessThanOrEqual(layout.width)
  expect(layout.descriptionTop).toBeGreaterThanOrEqual(layout.headingBottom)
})

test('dismiss login reminder closes it without snoozing or starting sign-in', async ({ page, context }) => {
  const state = await mock(context); await native(context)
  state.profiles.workiq = { ...config, mode: 'https', status: 'reauth_required', revision: 'expired' }
  await page.goto('/chats')
  await page.getByRole('button', { name: 'Dismiss login reminder' }).click()
  await expect(page.locator('.mcp-login-dialog')).toHaveCount(0)
  expect(state.starts).toEqual([])
  expect(await page.evaluate(() => localStorage.getItem('nautionette.mcp-login-snooze'))).toBeNull()
})

test('manual sign-in stays in a popup; Snooze does not open a browser or setup form', async ({ page, context }) => {
  const state = await mock(context); await native(context)
  state.profiles.workiq = { ...config, mode: 'https', status: 'connected', revision: 'connected-1' }
  state.servers = [{ name: 'workiq', url, transport: 'http', managed: true, tool_count: 1, oauth: state.profiles.workiq }]
  await page.goto('/settings/mcp/servers')
  await page.getByRole('button', { name: 'Actions for workiq', exact: true }).click()
  await page.getByRole('menuitem', { name: 'Sign in again', exact: true }).click()
  await expect(page.locator('.mcp-login-dialog')).toBeVisible()
  await page.locator('.mcp-login-dialog').getByRole('button', { name: 'Snooze', exact: true }).click()
  expect(state.starts).toEqual([])
  await expect(page.locator('.integration-add')).toHaveCount(0)
})

test('generic providers request a client ID only once and reveal the right advanced fields', async ({ page, context }) => {
  const state = await mock(context); await native(context); await add(page)
  state.clientRequired = true
  await page.getByPlaceholder('https://mcp.example.com/mcp').fill('https://mcp.example.test/mcp')
  await page.locator('.integration-add').getByRole('button', { name: 'Connect', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('approved public client ID')
  await page.getByLabel('OAuth client ID').fill('approved-client')
  await page.getByRole('button', { name: 'Try again', exact: true }).click()
  await expect(page.locator('.integration-add [role=status]')).toContainText('local port')
  expect(state.connects[1].client_id).toBe('approved-client')
  expect(state.connects[1].url).toBe('https://mcp.example.test/mcp')
  await page.evaluate(() => globalThis.finishLogin())
})

test('hosted OAuth in a web client explains desktop compatibility and never starts login', async ({ page, context }) => {
  const state = await mock(context); await add(page)
  await page.locator('.integration-add').getByRole('button', { name: 'Connect', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('desktop app')
  expect(state.starts).toEqual([])
})

test('unsupported devices persist a timed snooze and can resume it from settings', async ({ page, context }) => {
  const state = await mock(context)
  state.profiles.workiq = { ...config, mode: 'https', status: 'reauth_required', revision: 'expired' }
  await page.setViewportSize({ width: 390, height: 900 })
  await page.goto('/chats')
  const dialog = page.locator('.mcp-login-dialog')
  await expect(dialog.getByRole('button', { name: 'Login', exact: true })).toBeDisabled()
  await expect(page.getByLabel('Snooze login reminders on this device')).toHaveValue('86400000')
  await dialog.screenshot({ path: test.info().outputPath('login-reminder-unsupported.png'), animations: 'disabled' })
  await page.getByLabel('Snooze login reminders on this device').selectOption('604800000')
  await dialog.getByRole('button', { name: 'Snooze', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  const stored = await page.evaluate(() => localStorage.getItem('nautionette.mcp-login-snooze'))
  expect(stored).not.toContain('test-token')
  await page.reload()
  await expect(dialog).toHaveCount(0)
  await page.goto('/settings/mcp/servers')
  await expect(page.locator('.integration-snooze')).toContainText('Other devices are unaffected')
  await page.getByRole('button', { name: 'Resume login reminders' }).click()
  await expect(dialog).toHaveCount(0)
  expect(state.dismissed).toEqual(['workiq:expired'])
  state.profiles.workiq.revision = 'new-demand'
  await page.reload()
  await expect(dialog).toBeVisible()
  expect(state.starts).toEqual([])
})

test('snooze on one device does not suppress another device\'s reminders', async ({ page, context, browser }) => {
  const state = await mock(context); await native(context)
  state.profiles.workiq = { ...config, mode: 'https', status: 'reauth_required', revision: 'expired' }
  await page.goto('/chats')
  await page.locator('.mcp-login-dialog').getByRole('button', { name: 'Snooze', exact: true }).click()
  await expect(page.locator('.mcp-login-dialog')).toHaveCount(0)
  const second = await browser.newContext()
  try {
    const other = await mock(second)
    other.profiles.workiq = { ...state.profiles.workiq }
    const otherPage = await second.newPage()
    await otherPage.goto(new URL('/chats', page.url()).href)
    await expect(otherPage.locator('.mcp-login-dialog')).toBeVisible()
  } finally { await second.close() }
})

test('failed relogin retries saved setup in the same popup', async ({ page, context }) => {
  const state = await mock(context); await native(context)
  state.profiles.workiq = { ...config, mode: 'https', status: 'reauth_required', revision: 'expired' }
  state.failLogin = true
  await page.goto('/chats')
  const dialog = page.locator('.mcp-login-dialog')
  await dialog.getByRole('button', { name: 'Login', exact: true }).click()
  await expect(dialog.getByRole('alert')).toContainText('Provider unavailable')
  await dialog.screenshot({ path: test.info().outputPath('login-reminder-error.png'), animations: 'disabled' })
  state.failLogin = false
  await dialog.getByRole('button', { name: 'Try again', exact: true }).click()
  await expect(dialog.getByRole('status')).toContainText('sign-in in your browser')
  await page.evaluate(() => globalThis.finishLogin())
  await expect(dialog).toHaveCount(0)
  expect(state.prepares).toEqual([{}, {}])
})

async function browserOnly (context) {
  await context.addInitScript(() => {
    globalThis.openedOAuth = []
    globalThis.open = url => { globalThis.openedOAuth.push(url) }
  })
}

for (const [grant, callback] of [['authorization_code', 'web'], ['device_code', 'desktop'], ['client_credentials', 'desktop']]) {
  test(`web client reconnects saved ${grant} without desktop callbacks`, async ({ page, context }) => {
    const state = await mock(context); await browserOnly(context)
    state.config = { ...config, grant_type: grant, callback_mode: callback }
    state.profiles.workiq = { ...state.config, mode: 'https', status: 'reauth_required', revision: 'expired' }
    state.autoComplete = true
    await page.goto('/chats')
    const dialog = page.locator('.mcp-login-dialog')
    await expect(dialog).toContainText('shared across this instance')
    await expect(dialog.getByRole('button', { name: 'Login', exact: true })).toBeEnabled()
    await expect(dialog.getByRole('alert')).toHaveCount(0)
    await dialog.getByRole('button', { name: 'Login', exact: true }).click()
    if (grant === 'device_code') {
      await expect(dialog.getByRole('status')).toContainText('ABCD-EFGH')
      await expect(dialog.getByRole('status')).toContainText('https://login.example.test/device')
    } else if (grant === 'authorization_code') await expect(dialog.getByRole('status')).toContainText('web callback')
    if (grant !== 'client_credentials') {
      await expect(dialog.getByRole('link', { name: 'Open sign-in page' })).toHaveAttribute('rel', 'noopener noreferrer')
      await expect(dialog.getByRole('link', { name: 'Open sign-in page' })).toHaveAttribute('href', grant === 'device_code' ? 'https://login.example.test/device?code=ABCD' : 'https://login.example.test/authorize')
    }
    await expect(dialog).toHaveCount(0)
    expect(state.starts).toHaveLength(1)
    expect(state.starts[0].desktop_bridge_version).toBeUndefined()
    expect(state.callbacks).toEqual([])
    expect(await page.evaluate(() => globalThis.openedOAuth)).toEqual(grant === 'client_credentials' ? [] : [grant === 'device_code' ? 'https://login.example.test/device?code=ABCD' : 'https://login.example.test/authorize'])
  })
}

for (const width of [1440, 390]) {
  test(`advanced hosted configuration validates JSON and submits write-only credentials at ${width}px`, async ({ page, context }) => {
    const state = await mock(context); await browserOnly(context)
    state.config = { ...config, grant_type: 'device_code' }; state.autoComplete = true
    await page.setViewportSize({ width, height: 1000 }); await add(page)
    await page.getByText('Advanced settings', { exact: true }).click()
    await page.getByLabel('Authentication', { exact: true }).selectOption('oauth')
    await expect(page.getByRole('heading', { name: 'OAuth provider overrides', exact: true })).toBeVisible()
    await page.getByLabel('OAuth grant').selectOption('device_code')
    await expect(page.getByLabel('Callback URI', { exact: true })).toHaveCount(0)
    await page.getByLabel('OAuth client ID').fill('confidential-client')
    await page.getByLabel('Token endpoint authentication').selectOption('client_secret_jwt')
    await expect(page.getByLabel('Client secret', { exact: true })).toHaveAttribute('type', 'password')
    await page.getByLabel('Client secret', { exact: true }).fill('synthetic-secret')
    await page.getByLabel('Provider metadata').selectOption('manual')
    await page.getByLabel('Issuer', { exact: true }).fill('https://login.example.test')
    await page.getByLabel('Token endpoint', { exact: true }).fill('https://login.example.test/token')
    await page.getByLabel('Device authorization endpoint', { exact: true }).fill('https://login.example.test/device')
    await page.getByLabel('Resource parameter').selectOption('audience')
    await page.getByLabel('Resource value', { exact: true }).fill('https://api.example.test')
    await page.getByLabel('Registration access token', { exact: true }).fill('synthetic-registration')
    await page.getByLabel('Authorization parameters', { exact: true }).fill('{"state":"not-allowed"}')
    const connect = page.locator('.integration-add').getByRole('button', { name: 'Connect', exact: true })
    await expect(connect).toBeDisabled()
    await expect(page.getByRole('alert')).toContainText('supported keys')
    await page.getByLabel('Authorization parameters', { exact: true }).fill('{"prompt":"consent","organization":"team"}')
    await expect(connect).toBeEnabled()
    await page.screenshot({ path: test.info().outputPath(`mcp-advanced-${width}.png`), fullPage: true })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await connect.click()
    await expect(page.getByText('workiq connected', { exact: true })).toBeVisible()
    expect(state.connects[0]).toMatchObject({ grant_type: 'device_code', token_endpoint_auth_method: 'client_secret_jwt', client_secret: 'synthetic-secret', metadata_mode: 'manual', issuer: 'https://login.example.test', token_endpoint: 'https://login.example.test/token', device_authorization_endpoint: 'https://login.example.test/device', resource_parameter: 'audience', resource_value: 'https://api.example.test', authorization_params: { prompt: 'consent', organization: 'team' }, registration_access_token: 'synthetic-registration' })
    expect(state.callbacks).toEqual([])
  })
}

test('editing stored private-key settings leaves secrets blank and preserves configured flags', async ({ page, context }) => {
  const state = await mock(context); await browserOnly(context)
  state.config = { ...config, grant_type: 'client_credentials', token_endpoint_auth_method: 'private_key_jwt', private_key_configured: true, client_secret_configured: true, key_id: 'stored-key', metadata_mode: 'manual', token_endpoint: 'https://login.example.test/token', resource_parameter: 'none', authorization_params: { audience: 'api' } }
  state.autoComplete = true
  state.profiles.workiq = { ...state.config, status: 'connected', mode: 'https' }
  state.servers = [{ name: 'workiq', url, transport: 'http', managed: true, tool_count: 1, oauth: state.profiles.workiq }]
  await page.goto('/settings/mcp/servers')
  await page.getByRole('button', { name: 'Actions for workiq', exact: true }).click()
  await page.getByRole('menuitem', { name: 'Connection settings', exact: true }).click()
  await expect(page.getByLabel('OAuth client ID')).toBeHidden()
  await page.getByText('Advanced settings', { exact: true }).click()
  await expect(page.getByRole('heading', { name: 'OAuth provider overrides', exact: true })).toBeVisible()
  await expect(page.getByLabel('OAuth grant')).toHaveValue('client_credentials')
  await expect(page.getByLabel('Private key (PEM)', { exact: true })).toHaveValue('')
  await expect(page.getByLabel('Private key (PEM)', { exact: true })).toHaveAttribute('placeholder', 'Stored — leave blank to keep')
  await expect(page.getByLabel('Key ID', { exact: true })).toHaveValue('stored-key')
  await expect(page.getByLabel('Token endpoint', { exact: true })).toHaveValue('https://login.example.test/token')
  await expect(page.getByLabel('Authorization parameters', { exact: true })).toHaveValue(JSON.stringify({ audience: 'api' }, null, 2))
  await page.getByRole('button', { name: 'Save connection', exact: true }).click()
  await expect(page.getByText('workiq connected', { exact: true })).toBeVisible()
  expect(state.connects[0].private_key).toBeUndefined()
  expect(state.connects[0].client_secret).toBeUndefined()
  expect(state.connects[0].registration_access_token).toBeUndefined()
  expect(state.connects[0].private_key_configured).toBeUndefined()
  expect(state.connects[0].key_id).toBe('stored-key')
})

test('new web connections use the canonical callback and preserve provider resource defaults', async ({ page, context }) => {
  const state = await mock(context); await browserOnly(context)
  state.webCallback = 'https://app.example.test/api/mcp-oauth/web-callback'
  state.config = { ...config, callback_mode: 'web' }; state.autoComplete = true
  await add(page)
  await page.getByText('Advanced settings', { exact: true }).click()
  await expect(page.getByLabel('Callback destination')).toHaveValue('web')
  await expect(page.getByLabel('Resource parameter')).toHaveValue('')
  await page.locator('.integration-add').getByRole('button', { name: 'Connect', exact: true }).click()
  await expect(page.getByText('workiq connected', { exact: true })).toBeVisible()
  expect(state.connects[0].callback_mode).toBe('web')
  expect(state.connects[0].resource_parameter).toBeUndefined()
  expect(state.connects[0].token_expiry_seconds).toBeUndefined()
})
