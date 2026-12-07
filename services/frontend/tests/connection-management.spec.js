import { settingsAction } from './settings-helpers.js'
import { test, expect } from './account-fixture.js'
import { mockDesign } from './design-fixture.js'
import { PREFERENCES_KEY } from '../src/preferences-schema.js'

const fields = [
  { key: 'name', label: 'Name', pattern: '[a-z0-9-]+', placeholder: 'linear' },
  { key: 'url', label: 'Endpoint URL', pattern: 'https?://.+', placeholder: 'https://mcp.example.com/mcp' },
  { key: 'token', label: 'Access token', kind: 'secret', optional: true, pattern: '\\S+' }
]
const integration = {
  instance: 'custom/example', type: 'custom', name: 'Example provider', configured: true,
  description: 'A configured model provider.', model_count: 2, model_match: 'example/*',
  credential: { mode: 'stored' }, discovery: { ok: true, message: 'Discovered 2 models.' },
  fields: [
    { key: 'slug', label: 'Provider ID', pattern: '[a-z0-9-]+' },
    { key: 'base_url', label: 'Base URL', pattern: 'https?://.+' },
    { key: 'api_key', label: 'API key', kind: 'secret', optional: true, pattern: '\\S+' }
  ], config: { slug: 'example', base_url: 'https://models.example.test' }
}

async function fixture (context, models = false) {
  await mockDesign(context)
  const state = { loadFailure: false, catalogFailure: false, saveFailure: false, removeFailure: false, testFailure: false, writes: [], tests: 0, catalogToolCount: 1,
    servers: [{ name: 'linear', url: 'https://tools.example.test/mcp', transport: 'http', managed: true, credential: { mode: 'none' }, tool_count: 0 }],
    integrations: [structuredClone(integration)], available: [] }
  await context.route('**/api/catalog**', async route => {
    if (state.catalogGate) await state.catalogGate
    return state.catalogFailure
      ? route.fulfill({ status: 502, json: { detail: 'Catalog unavailable' } })
      : route.fulfill({ json: { models: [], agents: [], agent_sets: [], tools: state.catalogToolCount ? [{ name: 'search', server: 'linear', description: 'Search issues' }] : [], tool_servers: [{ name: 'linear', count: state.catalogToolCount }] } })
  })
  await context.route('**/api/mcp-oauth/capabilities', route => route.fulfill({ json: { http: { available: true } } }))
  const payload = () => models
    ? { integrations: state.integrations, available: state.available, writable: true, storage_mode: 'hybrid' }
    : { servers: state.servers, fields, stdio_fields: [fields[0], { key: 'command', label: 'Command', pattern: '[A-Za-z0-9._/-]+' }], oauth_connections: {}, writable: true }
  await context.route(models ? '**/api/model-integrations**' : '**/api/mcp-servers**', async route => {
    const method = route.request().method(), path = new URL(route.request().url()).pathname
    if (path.endsWith('/test')) {
      state.tests++
      return state.testFailure ? route.fulfill({ status: 502, json: { detail: 'Probe unavailable' } }) : route.fulfill({ json: { ok: true, status: 200, message: 'Connection answered.' } })
    }
    if (method === 'DELETE') {
      state.writes.push({ method })
      if (state.removeFailure) return route.fulfill({ status: 502, json: { detail: 'Removal unavailable' } })
      state.servers = []; state.integrations = []
    } else if (method !== 'GET') {
      state.writes.push({ method, body: route.request().postDataJSON() })
      if (state.saveFailure) return route.fulfill({ status: 502, json: { detail: 'Save unavailable' } })
      if (state.saveGate) await state.saveGate
      if (models) {
        const { api_key, ...config } = route.request().postDataJSON()
        state.integrations = [{ ...structuredClone(integration), config }]
        state.available = []
      } else {
        const body = route.request().postDataJSON()
        state.servers = state.servers.map(server => ({ ...server, ...body, url: body.transport === 'stdio' ? '' : server.url }))
      }
    } else {
      if (state.loadGate) await state.loadGate
      if (state.loadFailure) return route.fulfill({ status: 502, json: { detail: 'Connections unavailable' } })
    }
    return route.fulfill({ json: payload() })
  })
  await context.route('**/api/mcp-oauth/connect/**', async route => {
    const body = route.request().postDataJSON()
    state.writes.push({ method: 'POST', body })
    if (state.saveFailure) return route.fulfill({ status: 502, json: { detail: 'Save unavailable' } })
    if (state.saveGate) await state.saveGate
    const name = new URL(route.request().url()).pathname.split('/').at(-1)
    const { token, ...config } = body
    const saved = { ...config, name, managed: true, tool_count: state.catalogToolCount, credential: { mode: token ? 'stored' : 'none' } }
    state.servers = [saved, ...state.servers.filter(server => server.name !== name)]
    return route.fulfill({ json: { status: 'connected' } })
  })
  return state
}

for (const models of [false, true]) {
  const category = models ? 'agents/providers' : 'mcp/servers'
  const noun = models ? 'integrations' : 'connections'
  test(`${noun}: catalog initial loading and failure never masquerade as empty`, async ({ page, context }) => {
    const state = await fixture(context, models)
    let release
    state.catalogGate = new Promise(resolve => { release = resolve })
    state.catalogFailure = true
    await page.goto(`/settings/${category}`)
    if (!models) await page.getByRole('navigation', { name: 'Settings categories' }).getByRole('link', { name: 'Tool catalog', exact: true }).click()
    const catalog = page.locator(models ? '#available-models' : '#tool-catalog')
    if (models) await catalog.locator('summary').click()
    await expect(catalog.getByRole('status')).toContainText(models ? 'Loading model catalog' : 'Loading tool catalog')
    await expect(page.getByText(/No models discovered|No MCP server answered/)).toHaveCount(0)
    release()
    await expect(catalog.getByRole('alert')).toContainText('Catalog unavailable')
    await expect(page.getByText(/No models discovered|No MCP server answered/)).toHaveCount(0)
    state.catalogFailure = false
    await catalog.getByRole('button', { name: models ? 'Retry model catalog' : 'Retry tool catalog' }).click()
    await expect(catalog.getByRole('alert')).toHaveCount(0)
    if (models) await expect(catalog).toContainText('No models discovered')
    else await expect(catalog).toContainText('linear')
  })

  test(`${noun}: pending initial load never flashes the empty state`, async ({ page, context }) => {
    const state = await fixture(context, models)
    let release
    state.loadGate = new Promise(resolve => { release = resolve })
    await page.goto(`/settings/${category}`)
    await expect(page.getByRole('status').filter({ hasText: models ? 'Loading model integrations' : 'Loading server connections' })).toBeVisible()
    await expect(page.getByText(/No (model integration|MCP server) is configured/)).toHaveCount(0)
    release()
    await expect(page.locator('.integration-card')).toBeVisible()
  })

  test(`${noun}: failed initial load is not empty, retry retains cached data on refresh`, async ({ page, context }) => {
    const state = await fixture(context, models)
    state.loadFailure = true
    await page.goto(`/settings/${category}`)
    await expect(page.getByRole('alert')).toContainText('Connections unavailable')
    await expect(page.getByText(/No (model integration|MCP server) is configured/)).toHaveCount(0)
    state.loadFailure = false
    await page.getByRole('button', { name: `Retry loading ${noun}` }).click()
    const row = page.locator('.integration-card')
    await expect(row).toContainText(models ? 'Example provider' : 'linear')
    state.loadFailure = true
    await page.getByRole('button', { name: models ? 'Refresh models' : 'Refresh', exact: true }).click()
    await expect(page.getByRole('alert')).toContainText('Showing cached')
    await expect(row).toBeVisible()
  })

  test(`${noun}: failed test/removal are persistent and retry is explicit`, async ({ page, context }) => {
    const state = await fixture(context, models)
    await page.goto(`/settings/${category}`)
    const row = page.locator('.integration-card')
    state.testFailure = true
    await settingsAction(page, row, 'Test')
    await expect(row.getByRole('alert')).toContainText('Probe unavailable')
    await expect(row).toContainText(models ? 'Test failed' : 'Check failed')
    expect(state.tests).toBe(1)
    state.testFailure = false
    await settingsAction(page, row, 'Retry test')
    await expect(row).toContainText(models ? 'Test passed' : 'Ready')
    await expect(row).toContainText('Last test:')
    expect(state.tests).toBe(2)
    state.removeFailure = true
    await settingsAction(page, row, 'Remove')
    await page.getByRole('dialog').getByRole('button', { name: 'OK', exact: true }).click()
    await expect(row.getByRole('alert')).toContainText('Removal unavailable')
    expect(state.writes).toHaveLength(1)
    state.removeFailure = false
    await settingsAction(page, row, 'Remove')
    await page.getByRole('dialog').getByRole('button', { name: 'OK', exact: true }).click()
    await expect(row).toHaveCount(0)
  })

  test(`${noun}: manual secrets stay in memory, save failure retains draft, cancel and category exit are guarded`, async ({ page, context }) => {
    const state = await fixture(context, models)
    state.saveFailure = true
    if (models) {
      await page.goto('/settings/agents')
      await page.getByRole('navigation', { name: 'Settings categories' }).getByRole('link', { name: 'Model providers', exact: true }).click()
    } else await page.goto(`/settings/${category}`)
    await settingsAction(page, page.locator('.integration-card'), models ? 'Configure' : 'Connection settings')
    const form = page.locator('.integration-add')
    if (!models) {
      await expect(page.getByLabel('OAuth client ID')).toBeHidden()
      await form.getByText('Advanced settings', { exact: true }).click()
      await page.getByLabel('Authentication', { exact: true }).selectOption('token')
    }
    const secret = page.getByLabel(models ? 'API key (optional)' : 'Access token (optional)')
    await secret.fill('memory-only-test-secret')
    await form.getByRole('button', { name: models ? 'Save configuration' : 'Save connection', exact: true }).click()
    await expect(form.getByRole('alert')).toContainText('Save unavailable')
    await expect(secret).toHaveValue('memory-only-test-secret')
    expect(state.writes).toHaveLength(1)
    expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).not.toContain('memory-only-test-secret')
    await form.getByRole('button', { name: 'Cancel', exact: true }).click()
    const discardDialog = page.getByRole('dialog').filter({ hasText: 'Discard connection changes?' })
    await expect(discardDialog).toBeVisible()
    await discardDialog.getByRole('button', { name: 'Cancel', exact: true }).click()
    await expect(discardDialog).toHaveCount(0)
    await expect(secret).toHaveValue('memory-only-test-secret')
    if (models) await page.evaluate(() => history.back())
    else await page.getByRole('navigation', { name: 'Settings categories' }).getByRole('link', { name: 'Chat defaults', exact: true }).click()
    await expect(discardDialog).toBeVisible()
    await discardDialog.getByRole('button', { name: 'Discard changes', exact: true }).click()
    await expect(page).toHaveURL(models ? '/settings/agents' : '/settings/general')
    expect(state.writes).toHaveLength(1)
  })

  for (const width of [320, 390, 1440]) {
    test(`${noun}: rows and actions fit ${width}px with 44px targets`, async ({ page, context }, testInfo) => {
      await fixture(context, models)
      await page.setViewportSize({ width, height: 900 })
      await page.goto(`/settings/${category}`)
      const row = page.locator('.integration-card')
      await expect(row).toBeVisible()
      expect(await page.locator('.settings__body').evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true)
      for (const button of await row.getByRole('button').all()) {
        const box = await button.boundingBox()
        expect(box.height).toBeGreaterThanOrEqual(44)
        expect(box.x).toBeGreaterThanOrEqual(0)
        expect(box.x + box.width).toBeLessThanOrEqual(width)
      }
      const item = await settingsAction(page, row, 'Test', { inspect: true })
      await expect(item).toBeFocused()
      await page.keyboard.press('Escape')
      await expect(row.getByRole('button', { name: /^Actions for/ })).toBeFocused()
      await page.screenshot({ path: testInfo.outputPath(`connections-${noun}-${width}.png`) })
    })
  }
}

const openRouter = { ...integration, instance: 'openrouter', type: 'openrouter', name: 'OpenRouter', configured: false }
const codex = {
  instance: 'openai-codex', type: 'openai-codex', name: 'OpenAI Codex',
  description: 'Sign in with ChatGPT to use Codex models.', fields: [], oauth: { supported: true, name: 'ChatGPT' }
}
const providerChoices = [
  { type: 'azure', name: 'Azure', description: 'Connect to Microsoft models.' },
  { ...openRouter, instance: 'vercel-ai-gateway', type: 'vercel-ai-gateway', name: 'Vercel AI Gateway', description: 'One API for models from many vendors.' },
  codex,
  { ...openRouter, description: 'A unified catalog of hosted models from many vendors.' },
  { type: 'copilot', name: 'GitHub Copilot', description: 'Use models included in your Copilot subscription.' },
  { type: 'amazon-bedrock', name: 'Amazon Bedrock', description: 'Use AWS hosted models.' },
  ...Array.from({ length: 10 }, (_, index) => ({ type: `extra-${index}`, name: `Example ${index}`, description: 'Other gateway models.' }))
]

for (const width of [1440, 320]) {
  test(`provider picker prioritizes available types and keeps long lists bounded at ${width}px`, async ({ page, context }, testInfo) => {
    const state = await fixture(context, true)
    state.available = width === 320 ? providerChoices.filter(item => item.type !== 'copilot') : providerChoices
    if (width === 320) {
      await page.addInitScript(key => localStorage.setItem(key, JSON.stringify({ theme: 'denkzeug-night' })), PREFERENCES_KEY)
      await page.emulateMedia({ reducedMotion: 'reduce' })
    }
    await page.setViewportSize({ width, height: width === 320 ? 568 : 900 })
    await page.goto('/settings/agents/providers')
    if (width === 320) await expect(page.locator('html')).toHaveCSS('color-scheme', 'dark')
    const opener = page.getByRole('button', { name: 'Add provider', exact: true })
    await opener.click()
    const dialog = page.getByRole('dialog', { name: 'Add provider', exact: true })
    const search = dialog.getByRole('searchbox')
    const recommended = dialog.getByRole('list', { name: 'Recommended' }).getByRole('button')
    await expect(search).toBeFocused()
    expect(await recommended.locator('strong').allTextContents()).toEqual([
      ...(width === 320 ? [] : ['GitHub Copilot']), 'OpenRouter', 'OpenAI Codex', 'Vercel AI Gateway'
    ])
    await expect(page.locator('#model-integrations').getByRole('searchbox')).toHaveCount(0)
    const rows = dialog.locator('[data-provider]')
    await expect(rows.first()).toBeVisible()
    const firstRow = await rows.first().boundingBox()
    expect(firstRow.height).toBeGreaterThanOrEqual(44)
    expect(firstRow.x).toBeGreaterThanOrEqual(0)
    expect(firstRow.x + firstRow.width).toBeLessThanOrEqual(width)
    const scroller = dialog.locator('.provider-picker')
    expect(await scroller.evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollHeight > el.clientHeight)).toBe(true)
    await page.screenshot({ path: testInfo.outputPath(`provider-picker-${width}.png`) })
    await search.press('ArrowDown')
    await expect(rows.first()).toBeFocused()
    await rows.first().press('End')
    await expect(rows.last()).toBeFocused()
    expect(await scroller.evaluate(el => el.scrollTop)).toBeGreaterThan(0)
    await rows.last().press('Home')
    await rows.first().press('ArrowUp')
    await expect(search).toBeFocused()
    await search.fill('  BEDROCK AWS ')
    await expect(rows).toHaveCount(1)
    await expect(rows.first()).toContainText('Amazon Bedrock')
    await search.fill('openai-codex')
    await expect(rows.first()).toContainText('OpenAI Codex')
    await search.fill('not-a-provider')
    await expect(dialog.getByText('No matching providers')).toBeVisible()
    await dialog.getByRole('button', { name: 'Clear search' }).click()
    await expect(search).toHaveValue('')
    await expect(search).toBeFocused()
    await search.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(opener).toBeFocused()
  })
}

test('provider setup returns to its filtered row and guards dirty drafts', async ({ page, context }) => {
  const state = await fixture(context, true)
  state.available = [openRouter]
  await page.goto('/settings/agents/providers')
  const opener = page.getByRole('button', { name: 'Add provider', exact: true })
  await opener.click()
  const search = page.getByRole('searchbox', { name: 'Search available providers' })
  await search.fill('router API key')
  await search.press('Enter')
  const setup = page.getByRole('dialog', { name: 'Add OpenRouter' })
  await expect(setup.getByRole('heading', { name: 'Add OpenRouter' })).toBeFocused()
  const secret = setup.getByLabel('API key (optional)')
  await secret.fill('memory-only-test-key')
  await secret.press('Escape')
  const discardDialog = page.getByRole('dialog').filter({ hasText: 'Discard connection changes?' })
  await discardDialog.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(discardDialog).toHaveCount(0)
  await expect(secret).toHaveValue('memory-only-test-key')
  await expect(secret).toBeFocused()
  await setup.getByRole('button', { name: 'Back to providers' }).click()
  await discardDialog.getByRole('button', { name: 'Discard changes', exact: true }).click()
  await expect(search).toHaveValue('router API key')
  const row = page.getByRole('list', { name: 'Search results' }).getByRole('button', { name: /OpenRouter/ })
  await expect(row).toBeFocused()
  await row.press('Enter')
  await expect(secret).toHaveValue('')
  await setup.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(opener).toBeFocused()
  expect(state.writes).toEqual([])
})

test('generic provider OAuth remains available from setup and direct reconnect', async ({ page, context }) => {
  const state = await fixture(context, true)
  state.available = [codex]
  const sessions = []
  let completeOnPoll = false
  await context.route('**/api/model-integrations/openai-codex/oauth/**', async route => {
    const method = route.request().method()
    sessions.push(method)
    if (method === 'POST') return route.fulfill({ json: { id: 'login', status: 'pending', device: { user_code: 'TEST-CODE', verification_uri: 'https://example.test/authorize', interval: completeOnPoll ? 1 : 600 } } })
    if (method === 'DELETE') return route.fulfill({ status: 204 })
    return route.fulfill({ json: { id: 'login', status: 'complete' } })
  })
  await page.goto('/settings/agents/providers')
  await page.getByRole('button', { name: 'Add provider', exact: true }).click()
  await page.getByRole('button', { name: /^OpenAI Codex.*Sign in/ }).click()
  const setup = page.getByRole('dialog', { name: 'Add OpenAI Codex' })
  await expect(setup.getByRole('button', { name: 'Add integration' })).toHaveCount(0)
  await setup.getByRole('button', { name: 'Sign in with ChatGPT' }).click()
  await expect(setup.getByText('TEST-CODE')).toBeVisible()
  await setup.getByRole('button', { name: 'Back to providers' }).click()
  await expect.poll(() => sessions).toEqual(['POST', 'DELETE'])
  await page.getByRole('button', { name: 'Close provider dialog' }).click()
  state.available = []
  state.integrations = [{ ...codex, configured: true, model_count: 0 }]
  completeOnPoll = true
  await page.getByRole('button', { name: 'Refresh models' }).click()
  await page.locator('.integration-card').getByRole('button', { name: 'Sign in', exact: true }).click()
  const reconnect = page.getByRole('dialog', { name: 'Configure OpenAI Codex' })
  await expect(reconnect.getByText('TEST-CODE')).toBeVisible()
  await expect(reconnect).toHaveCount(0)
  await expect(page.getByText('OpenAI Codex signed in.', { exact: false })).toBeVisible()
  expect(sessions).toEqual(['POST', 'DELETE', 'POST', 'GET'])
})

test('schema-driven model add saves once, clears secrets, and keeps authoritative save when catalog refresh fails', async ({ page, context }) => {
  const state = await fixture(context, true)
  state.integrations = []
  state.available = [{ ...structuredClone(integration), instance: undefined, configured: false, config: { slug: 'example', base_url: 'https://models.example.test' } }]
  await page.goto('/settings/agents#model-integrations')
  await page.getByRole('button', { name: 'Add provider', exact: true }).click()
  await page.getByRole('button', { name: /Example provider.*configured model provider/ }).click()
  const form = page.locator('.integration-add')
  await page.getByLabel('API key (optional)').fill('new-provider-test-secret')
  let release
  state.saveGate = new Promise(resolve => { release = resolve })
  state.catalogFailure = true
  await form.getByRole('button', { name: 'Add integration', exact: true }).click()
  await expect(form.getByRole('status')).toContainText('Saving Example provider configuration to agentgateway')
  await expect(page.getByLabel('API key (optional)')).toBeDisabled()
  await expect(form.getByRole('button', { name: 'Cancel', exact: true })).toBeDisabled()
  await page.keyboard.press('Escape')
  await expect(form).toBeVisible()
  release()
  await expect(form).toHaveCount(0)
  await expect(page.locator('.integration-card')).toContainText('Example provider')
  expect(state.writes).toEqual([{ method: 'PUT', body: { slug: 'example', base_url: 'https://models.example.test', api_key: 'new-provider-test-secret' } }])
  await page.locator('#available-models > summary').click()
  await expect(page.locator('#available-models').getByRole('alert')).toContainText('Catalog unavailable')
  await settingsAction(page, page.locator('.integration-card'), 'Configure')
  await expect(page.getByLabel('API key (optional)')).toHaveValue('')
  await expect(page.getByLabel('Provider ID')).toBeDisabled()
})

test('refresh does not replace an unsaved model configuration or its declared schema', async ({ page, context }) => {
  const state = await fixture(context, true)
  await page.goto('/settings/agents#model-integrations')
  await expect(page.locator('.integration-card')).toBeVisible()
  let release
  state.loadGate = new Promise(resolve => { release = resolve })
  await page.getByRole('button', { name: 'Refresh models' }).click()
  await settingsAction(page, page.locator('.integration-card'), 'Configure')
  await page.getByLabel('Base URL').fill('https://unsaved.example.test')
  state.integrations = []
  release()
  await expect(page.locator('.integration-card')).toHaveCount(0)
  await expect(page.getByLabel('Base URL')).toHaveValue('https://unsaved.example.test')
  expect(state.writes).toEqual([])
})

test('tool catalog failure is not a misleading empty result, cached tools remain searchable', async ({ page, context }) => {
  const state = await fixture(context)
  await page.goto('/settings/mcp#tool-catalog')
  await expect(page.locator('#tool-catalog')).toContainText('linear')
  state.catalogFailure = true
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.locator('#tool-catalog').getByRole('alert')).toContainText('Catalog unavailable')
  await expect(page.getByText('No MCP server answered.')).toHaveCount(0)
  await page.getByRole('searchbox', { name: 'Search tool catalog' }).fill('issues')
  await expect(page.locator('#tool-catalog')).toContainText('Search issues')
  state.catalogFailure = false
  await page.getByRole('button', { name: 'Retry tool catalog' }).click()
  await expect(page.locator('#tool-catalog').getByRole('alert')).toHaveCount(0)
})

test('ordinary stdio configuration writes block Cancel and category exit until the result is known', async ({ page, context }) => {
  const state = await fixture(context)
  state.servers[0] = { ...state.servers[0], transport: 'stdio', command: 'npx', args: ['trusted-mcp'] }
  let release
  state.saveGate = new Promise(resolve => { release = resolve })
  await page.goto('/settings/mcp/servers')
  await settingsAction(page, page.locator('.integration-card'), 'Connection settings')
  await page.getByLabel('Command', { exact: true }).fill('node')
  await page.getByRole('button', { name: 'Save connection', exact: true }).click()
  await expect.poll(() => state.writes.length).toBe(1)
  await expect(page.locator('.integration-add').getByRole('button', { name: 'Cancel', exact: true })).toBeDisabled()
  await page.getByRole('navigation', { name: 'Settings categories' }).getByRole('link', { name: 'Chat defaults', exact: true }).click()
  await expect(page).toHaveURL('/settings/mcp/servers')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.locator('.integration-add').getByRole('status')).toContainText('Saving trusted stdio configuration')
  release()
  await expect(page.locator('.integration-add')).toHaveCount(0)
  expect(state.servers[0].command).toBe('node')
  expect(state.writes).toHaveLength(1)
})

test('changed and recreated MCP connections never reuse old test evidence', async ({ page, context }) => {
  const state = await fixture(context)
  await page.goto('/settings/mcp/servers')
  const row = page.locator('.integration-card')
  state.testFailure = true
  await settingsAction(page, row, 'Test')
  await expect(row).toContainText('Check failed')
  await settingsAction(page, row, 'Connection settings')
  await page.getByLabel('Endpoint URL', { exact: true }).fill('https://repaired.example.test/mcp')
  await page.getByRole('button', { name: 'Save connection', exact: true }).click()
  await expect(page.locator('.integration-add')).toHaveCount(0)
  await expect(row).not.toContainText('Probe unavailable')
  await expect(row).toContainText('Ready')
  state.testFailure = false
  await settingsAction(page, row, 'Test')
  await expect(row).toContainText('Connection answered')
  state.catalogToolCount = 0
  await settingsAction(page, row, 'Connection settings')
  await page.getByLabel('Endpoint URL', { exact: true }).fill('https://different.example.test/mcp')
  await page.getByRole('button', { name: 'Save connection', exact: true }).click()
  await expect(page.locator('.integration-add')).toHaveCount(0)
  await expect(row).not.toContainText('Connection answered')
  await expect(row).toContainText('Unknown — test connection')
  await settingsAction(page, row, 'Remove')
  await page.getByRole('dialog').getByRole('button', { name: 'OK', exact: true }).click()
  await expect(row).toHaveCount(0)
  await page.getByRole('button', { name: 'Add server', exact: true }).click()
  await page.getByLabel('Name', { exact: true }).fill('linear')
  await page.getByLabel('Endpoint URL', { exact: true }).fill('https://new.example.test/mcp')
  await page.locator('.integration-add').getByRole('button', { name: 'Connect', exact: true }).click()
  await expect(page.locator('.integration-add')).toHaveCount(0)
  await expect(row).toContainText('Unknown — test connection')
  await expect(row).toContainText('Not checked on this page')
})

test('model load retries are blocked during authoritative writes and the saved configuration wins', async ({ page, context }) => {
  const state = await fixture(context, true)
  await page.goto('/settings/agents#model-integrations')
  await expect(page.locator('.integration-card')).toBeVisible()
  state.loadFailure = true
  await page.getByRole('button', { name: 'Refresh models' }).click()
  await expect(page.getByRole('button', { name: 'Retry loading integrations' })).toBeEnabled()
  await settingsAction(page, page.locator('.integration-card'), 'Configure')
  await page.getByLabel('Base URL').fill('https://saved.example.test')
  let release
  state.saveGate = new Promise(resolve => { release = resolve })
  await page.getByRole('button', { name: 'Save configuration' }).click()
  await expect.poll(() => state.writes.length).toBe(1)
  await expect(page.getByRole('button', { name: 'Retry loading integrations' })).toBeDisabled()
  state.loadFailure = false
  release()
  await expect(page.locator('.integration-add')).toHaveCount(0)
  await settingsAction(page, page.locator('.integration-card'), 'Configure')
  await expect(page.getByLabel('Base URL')).toHaveValue('https://saved.example.test')
  expect(state.writes).toHaveLength(1)
})
