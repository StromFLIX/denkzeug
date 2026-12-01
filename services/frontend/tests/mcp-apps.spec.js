import { test, expect } from '@playwright/test'
import { rolldown } from 'rolldown'
import { mockAgents } from './agent-fixture.js'
import { mockDesign } from './design-fixture.js'
import { PREFERENCES_KEY } from '../src/preferences-schema.js'

let appHtml
// Exercise a real third-party protocol client (the official App SDK), not a
// Denkzeug-specific iframe handshake. No external MCP service is needed in CI.
test.beforeAll(async () => {
  const build = await rolldown({ input: new URL('./fixtures/mcp-app-client.js', import.meta.url).pathname })
  const { output } = await build.generate({ format: 'iife', minify: true })
  await build.close()
  appHtml = `<html><body><h2 id="result">Waiting</h2><input aria-label="Local filter"><button id="copy">Copy Markdown</button><button id="link">Open release page</button><button id="send-fix" data-agent-id="agent-1">Fix with Marvin</button><p id="status"></p><script>${output[0].code.replace(/<\/script/gi, '<\\/script')}</script></body></html>`
})

test.afterEach(async ({ page }) => {
  await page.evaluate(() => window.connection?.close())
})

async function harness (page, context = { theme: 'light', displayMode: 'inline' }, html = appHtml) {
  await page.goto('/tests/fixtures/mcp-host.html')
  await page.evaluate(async ({ html, context }) => {
    const { connectApp } = await import('/src/mcp-apps.js')
    const frame = document.querySelector('#view')
    window.connection = await connectApp(frame, {
      html, input: { version: 'v1.2.3' },
      result: { content: [{ type: 'text', text: 'Original Markdown' }], structuredContent: { notes: '# A useful release', version: 'v1.2.3' } }
    }, 'http://127.0.0.1:8092', {
      context,
      resize: height => { frame.style.height = `${height}px` },
      ready: () => { document.querySelector('#host-status').textContent = 'Ready' },
      error: text => { document.querySelector('#host-status').textContent = text },
      openLink: url => { document.querySelector('#host-link').href = url; document.querySelector('#host-link').textContent = 'Release' }
    })
  }, { html, context })
}

test('official App SDK receives data, sizes, links and handles unsupported capabilities', async ({ page }) => {
  await harness(page)
  const view = page.frameLocator('#view').frameLocator('iframe')
  await expect(page.locator('#host-status')).toHaveText('Ready')
  await expect(view.locator('#result')).toHaveText('# A useful release')
  await view.locator('#link').click()
  await expect(page.locator('#host-link')).toHaveAttribute('href', 'https://github.com/example/project/releases/new')
  await expect(view.locator('#status')).toContainText('tools blocked')
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'])
  await view.locator('#copy').click()
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe('# A useful release')
  await expect(page.locator('#view')).toHaveJSProperty('height', '')
  await page.evaluate(() => window.connection.close())
})

test('dark surfaces exist before app scripts and change theme without reloading', async ({ page }) => {
  await harness(page, { theme: 'dark', styles: { variables: {
    '--color-background-primary': '#171b26', '--color-text-primary': '#edf0f8'
  } } }, appHtml.replace('<html>', '<html><head><script>window.firstSurface = { scheme: getComputedStyle(document.documentElement).colorScheme, background: getComputedStyle(document.documentElement).backgroundColor }</script></head>'))
  const frame = page.locator('#view')
  const proxy = page.frameLocator('#view')
  const view = proxy.frameLocator('iframe')
  await expect(view.locator('#result')).toHaveText('# A useful release')
  await expect(frame).toHaveCSS('color-scheme', 'dark')
  await expect(frame).toHaveCSS('background-color', 'rgb(23, 27, 38)')
  await expect(proxy.locator('html')).toHaveCSS('background-color', 'rgb(23, 27, 38)')
  await expect(proxy.locator('iframe')).toHaveCSS('color-scheme', 'dark')
  await expect(proxy.locator('iframe')).toHaveCSS('background-color', 'rgb(23, 27, 38)')
  await expect(view.locator('html')).toHaveCSS('color-scheme', 'dark')
  await expect(view.locator('html')).toHaveCSS('background-color', 'rgb(23, 27, 38)')
  await expect(view.locator('html')).toHaveCSS('color', 'rgb(237, 240, 248)')
  const content = page.frames().find(item => item.url() === 'about:srcdoc')
  expect(await content.evaluate(() => window.firstSurface)).toEqual({ scheme: 'dark', background: 'rgb(23, 27, 38)' })
  await view.getByRole('textbox', { name: 'Local filter' }).fill('preserved across themes')
  const original = await frame.getAttribute('src')
  for (const [theme, background, color, rgb] of [
    ['dark', '#14121d', '#efebf7', 'rgb(20, 18, 29)'],
    ['light', '#fafafa', '#111111', 'rgb(250, 250, 250)'],
    ['dark', '#101517', '#e5edee', 'rgb(16, 21, 23)']
  ]) {
    await page.evaluate(({ theme, background, color }) => window.connection.setContext({ theme, styles: { variables: {
      '--color-background-primary': background, '--color-text-primary': color
    } } }), { theme, background, color })
    await expect(frame).toHaveCSS('color-scheme', theme)
    await expect(frame).toHaveCSS('background-color', rgb)
    await expect(proxy.locator('html')).toHaveCSS('color-scheme', theme)
    await expect(proxy.locator('html')).toHaveCSS('background-color', rgb)
    await expect(proxy.locator('iframe')).toHaveCSS('background-color', rgb)
    await expect(view.locator('html')).toHaveCSS('color-scheme', theme)
    await expect(view.locator('html')).toHaveCSS('background-color', rgb)
    await expect(view.getByRole('textbox', { name: 'Local filter' })).toHaveValue('preserved across themes')
    await expect(frame).toHaveAttribute('src', original)
  }
  // The opaque app cannot forge a host context change back into the proxy.
  await content.evaluate(() => parent.postMessage({ jsonrpc: '2.0', method: 'ui/notifications/host-context-changed', params: { theme: 'light' } }, '*'))
  await expect(proxy.locator('html')).toHaveCSS('color-scheme', 'dark')
  await page.screenshot({ path: '/workspace/mcp-app-dark-surface.png' })
})

for (const selector of ['html', '@layer base { html', '*']) {
  test(`host surface defaults preserve authored ${selector} styles`, async ({ page }) => {
    const css = `${selector} { background-color: rgb(40, 50, 60); color: rgb(200, 210, 220); }${selector.startsWith('@layer') ? ' }' : ''}`
    await harness(page, { theme: 'dark' }, appHtml.replace('<html>', `<html><head><style>${css}</style></head>`))
    const view = page.frameLocator('#view').frameLocator('iframe')
    await expect(view.locator('#result')).toHaveText('# A useful release')
    await expect(view.locator('html')).toHaveCSS('background-color', 'rgb(40, 50, 60)')
    await expect(view.locator('html')).toHaveCSS('color', 'rgb(200, 210, 220)')
    await page.evaluate(() => window.connection.setContext({ theme: 'light' }))
    await expect(view.locator('html')).toHaveCSS('color-scheme', 'light')
    await expect(view.locator('html')).toHaveCSS('background-color', 'rgb(40, 50, 60)')
  })
}

test('sandbox blocks parent access and unapproved network requests', async ({ page }) => {
  await harness(page)
  const view = page.frameLocator('#view').frameLocator('iframe')
  await expect(view.locator('#result')).toHaveText('# A useful release')
  const frame = page.frames().find(item => item.url() === 'about:srcdoc')
  const isolation = await frame.evaluate(async () => {
    let parentBlocked = false, networkBlocked = false
    try { parent.document.body.textContent } catch { parentBlocked = true }
    try { await fetch('https://example.com') } catch { networkBlocked = true }
    return { parentBlocked, networkBlocked, cookie: (() => { try { return document.cookie } catch { return 'blocked' } })() }
  })
  expect(isolation).toEqual({ parentBlocked: true, networkBlocked: true, cookie: 'blocked' })
  const guarded = await frame.evaluate(() => {
    const child = document.createElement('iframe')
    document.body.append(child)
    let nestedRTC = false
    try { nestedRTC = typeof child.contentWindow.RTCPeerConnection === 'function' } catch { /* opaque child */ }
    let replaceBlocked = false
    try { Object.defineProperty(globalThis, 'RTCPeerConnection', { value: 'restored' }) } catch { replaceBlocked = true }
    child.remove()
    return { rtc: typeof RTCPeerConnection, nestedRTC, replaceBlocked }
  })
  expect(guarded).toEqual({ rtc: 'undefined', nestedRTC: false, replaceBlocked: true })
  await page.screenshot({ path: '/workspace/mcp-app-host.png', fullPage: true })
})

test('saved workflow results and tool results share the inline host without replay', async ({ page, context }) => {
  const state = await mockAgents(context)
  const descriptor = { id: 'saved-app', title: 'Release notes', app_id: 'release-notes', revision: 1 }
  const columns = `| ${Array(48).fill('Column').join(' | ')} |`
  const divider = `| ${Array(48).fill('---').join(' | ')} |`
  state.data.messages = [
    { id: 'result', role: 'assistant', content: 'Release prepared.', created_at: Date.now() / 1000, meta: { apps: [descriptor], origin: { kind: 'workflow', workflow: 'prepare-release', relation: 'result' } } },
    { id: 'explanation', role: 'assistant', content: `Explanation with a wide table:\n\n${columns}\n${divider}\n${columns}`, created_at: Date.now() / 1000, meta: {} },
    { id: 'prompt', role: 'user', content: 'Thanks!', meta: {} }
  ]
  async function expectFullChatWidth () {
    await expect.poll(() => page.locator('.thread__inner').evaluate(thread => {
      const column = thread.getBoundingClientRect()
      const padding = getComputedStyle(thread)
      const left = column.left + parseFloat(padding.paddingLeft)
      const right = column.right - parseFloat(padding.paddingRight)
      const reply = thread.querySelector('#message-explanation .bubble')
      const card = thread.querySelector('.mcp-app')
      const frame = card?.querySelector('iframe')
      const table = reply?.querySelector('.markdown-table')
      const time = thread.querySelector('#message-result .msg__time')
      const prompt = thread.querySelector('#message-prompt .bubble')
      if (!reply || !frame || !table || !time || !prompt) return false
      const fillsColumn = el => {
        const box = el.getBoundingClientRect()
        return Math.abs(box.left - left) < 1 && Math.abs(box.right - right) < 1
      }
      return [reply, card, table].every(fillsColumn) &&
        frame.clientWidth === card.clientWidth &&
        time.getBoundingClientRect().top >= card.getBoundingClientRect().bottom &&
        table.scrollWidth > table.clientWidth && thread.scrollWidth <= thread.clientWidth &&
        prompt.getBoundingClientRect().width < reply.getBoundingClientRect().width
    })).toBe(true)
  }
  let loads = 0
  const mutations = []
  page.on('request', request => { if (request.method() === 'POST' && /\/api\/(workflows|chats).*\/(run|messages)/.test(request.url())) mutations.push(request.url()) })
  await context.route('**/api/mcp-apps/runtime', route => route.fulfill({ json: { sandbox_url: 'http://127.0.0.1:8092' } }))
  await context.route('**/api/chats/alpha/apps/saved-app', route => {
    loads++
    return route.fulfill({ json: { html: appHtml, input: {}, title: 'Release notes', result: { content: [{ type: 'text', text: 'Release prepared.' }], structuredContent: { notes: '# A useful release' } } } })
  })
  await page.goto('/chats/alpha')
  const view = page.frameLocator('iframe[title="Release notes"]').frameLocator('iframe')
  await expect(view.locator('#result')).toHaveText('# A useful release')
  const summary = page.getByText('Release prepared.', { exact: true })
  await expect(summary).toHaveCount(1)
  await expect(summary).toBeHidden()
  for (const width of [1440, 540, 320]) {
    await page.setViewportSize({ width, height: 1000 })
    await expectFullChatWidth()
  }
  await page.getByText('Original result', { exact: true }).click()
  await expect(summary).toBeVisible()
  await page.reload()
  await expect(view.locator('#result')).toHaveText('# A useful release')
  await expect(summary).toBeHidden()
  expect(loads).toBe(2)
  expect(mutations).toEqual([])
  await page.screenshot({ path: '/workspace/mcp-app-chat.png', fullPage: true })
  // The tool-result adapter uses the identical component outside collapsed tool details.
  state.data.messages[0].meta = { steps: [{ kind: 'tool', id: 'call', name: 'weather_forecast', ok: true, result: 'Release prepared.', app: descriptor }] }
  await page.reload()
  await expect(view.locator('#result')).toHaveText('# A useful release')
  await expectFullChatWidth()
  expect(mutations).toEqual([])
})

test('a workflow app fetch failure opens the only copy of the chat summary', async ({ page, context }) => {
  const state = await mockAgents(context)
  const descriptor = { id: 'missing-app', title: 'Digest', app_id: 'digest', revision: 1 }
  state.data.messages = [{ id: 'result', role: 'assistant', content: '**Digest fallback**', created_at: Date.now() / 1000, meta: { apps: [descriptor], origin: { kind: 'workflow', workflow: 'digest', relation: 'result' } } }]
  await context.route('**/api/chats/alpha/apps/missing-app', route => route.fulfill({ status: 404, json: { detail: 'App not found' } }))

  await page.goto('/chats/alpha')
  const card = page.getByRole('region', { name: 'Digest', exact: true })
  await expect(card.getByRole('button', { name: 'Reload interface' })).toBeVisible()
  await expect(card.locator('details strong').filter({ hasText: 'Digest fallback' })).toBeVisible()
  await expect(page.getByText('Digest fallback', { exact: true })).toHaveCount(1)
})

test('latest execution and run details open the saved app independently of chat', async ({ page, context }) => {
  const state = await mockDesign(context)
  const app = { id: 'snapshot-1', title: 'Release notes' }
  const run = { workflow_id: 'digest-1', workflow: 'digest', status: 'completed', trigger: 'manual', created_at: 1700000000, result: { summary: '**Release prepared.**' } }
  state.workflow.runs = [{ ...run, app }]
  await context.route('**/api/runs/digest-1', route => route.fulfill({ json: { run, app, history_status: 'expired' } }))
  await context.route('**/api/mcp-apps/runtime', route => route.fulfill({ json: { sandbox_url: 'http://127.0.0.1:8092' } }))
  let loads = 0
  await context.route('**/api/runs/digest-1/app', route => {
    loads++
    return route.fulfill({ json: { html: appHtml, input: {}, title: app.title, result: { content: [], structuredContent: { notes: '# Pinned release notes' } } } })
  })
  await page.goto('/workflows/digest')
  const view = page.frameLocator('iframe[title="Release notes"]').frameLocator('iframe')
  const summary = page.locator('.execution-output strong')
  const original = page.getByText('Original result', { exact: true })
  await expect(summary).toHaveText('Release prepared.')
  await expect(summary).toBeHidden()
  await expect(view.locator('#result')).toHaveText('# Pinned release notes')
  await original.click()
  await expect(summary).toBeVisible()
  await page.getByRole('link', { name: 'View result' }).click()
  await expect(page.getByRole('heading', { name: 'Output', exact: true })).toBeVisible()
  await expect(view.locator('#result')).toHaveText('# Pinned release notes')
  await expect(summary).toBeHidden()
  await original.click()
  await expect(summary).toBeVisible()
  expect(loads).toBe(2)
})

test('cards lazy-load once and retain dark frame surfaces and local state while scrolling', async ({ page, context }) => {
  await page.addInitScript(key => localStorage.setItem(key, JSON.stringify({ theme: 'denkzeug-night' })), PREFERENCES_KEY)
  const state = await mockAgents(context)
  const descriptor = { id: 'persistent-card', title: 'Persistent card', app_id: 'report', revision: 1 }
  state.data.messages = [
    { id: 'card-message', role: 'assistant', content: 'Saved result', created_at: Date.now() / 1000, meta: { apps: [descriptor] } },
    { id: 'later-message', role: 'assistant', content: Array.from({ length: 90 }, () => 'Later conversation content.').join('\n\n') + '\n\nEnd of scroll test.', created_at: Date.now() / 1000, meta: {} }
  ]
  let loads = 0
  const mutations = []
  page.on('request', request => { if (request.method() === 'POST' && /\/api\/(workflows|chats).*\/(run|messages)/.test(request.url())) mutations.push(request.url()) })
  await context.route('**/api/mcp-apps/runtime', route => route.fulfill({ json: { sandbox_url: 'http://127.0.0.1:8092' } }))
  await context.route('**/api/chats/alpha/apps/persistent-card', route => {
    loads++
    return route.fulfill({ json: { html: appHtml, input: {}, title: descriptor.title, result: { content: [], structuredContent: { notes: '# Persistent result' } } } })
  })
  await page.goto('/chats/alpha')
  const panel = page.locator('#chat-conversation-panel')
  const card = page.getByRole('region', { name: descriptor.title, exact: true })
  const end = page.getByText('End of scroll test.', { exact: true })
  await expect(end).toBeInViewport()
  await expect(card).not.toBeInViewport()
  expect(loads).toBe(0)
  await expect(card.getByText('Interactive result loads when visible.')).toHaveCount(1)

  await card.scrollIntoViewIfNeeded()
  const frame = page.locator('iframe[title="Persistent card"]')
  const view = page.frameLocator('iframe[title="Persistent card"]').frameLocator('iframe')
  await expect(view.locator('#result')).toHaveText('# Persistent result')
  await view.getByRole('textbox', { name: 'Local filter' }).fill('keep this filter')
  const originalFrame = await frame.elementHandle()
  expect(loads).toBe(1)

  const proxy = page.frameLocator('iframe[title="Persistent card"]')
  const expectDarkSurfaces = async () => {
    for (const layer of [frame, proxy.locator('html'), proxy.locator('iframe'), view.locator('html')]) {
      await expect(layer).toHaveCSS('color-scheme', 'dark')
      await expect(layer).toHaveCSS('background-color', 'rgb(23, 27, 38)')
    }
  }
  await expectDarkSurfaces()
  for (let cycle = 0; cycle < 4; cycle++) {
    await panel.evaluate(node => node.scrollTo({ top: node.scrollHeight, behavior: 'instant' }))
    await expect(end).toBeInViewport()
    await expect(card).not.toBeInViewport()
    // Let visibility observers run after the scroll without a timing sleep.
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
    await expect(frame).toBeAttached()
    expect(await originalFrame.evaluate(node => node.isConnected)).toBe(true)
    await expect(view.getByRole('textbox', { name: 'Local filter' })).toHaveValue('keep this filter')
    await card.scrollIntoViewIfNeeded()
    await expect(view.locator('#result')).toHaveText('# Persistent result')
    await expect(view.getByRole('textbox', { name: 'Local filter' })).toHaveValue('keep this filter')
    await expectDarkSurfaces()
    expect(loads).toBe(1)
  }
  // Exercise the real preferences watcher via the cross-tab storage path.
  const changeTheme = theme => page.evaluate(({ key, theme }) => {
    localStorage.setItem(key, JSON.stringify({ ...JSON.parse(localStorage.getItem(key)), theme }))
    window.dispatchEvent(new StorageEvent('storage', { key, storageArea: localStorage }))
  }, { key: PREFERENCES_KEY, theme })
  await changeTheme('denkzeug')
  await expect(page.locator('html')).toHaveCSS('color-scheme', 'light')
  await expect(view.locator('html')).toHaveCSS('color-scheme', 'light')
  await changeTheme('denkzeug-night')
  await expectDarkSurfaces()
  await expect(view.getByRole('textbox', { name: 'Local filter' })).toHaveValue('keep this filter')
  expect(loads).toBe(1)
  await page.screenshot({ path: '/workspace/mcp-app-dark-scroll.png' })
  // A normal live snapshot also replaces message/meta descriptor objects.
  state.data.messages[0].content = 'Saved result updated by live snapshot'
  await expect(page.getByText('Saved result updated by live snapshot', { exact: true })).toBeVisible()
  await expect(view.getByRole('textbox', { name: 'Local filter' })).toHaveValue('keep this filter')
  expect(loads).toBe(1)
  await page.getByRole('tab', { name: 'Workspace', exact: true }).click()
  await expect(frame).toBeAttached()
  await page.getByRole('tab', { name: 'Chat', exact: true }).click()
  await expect(view.getByRole('textbox', { name: 'Local filter' })).toHaveValue('keep this filter')
  expect(loads).toBe(1)
  expect(mutations).toEqual([])
  await page.getByRole('link', { name: 'Settings', exact: true }).click()
  await expect(frame).toHaveCount(0)
  expect(await originalFrame.evaluate(node => node.isConnected)).toBe(false)
})

for (const width of [1440, 390]) {
 test(`app-heavy chat stays stable through loading and resizing at ${width}px`, async ({ page, context }) => {
  await page.setViewportSize({ width, height: 1000 })
  const state = await mockAgents(context)
  state.data.messages = Array.from({ length: 12 }, (_, index) => ({
    id: `result-${index}`, role: 'assistant', content: `Saved summary ${index}`, meta: {
      apps: [{ id: `app-${index}`, title: `Report ${index}`, app_id: 'report', revision: 1 }]
    }
  }))
  const loads = []
  let releaseLatest
  const latestGate = new Promise(resolve => { releaseLatest = resolve })
  await context.route('**/api/mcp-apps/runtime', route => route.fulfill({ json: { sandbox_url: 'http://127.0.0.1:8092' } }))
  await context.route('**/api/chats/alpha/apps/*', async route => {
    const id = route.request().url().split('/').at(-1)
    loads.push(id)
    if (id === 'app-11') await latestGate
    await route.fulfill({ json: { html: appHtml, title: `Report ${id.slice(4)}`, result: { content: [], structuredContent: { notes: `Loaded ${id}` } } } })
  })
  await page.goto('/chats/alpha')
  const latest = page.getByRole('region', { name: 'Report 11', exact: true })
  await expect(latest).toBeInViewport()
  await expect.poll(() => loads.includes('app-11')).toBe(true)
  expect(loads).not.toContain('app-0')
  const bounds = () => latest.evaluate(node => {
    const box = node.getBoundingClientRect()
    return { top: box.top, height: box.height }
  })
  const before = await bounds()
  releaseLatest()
  const frame = latest.locator('iframe')
  const proxy = page.frameLocator('iframe[title="Report 11"]')
  await expect(proxy.frameLocator('iframe').locator('#result')).toHaveText('Loaded app-11')
  expect(await bounds()).toEqual(before)
  // Send the actual SDK notification from the origin-bound proxy window.
  for (const height of [1400, 100, 900, 320]) {
    await proxy.locator('body').evaluate((_, height) => parent.postMessage({
      jsonrpc: '2.0', method: 'ui/notifications/size-changed', params: { height }
    }, 'http://127.0.0.1:9012'), height)
    await expect(frame).toHaveCSS('height', `${height}px`)
    expect(await bounds()).toEqual(before)
    await expect(latest).toBeInViewport()
    if (height === 1400) {
      const area = latest.locator('.mcp-app__viewport')
      await area.focus()
      await page.keyboard.press('End')
      await expect.poll(() => area.evaluate(node => node.scrollTop)).toBeGreaterThan(0)
      expect(await bounds()).toEqual(before)
      await page.keyboard.press('Home')
    }
  }
  await expect(latest.locator('.mcp-app__viewport')).toHaveJSProperty('clientHeight', 420)
  await page.screenshot({ path: `/workspace/mcp-app-stable-chat-${width}.png` })
 })
}

test('owner workflow apps can start a new agent chat via ui/message while remote MCP apps cannot', async ({ page, context }) => {
  const state = await mockAgents(context)
  const marvin = state.addAgent('Marvin - Denkzeug', { model: 'test/plain', project_ids: ['a'.repeat(32)] })
  expect(marvin.id).toBe('agent-1')
  const workflowDescriptor = { id: 'audit-card', title: 'Issue audit', app_id: 'issue-audit', revision: 1 }
  const remoteDescriptor = { id: 'remote-card', title: 'Remote tool card' }
  state.data.messages = [
    {
      id: 'remote-msg', role: 'assistant', content: 'Tool done.', created_at: Date.now() / 1000,
      meta: { steps: [{ kind: 'tool', id: 'call-1', name: 'third_party_tool', ok: true, result: 'ok', app: remoteDescriptor }] }
    },
    {
      id: 'audit-msg', role: 'assistant', content: 'Audit complete.', created_at: Date.now() / 1000,
      meta: { apps: [workflowDescriptor], origin: { kind: 'workflow', workflow: 'weekly_nautionette_issue_audit', relation: 'result' } }
    }
  ]
  await context.route('**/api/mcp-apps/runtime', route => route.fulfill({ json: { sandbox_url: 'http://127.0.0.1:8092' } }))
  await context.route('**/api/chats/alpha/apps/remote-card', route => route.fulfill({
    json: {
      html: appHtml, input: {}, title: 'Remote tool card',
      source: { kind: 'mcp', tool: 'third_party_tool', resource_uri: 'ui://third-party/card' },
      result: { content: [], structuredContent: { notes: 'Attempted remote injection' } }
    }
  }))
  await context.route('**/api/chats/alpha/apps/audit-card', route => route.fulfill({
    json: {
      html: appHtml, input: {}, title: 'Issue audit', app_id: 'issue-audit', revision: 1,
      source: 'workflow',
      result: { content: [], structuredContent: { notes: 'Investigate and fix subagent width accounting in subagents.py' } }
    }
  }))

  await page.goto('/chats/alpha')
  // Remote third-party MCP app must NOT be able to start a chat.
  await page.getByRole('region', { name: 'Remote tool card', exact: true }).scrollIntoViewIfNeeded()
  const remoteView = page.frameLocator('iframe[title="Remote tool card"]').frameLocator('iframe')
  await expect(remoteView.locator('#result')).toHaveText('Attempted remote injection')
  await remoteView.locator('#send-fix').click()
  await expect(remoteView.locator('#status')).toHaveText('message blocked')
  expect(state.created).toEqual([])
  expect(state.sent).toEqual([])

  // Owner-published workflow app starts a new chat with Marvin and sends the prompt.
  await page.getByRole('region', { name: 'Issue audit', exact: true }).scrollIntoViewIfNeeded()
  const auditView = page.frameLocator('iframe[title="Issue audit"]').frameLocator('iframe')
  await expect(auditView.locator('#result')).toHaveText('Investigate and fix subagent width accounting in subagents.py')
  await auditView.locator('#send-fix').click()
  const handoff = page.getByRole('region', { name: 'Start an agent chat' })
  await expect(handoff.getByRole('heading')).toHaveText('New chat with Marvin - Denkzeug')
  expect(state.created).toEqual([])
  expect(state.sent).toEqual([])
  await handoff.getByRole('button', { name: 'Start chat', exact: true }).click()
  await expect(page).toHaveURL(/\/chats\/created-1$/)
  expect(state.created).toEqual([{ agent_id: 'agent-1', title: 'Fix from audit' }])
  await expect.poll(() => state.sent.length).toBe(1)
  expect(state.sent[0]).toMatchObject({
    text: 'Investigate and fix subagent width accounting in subagents.py',
    project_ids: ['a'.repeat(32)]
  })
  await expect(page.getByText('Investigate and fix subagent width accounting in subagents.py')).toBeVisible()
})

async function handoffFixture (page, context, { autoSend = false, missing = false } = {}) {
  const state = await mockAgents(context)
  state.addAgent('Marvin - Denkzeug', { model: 'test/plain' })
  state.data.messages = [{ id: 'report', role: 'assistant', content: 'Audit complete.', meta: { apps: [{ id: 'audit', title: 'Audit', app_id: 'audit', revision: 1 }] } }]
  await context.route('**/api/mcp-apps/runtime', r => r.fulfill({ json: { sandbox_url: 'http://127.0.0.1:8092' } }))
  await context.route('**/api/chats/alpha/apps/audit', r => r.fulfill({ json: {
    html: autoSend ? appHtml.replace('<body>', '<body data-auto-send="true">') : appHtml,
    title: 'Audit', source: 'workflow', result: { content: [], structuredContent: { notes: 'Fix the synthetic bug.' } }
  } }))
  if (missing) await context.route('**/api/agents/agent-1', r => r.fulfill({ status: 404, json: { detail: 'Agent not found' } }))
  await page.goto('/chats/alpha')
  const view = page.frameLocator('iframe[title="Audit"]').frameLocator('iframe')
  await expect(view.locator('#result')).toHaveText('Fix the synthetic bug.')
  return { state, view }
}

for (const width of [1440, 390]) {
  test(`fullscreen app covers Denkzeug and preserves iframe state at ${width}px`, async ({ page, context }) => {
    await page.setViewportSize({ width, height: 900 })
    const { state, view } = await handoffFixture(page, context)
    const frame = page.locator('iframe[title="Audit"]')
    const identity = await frame.elementHandle()
    const overflow = await page.evaluate(() => document.body.style.overflow)
    await view.getByRole('textbox', { name: 'Local filter' }).fill('keep this filter')
    const expand = page.getByRole('button', { name: 'Expand Audit', exact: true })
    await expand.click()
    const dialog = page.getByRole('dialog', { name: 'Audit', exact: true })
    await expect(dialog).toBeVisible()
    const bounds = await dialog.boundingBox()
    expect(bounds.x).toBe(0)
    expect(bounds.y).toBe(0)
    expect(bounds.width).toBe(width)
    expect(bounds.height).toBe(900)
    await expect(page.locator('body')).toHaveCSS('overflow', 'hidden')
    await expect(view.getByRole('textbox', { name: 'Local filter' })).toHaveValue('keep this filter')
    expect(await frame.evaluate((el, original) => el === original, identity)).toBe(true)
    await page.getByRole('button', { name: 'Close fullscreen app' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(expand).toBeFocused()
    await expect(view.getByRole('textbox', { name: 'Local filter' })).toHaveValue('keep this filter')
    expect(await frame.evaluate((el, original) => el === original, identity)).toBe(true)
    await expand.click()
    await view.getByRole('textbox', { name: 'Local filter' }).focus()
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(expand).toBeFocused()
    await expand.click()
    await page.screenshot({ path: `/workspace/fullscreen-app-${width}.png` })
    expect(state.created).toEqual([])
    expect(state.sent).toEqual([])
    await page.goto('/settings')
    await expect.poll(() => page.evaluate(() => document.body.style.overflow)).toBe(overflow)
  })
}

test('unsolicited app messages only prepare a host review and dismissal runs nothing', async ({ page, context }) => {
  const { state } = await handoffFixture(page, context, { autoSend: true })
  const panel = page.getByRole('region', { name: 'Start an agent chat' })
  await expect(panel).toBeVisible()
  await expect(panel.getByRole('textbox', { name: 'Prompt' })).toHaveValue('Fix the synthetic bug.')
  expect(state.created).toEqual([])
  expect(state.sent).toEqual([])
  await panel.getByRole('button', { name: 'Dismiss' }).click()
  await expect(panel).toHaveCount(0)
  expect(state.created).toEqual([])
})

test('missing saved agent never silently starts a default-agent chat', async ({ page, context }) => {
  const { state, view } = await handoffFixture(page, context, { missing: true })
  await view.locator('#send-fix').click()
  await expect(page.getByText('Agent not found', { exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Start an agent chat' })).toHaveCount(0)
  expect(state.created).toEqual([])
  expect(state.sent).toEqual([])
})

test('uncertain chat creation is not automatically replayed or sent twice', async ({ page, context }) => {
  const { state, view } = await handoffFixture(page, context)
  let creates = 0
  await context.route('**/api/chats', async r => {
    if (r.request().method() !== 'POST') return r.fallback()
    creates++
    return r.abort('failed')
  })
  await view.locator('#send-fix').click()
  const panel = page.getByRole('region', { name: 'Start an agent chat' })
  await panel.getByRole('button', { name: 'Start chat', exact: true }).click()
  await expect(page.getByText('Chat creation could not be confirmed.', { exact: false })).toBeVisible()
  await expect(panel.getByRole('button', { name: 'Start chat', exact: true })).toBeDisabled()
  expect(creates).toBe(1)
  expect(state.sent).toEqual([])
})

test('same-origin and malformed sandbox requests fail closed', async ({ request }) => {
  const denied = await request.get('http://127.0.0.1:8092/sandbox.html?parent=https%3A%2F%2Fevil.example')
  expect(denied.status()).toBe(400)
  const injected = await request.get(`http://127.0.0.1:8092/sandbox.html?parent=http%3A%2F%2F127.0.0.1%3A9012&csp=${encodeURIComponent(JSON.stringify({ resourceDomains: ["https://example.com; script-src *"] }))}`)
  expect(injected.status()).toBe(400)
  const normal = await request.get('http://127.0.0.1:8092/sandbox.html?parent=http%3A%2F%2F127.0.0.1%3A9012')
  expect(normal.headers()['content-security-policy']).toContain("connect-src 'none'")
  expect(normal.headers()['content-security-policy']).toContain("base-uri 'none'")
})
