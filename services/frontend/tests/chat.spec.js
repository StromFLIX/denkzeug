import { test, expect, fulfillAccount } from './account-fixture.js'
import { createSSEFixture, snapshotFrame } from './sse-fixture.js'
import { openChatConfiguration, closeChatConfiguration, searchWorkspace, workspaceSearch } from './helpers'
import { PREFERENCES_KEY } from '../src/preferences-schema.js'

function refreshReadState (data) {
  const lastRead = data.messages.findIndex((message) => message.id === data.chat.last_read_message_id)
  data.chat.unread = Boolean(data.chat.marked_unread || data.messages.some((message, index) => index > lastRead && message.role === 'assistant'))
  data.chat.answering = Boolean(data.active_turn)
  return data
}

async function mockChats (context, state) {
  const sse = await createSSEFixture(context)
  await context.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    const method = route.request().method()
    if (path.startsWith('/api/auth/')) return fulfillAccount(route)
    if (state.disconnected) return route.abort('internetdisconnected')
    if (path === '/api/events') return sse(route, () => state.disconnected || state.eventsDisconnected ? null : ': connected\n\n')
    if (path === '/api/system') {
      if (state.systemOffline) return route.abort('internetdisconnected')
      return route.fulfill({ json: { components: [], agent_sets: [] } })
    }
    if (path === '/api/catalog') return route.fulfill({ json: { models: state.models || [], model_tiers: state.model_tiers || [], tools: [], agent_sets: [], default_model: 'test/model' } })
    if (path === '/api/chats' && method === 'POST') {
      const chat = { ...state.chats.alpha.chat, ...route.request().postDataJSON(), id: 'created', title: 'New chat' }
      state.chats.created = { chat, messages: [], active_turn: null }
      return route.fulfill({ json: chat })
    }
    if (path === '/api/chats') return route.fulfill({ json: { chats: Object.values(state.chats).map((data) => ({ ...refreshReadState(data).chat, message_count: data.messages.length })) } })
    if (path === '/api/workflows') return route.fulfill({ json: { workflows: [] } })
    if (path === '/api/drafts') return route.fulfill({ json: { drafts: [] } })
    if (path === '/api/runs') return route.fulfill({ json: { runs: [] } })
    const draftPath = path.match(/^\/api\/chats\/([^/]+)\/draft$/)
    if (draftPath) {
      if (!state.syncDrafts) return route.fulfill({ status: 503, json: { detail: 'Draft sync offline in this fixture' } })
      const id = draftPath[1]
      state.drafts ||= {}
      const saved = state.drafts[id] || { revision: 0, text: '', attachments: [] }
      if (method === 'GET') return route.fulfill({ json: saved })
      const payload = route.request().postDataJSON()
      if (saved.mutation_id === payload.mutation_id) return route.fulfill({ json: saved })
      if (saved.revision !== payload.revision) return route.fulfill({ status: 409, json: { detail: 'Conflict' } })
      state.drafts[id] = { ...payload, revision: saved.revision + 1, attachments: payload.attachment_ids.map(id => state.uploads.find(item => item.image.id === id).image) }
      return route.fulfill({ json: state.drafts[id] })
    }
    const changesPath = path.match(/^\/api\/chats\/([^/]+)\/project-changes$/)
    if (changesPath) {
      if (state.changesFailure) return route.fulfill({ status: 503, json: { detail: 'Unavailable' } })
      return route.fulfill({ json: { projects: state.changes?.[changesPath[1]] || [] } })
    }
    const imagePath = path.match(/^\/api\/chats\/([^/]+)\/attachments(?:\/([^/]+))?$/)
    if (imagePath) {
      const [, chatId, id] = imagePath
      if (method === 'POST') {
        if (state.uploadFailure) return route.fulfill({ status: 422, json: { detail: 'Invalid image' } })
        const image = { id: `image-${state.uploads.length}`, name: new URL(route.request().url()).searchParams.get('name'), mime_type: route.request().headers()['content-type'], size: route.request().postDataBuffer().length }
        state.uploads.push({ chatId, image, bytes: route.request().postDataBuffer() })
        return route.fulfill({ json: image })
      }
      const upload = state.uploads.find((item) => item.chatId === chatId && item.image.id === id)
      if (upload) return route.fulfill({ contentType: upload.image.mime_type, body: upload.bytes })
      return route.fulfill({ status: 404, json: { detail: 'Image not found' } })
    }
    const match = path.match(/^\/api\/chats\/([^/]+)(?:\/(stream|messages|stop|queue\/resume|read-state|title\/regenerate))?$/)
    if (match) {
      const [, chatId, action] = match
      if (!action && method === 'DELETE') {
        state.deletes = [...(state.deletes || []), chatId]
        if (state.deleteWait) await state.deleteWait
        if (state.deleteFailure) return route.fulfill({ status: 409, json: { detail: 'Stop the active response before deleting this chat' } })
        delete state.chats[chatId]
        return route.fulfill({ json: { ok: true } })
      }
      if (!state.chats[chatId]) return route.fulfill({ status: 404, json: { detail: 'Chat not found' } })
      const data = refreshReadState(state.chats[chatId])
      if (!action && method === 'PATCH') {
        if (state.settingsWait) await state.settingsWait
        if (state.settingsFailure) return route.fulfill({ status: 503, json: { detail: 'Settings unavailable' } })
        Object.assign(data.chat, route.request().postDataJSON())
        return route.fulfill({ json: data.chat })
      }
      if (action === 'title/regenerate' && method === 'POST') {
        state.titleRequests = (state.titleRequests || 0) + 1
        if (state.titleWait) await state.titleWait
        if (state.titleFailure) return route.fulfill({ status: 502, json: { detail: 'Could not regenerate the title; try again shortly' } })
        data.chat.title = 'Repair chat titles'
        return route.fulfill({ json: data.chat })
      }
      if (action === 'read-state' && method === 'PATCH') {
        if (state.readFailure) return route.fulfill({ status: 503, json: { detail: 'Read status unavailable' } })
        const payload = route.request().postDataJSON()
        if ('unread' in payload) {
          data.chat.marked_unread = payload.unread
          data.chat.read_revision++
          if (!payload.unread) data.chat.last_read_message_id = data.messages.findLast((message) => message.role === 'assistant')?.id || null
        } else if (payload.revision === data.chat.read_revision) {
          if (payload.clear_manual) data.chat.marked_unread = false
          const index = data.messages.findIndex((message) => message.id === payload.message_id)
          const previous = data.messages.findIndex((message) => message.id === data.chat.last_read_message_id)
          if (index > previous) data.chat.last_read_message_id = payload.message_id
        }
        return route.fulfill({ json: refreshReadState(data).chat })
      }
      if (action === 'stop' && method === 'POST') {
        const payload = route.request().postDataJSON()
        state.stops.push({ chatId, ...payload })
        if (state.stopFailure) return route.fulfill({ status: 503, json: { detail: 'Stop could not be delivered' } })
        data.messages.push({ id: 'partial', role: 'assistant', content: data.active_turn.steps[0].text, meta: { interrupted: true, error: 'Stopped by you.' } })
        data.active_turn = null
        data.chat.queue_paused = 1
        return route.fulfill({ json: data })
      }
      if (action === 'queue/resume' && method === 'POST') {
        data.chat.queue_paused = 0
        const message = data.messages.find((item) => item.meta?.queued)
        if (message) {
          message.meta.queued = false
          data.active_turn = { id: message.id, steps: [{ kind: 'text', text: `Working on ${message.content}` }], status: '' }
        }
        return route.fulfill({ json: data })
      }
      if (action === 'stream') {
        if (state.streamStatus) return route.fulfill({ status: state.streamStatus })
        return sse(route, () => state.disconnected || state.chatDisconnected ? null : snapshotFrame(state.chats[chatId] ? refreshReadState(state.chats[chatId]) : { chat: null, messages: [], active_turn: null }))
      }
      if (action === 'messages' && method === 'POST') {
        const payload = route.request().postDataJSON()
        state.attempts.push(payload.message_id)
        state.payloads.push(payload)
        if (state.offline) return route.abort('internetdisconnected')
        if (state.reject) return route.fulfill({ status: 422, json: { detail: 'Message rejected' } })
        let message = data.messages.find((item) => item.id === payload.message_id)
        if (!message) {
          const queued = Boolean(payload.queue && (data.active_turn || data.chat.queue_paused))
          message = { id: payload.message_id, chat_id: chatId, role: 'user', content: payload.text, meta: queued ? { queued: true } : {}, created_at: Date.now() / 1000 }
          if (payload.attachment_ids?.length) message.meta.attachments = payload.attachment_ids.map((id) => state.uploads.find((upload) => upload.image.id === id).image)
          data.messages.push(message)
          if (!queued) data.active_turn = { id: payload.message_id, steps: [{ kind: 'text', text: `Working on ${payload.text}` }], status: '' }
        }
        return route.fulfill({ status: 202, json: { message, turn_id: payload.message_id } })
      }
      return route.fulfill({ json: data })
    }
    return route.fulfill({ json: {} })
  })
}

function initial () {
  return {
    attempts: [], stops: [], uploads: [], payloads: [], offline: false, reject: false,
    chats: Object.fromEntries(['alpha', 'beta'].map((id) => [id, {
      chat: { id, title: id, agent_set: 'default', model: 'test/model', tools: null, created_at: Date.now() / 1000, updated_at: Date.now() / 1000, read_revision: 0, marked_unread: false, last_read_message_id: null },
      messages: [], active_turn: null
    }]))
  }
}

async function filteredChats (context, preferences = {}) {
  const state = initial()
  state.chats.alpha.chat.updated_at -= 7200
  await mockChats(context, state)
  await context.addInitScript(({ key, preferences }) => {
    localStorage.setItem(key, JSON.stringify({ chatActiveMinutes: 60, ...preferences }))
  }, { key: PREFERENCES_KEY, preferences })
  return state
}

test('chat command picker supports keyboard selection, dismissal and an explicit send', async ({ page, context }) => {
  const state = initial()
  state.chats.alpha.chat.package_commands = [
    { name: 'freehand', description: 'Show context status' },
    { name: 'llama', description: 'Manage llama.cpp router models' },
    { name: 'mcp', description: 'Manage MCP servers' }
  ]
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  const draft = page.getByRole('textbox', { name: 'Message', exact: true })
  const commands = page.getByRole('listbox', { name: 'Chat commands' })
  await draft.fill('/')
  await expect(commands.getByRole('option', { selected: true })).toContainText('/compact')
  await expect(commands.getByText('/llama', { exact: true })).toHaveCount(0)
  await expect(commands.getByText('Show Pi’s MCP status.', { exact: false })).toBeVisible()
  await draft.press('ArrowDown')
  await expect(commands.getByRole('option', { selected: true })).toContainText('/freehand')
  await page.screenshot({ path: '/tmp/denkzeug-chat-commands.png' })
  await draft.press('Tab')
  await expect(draft).toHaveValue('/freehand ')
  await expect(draft).toBeFocused()
  await expect(commands).toHaveCount(0)
  expect(state.payloads).toEqual([])
  await draft.fill('/com')
  await draft.press('Escape')
  await expect(commands).toHaveCount(0)
  await expect(draft).toHaveValue('/com')
  await draft.fill('/comp')
  await draft.press('Enter')
  await expect(draft).toHaveValue('/compact ')
  expect(state.payloads).toEqual([])
  await draft.pressSequentially('Keep the decisions.')
  await draft.press('Enter')
  await expect.poll(() => state.payloads.map(payload => payload.text)).toEqual(['/compact Keep the decisions.'])
})

async function connectionGeometry (page) {
  return page.evaluate(() => Object.fromEntries(['.pane-head', '.thread__body', '.composer'].map(selector => {
    const { x, y, width, height } = document.querySelector(selector).getBoundingClientRect()
    return [selector, { x, y, width, height }]
  })))
}

for (const [width, height] of [[320, 700], [390, 700], [390, 420], [1440, 700]]) test(`mobile reconnection is delayed, consolidated and layout-stable at ${width}×${height}`, async ({ page, context }) => {
  const state = changeFixture()
  state.syncDrafts = true
  state.chats.alpha.messages = Array.from({ length: 30 }, (_, index) => ({ id: `saved-${index}`, role: 'assistant', content: `Saved reply ${index}\n\n${'More conversation. '.repeat(30)}`, meta: {} }))
  await mockChats(context, state)
  await page.setViewportSize({ width, height })
  await page.goto('/chats/alpha')
  await expect(page.locator('.msg--assistant')).toHaveCount(31)
  await expect(page.locator('.project-changes__project')).toHaveCount(2)
  const input = page.getByRole('textbox', { name: 'Message', exact: true })
  await input.fill('My offline draft')
  const geometry = await connectionGeometry(page)
  const status = page.locator('.pane-head .connection-status')
  await expect(status).not.toBeVisible()
  state.disconnected = true
  await page.waitForTimeout(1200)
  await expect(status).not.toBeVisible()
  expect(await connectionGeometry(page)).toEqual(geometry)
  state.disconnected = false
  await page.evaluate(() => window.dispatchEvent(new Event('online')))
  await page.waitForTimeout(500)
  await expect(status).not.toBeVisible()

  state.disconnected = true
  state.changesFailure = true
  state.readFailure = true
  await input.fill('My updated draft')
  await expect(status).toBeVisible({ timeout: 8000 })
  await expect(status).toHaveAccessibleName('Connecting…. Connection details')
  await expect(page.locator('.connection-status:visible')).toHaveCount(1)
  await expect(page.locator('.connection-notice, .thread__notices, .project-changes__notice')).toHaveCount(0)
  expect(await connectionGeometry(page)).toEqual(geometry)
  await expect(input).toBeFocused()
  await expect(input).toHaveValue('My updated draft')
  if (width === 390) await page.screenshot({ path: `/workspace/reconnection-offline-mobile-${height}.png` })
  await page.locator('.thread__body').evaluate(el => { el.scrollTop = 300 })
  const before = await page.locator('#message-saved-1').evaluate(el => el.getBoundingClientRect().top)
  state.chats.alpha.messages.push({ id: 'new-reply', role: 'assistant', content: 'Reply that arrived while offline', meta: {} })
  state.disconnected = false
  state.changesFailure = false
  state.readFailure = false
  await page.evaluate(() => window.dispatchEvent(new Event('online')))
  await expect(status).not.toBeVisible({ timeout: 10000 })
  await expect(page.locator('#message-new-reply')).toHaveCount(1)
  expect(await page.locator('#message-saved-1').evaluate(el => el.getBoundingClientRect().top)).toBeCloseTo(before, 0)
  await expect(input).toBeFocused()
  await expect(page.getByRole('button', { name: 'New messages ↓' })).toBeVisible()
  await page.getByRole('button', { name: 'New messages ↓' }).click()
  await expect(page.getByRole('button', { name: 'New messages ↓' })).toHaveCount(0)
  expect(await page.locator('.thread__body').evaluate(el => el.scrollHeight - el.scrollTop - el.clientHeight)).toBeLessThan(100)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  if (width === 390) await page.screenshot({ path: `/workspace/reconnection-mobile-${height}.png` })
})

test('live-only snapshots do not force a reader to the bottom', async ({ page, context }) => {
  const state = initial()
  state.syncDrafts = true
  state.chats.alpha.active_turn = { id: 'turn', steps: [{ kind: 'text', text: 'Long live response.\n\n'.repeat(100) }] }
  await mockChats(context, state)
  await page.setViewportSize({ width: 390, height: 700 })
  await page.goto('/chats/alpha')
  await expect(page.locator('.msg--assistant')).toContainText('Long live response.')
  await page.locator('.thread__body').evaluate(el => { el.scrollTop = 200 })
  state.chats.alpha.active_turn.steps[0].text += '\n\nAdditional streamed text'
  await expect(page.locator('.msg--assistant')).toContainText('Additional streamed text')
  expect(await page.locator('.thread__body').evaluate(el => el.scrollTop)).toBeCloseTo(200, 0)
})

test('permanent chat-stream failure exposes one header retry and retains the conversation', async ({ page, context }) => {
  const state = initial()
  state.syncDrafts = true
  state.chats.alpha.messages = [{ id: 'saved', role: 'assistant', content: 'Retain this reply', meta: {} }]
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await expect(page.locator('#message-saved')).toBeVisible()
  state.chatDisconnected = true
  state.streamStatus = 403
  const status = page.locator('.pane-head .connection-status')
  await expect(status).toHaveAccessibleName('Live updates paused. Connection details')
  await expect(status).toBeVisible()
  await expect(page.locator('.thread__notices')).toHaveCount(0)
  await status.click()
  await expect(page.getByText('Live connection unavailable (HTTP 403).', { exact: true })).toBeVisible()
  state.chatDisconnected = false
  state.streamStatus = null
  await page.getByRole('button', { name: 'Retry connection', exact: true }).click()
  await expect(status).not.toBeVisible()
  await expect(page.locator('#message-saved')).toBeVisible()
})

test('workspace connection indicator stays in the navigation and disappears quietly after offline recovery', async ({ page, context }) => {
  const state = initial()
  await mockChats(context, state)
  await page.setViewportSize({ width: 320, height: 568 })
  await page.goto('/chats')
  await expect(page.locator('a[href="/chats/alpha"]')).toBeVisible()
  const nav = page.getByRole('navigation', { name: 'Main navigation' })
  const before = await nav.boundingBox()
  await page.evaluate(() => {
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: false })
    window.dispatchEvent(new Event('offline'))
  })
  await expect(nav.getByRole('button', { name: 'Offline. Connection details' })).toBeVisible({ timeout: 6000 })
  expect(await nav.boundingBox()).toEqual(before)
  await nav.getByRole('button', { name: 'Offline. Connection details' }).click()
  await expect(page.getByRole('button', { name: 'Retry connection' })).toBeDisabled()
  await page.evaluate(() => {
    Object.defineProperty(navigator, 'onLine', { configurable: true, value: true })
    window.dispatchEvent(new Event('online'))
  })
  await expect(nav.locator('.connection-status')).not.toBeVisible()
  await expect(page.locator('.q-menu')).toHaveCount(0)
  expect(await nav.boundingBox()).toEqual(before)
})

test('saved chat renders LaTeX without interpreting code, prices, or unsafe commands', async ({ page, context }) => {
  const state = initial()
  const wide = 'a+b+c+d+e+f+g+h+i+j+k+l+m+n+o+p+q+r+s+t+u+v+w+x+y+z'
  const content = [
    String.raw`Inline $x_i^2$ and \(\frac{1}{2}\). Prices: $10 and $20. Escaped: \$x$.`,
    `$$\n${wide}\n$$`,
    String.raw`\[\begin{aligned}x &= 1 \\ y &= 2\end{aligned}\]`,
    '`$inline_code$`\n\n```tex\n$$fenced_code$$\n```',
    String.raw`Invalid: $\notACommand{x}$.`,
    String.raw`Blocked: $\includegraphics{https://example.test/image.png}$ and $\htmlClass{injected}{x}$.`
  ].join('\n\n')
  state.chats.alpha.messages = [{ id: 'answer', role: 'assistant', content, meta: {} }]
  await mockChats(context, state)
  await page.setViewportSize({ width: 390, height: 900 })
  await page.goto('/chats/alpha')
  const body = page.locator('.msg--assistant .bubble__body')
  await expect(body.locator('math annotation').nth(0)).toHaveText('x_i^2')
  await expect(body.locator('math annotation').nth(1)).toHaveText(String.raw`\frac{1}{2}`)
  const displays = body.locator('.math-display')
  await expect(displays).toHaveCount(2)
  await expect(displays.first().locator('math')).toHaveAttribute('display', 'block')
  await expect(displays.last().locator('mtable')).toHaveCount(1)
  await page.evaluate(() => document.fonts.ready.then(() => true))
  expect(await displays.first().evaluate(el => el.scrollWidth > el.clientWidth)).toBe(true)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await expect(body.locator('code')).toHaveText(['$inline_code$', '$$fenced_code$$'])
  await expect(body).toContainText('Prices: $10 and $20. Escaped: $x$.')
  await expect(body).toContainText(String.raw`Invalid: $\notACommand{x}$.`)
  await expect(body.locator('img, .injected, denkzeug-math')).toHaveCount(0)
})

test('streaming LaTeX renders once its closing delimiter arrives', async ({ page, context }) => {
  const state = initial()
  const step = { kind: 'text', text: 'Energy: $E = mc^2' }
  state.chats.alpha.active_turn = { id: 'turn', steps: [step], status: '' }
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  const body = page.locator('.msg--assistant .bubble__body')
  await expect(body).toContainText(step.text)
  await expect(body.locator('math')).toHaveCount(0)
  step.text += '$.'
  await expect(body.locator('math annotation')).toHaveText('E = mc^2')
})

const chatRow = (page, id) => page.locator(`#shell-sidebar a[href="/chats/${id}"]`)
const mainNav = page => page.getByRole('navigation', { name: 'Main navigation' })

async function openRowMenu (page, title = 'alpha') {
  // Wait for the previous popup's exit/focus restoration before another row.
  await expect(page.locator('.q-menu')).toHaveCount(0)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  const button = page.getByRole('button', { name: `Options for ${title}`, exact: true })
  await button.focus()
  await page.keyboard.press('Enter')
  await expect(page.locator('.q-menu')).toBeVisible()
}

for (const width of [390, 1440]) {
  for (const outcome of [
    { aborted: false, label: 'Context compacted · original history retained' },
    { aborted: true, label: 'Context compaction did not complete' },
    { error: 'Compaction failed', label: 'Context compaction did not complete' }
  ]) test(`compaction status is replaced live and after reload at ${width}px (${JSON.stringify(outcome)})`, async ({ page, context }) => {
    const state = initial()
    const data = state.chats.alpha
    data.active_turn = { id: 'turn', steps: [{ kind: 'compaction', state: 'started' }], status: '' }
    await mockChats(context, state)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/alpha')
    const notices = page.locator('.bubble__recovery')
    await expect(notices).toHaveCount(1)
    await expect(notices).toContainText('Compacting context…')

    const { label, ...result } = outcome
    data.active_turn.steps.push({ kind: 'compaction', state: 'completed', tokens_before: 120000, ...result })
    await expect(notices).toHaveCount(1)
    await expect(notices).toContainText(label)
    await expect(page.getByText('Compacting context…', { exact: true })).toHaveCount(0)

    // Persist the original event pair, as existing saved chats do.
    data.messages.push({ id: 'answer', role: 'assistant', content: 'Continued',
      meta: { steps: [...data.active_turn.steps, { kind: 'text', text: 'Continued' }] } })
    data.active_turn = null
    await expect(page.getByText('Continued', { exact: true })).toBeVisible()
    await expect(notices).toHaveCount(1)
    await page.reload()
    await expect(notices).toHaveCount(1)
    await expect(notices).toContainText(label)
    await expect(page.getByText('Compacting context…', { exact: true })).toHaveCount(0)
    await expect(page.getByText('Continued', { exact: true })).toBeVisible()
  })

  test(`chat list and conversation offer the same actions at ${width}px`, async ({ page, context }) => {
    const state = initial()
    state.chats.alpha.messages = [{ id: 'reply', role: 'assistant', content: 'Saved reply', meta: {} }]
    state.chats.alpha.chat.last_read_message_id = 'reply'
    await mockChats(context, state)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/alpha')
    await page.getByRole('button', { name: 'Chat options', exact: true }).click()
    const items = page.locator('.q-menu .pick-menu__item')
    await expect(items).toHaveCount(6)
    const conversationActions = await items.allTextContents()
    await page.keyboard.press('Escape')
    if (width < 900) await page.getByRole('button', { name: 'Back to chats', exact: true }).click()
    await openRowMenu(page)
    await expect(items).toHaveCount(6)
    expect(await items.allTextContents()).toEqual(conversationActions)
    await expect(page.getByRole('button', { name: 'Regenerate title', exact: true })).toBeEnabled()
    await page.keyboard.press('Escape')
    await openRowMenu(page, 'beta')
    await expect(page.getByRole('button', { name: 'Regenerate title', exact: true })).toBeDisabled()
  })
}

test('list rename targets the selected chat without leaving the open conversation', async ({ page, context }) => {
  const state = initial()
  await mockChats(context, state)
  await page.goto('/chats/beta')
  await openRowMenu(page)
  await page.getByRole('button', { name: 'Rename', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('textbox')).toHaveValue('alpha')
  await dialog.getByRole('textbox').fill('Renamed chat')
  await dialog.getByRole('button', { name: 'OK', exact: true }).click()
  await expect(chatRow(page, 'alpha')).toContainText('Renamed chat')
  await expect(page).toHaveURL(/\/chats\/beta$/)
  expect(state.chats.beta.chat.title).toBe('beta')

  await openRowMenu(page, 'Renamed chat')
  await page.getByRole('button', { name: 'Rename', exact: true }).click()
  await dialog.getByRole('textbox').fill('Cancelled')
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
  expect(state.chats.alpha.chat.title).toBe('Renamed chat')

  state.settingsFailure = true
  await openRowMenu(page, 'Renamed chat')
  await page.getByRole('button', { name: 'Rename', exact: true }).click()
  await dialog.getByRole('textbox').fill('Failed rename')
  await dialog.getByRole('button', { name: 'OK', exact: true }).click()
  await expect(page.getByText('Settings unavailable', { exact: true })).toBeVisible()
  await expect(chatRow(page, 'alpha')).toContainText('Renamed chat')
})

test('list title regeneration stays on the list, guards duplicates and reports failures', async ({ page, context }) => {
  const state = initial()
  state.chats.alpha.messages = [{ id: 'question', role: 'user', content: 'Fix title', meta: {} }]
  await mockChats(context, state)
  await page.goto('/chats')
  state.titleWait = new Promise(resolve => { state.releaseTitle = resolve })
  await openRowMenu(page)
  await page.getByRole('button', { name: 'Regenerate title', exact: true }).click()
  await expect.poll(() => state.titleRequests).toBe(1)
  await openRowMenu(page)
  await expect(page.getByRole('button', { name: 'Regenerating title…', exact: true })).toBeDisabled()
  await page.keyboard.press('Escape')
  state.releaseTitle()
  await expect(chatRow(page, 'alpha')).toContainText('Repair chat titles')
  await expect(page).toHaveURL(/\/chats$/)
  expect(state.chats.beta.chat.title).toBe('beta')

  state.titleFailure = true
  await openRowMenu(page, 'Repair chat titles')
  await page.getByRole('button', { name: 'Regenerate title', exact: true }).click()
  await expect(page.getByText('Could not regenerate the title; try again shortly', { exact: true })).toBeVisible()
  await openRowMenu(page, 'Repair chat titles')
  await expect(page.getByRole('button', { name: 'Regenerate title', exact: true })).toBeEnabled()
})

test('list timeout toggle saves only its chat and keeps the saved state on failure', async ({ page, context }) => {
  const state = initial()
  await mockChats(context, state)
  await page.goto('/chats/beta')
  const toggle = page.getByRole('menuitemcheckbox', { name: 'Disable agent timeout' })
  await openRowMenu(page)
  await expect(toggle).toHaveAttribute('aria-checked', 'false')
  await toggle.click()
  await expect.poll(() => state.chats.alpha.chat.timeout_exempt).toBe(true)
  await openRowMenu(page)
  await expect(toggle).toHaveAttribute('aria-checked', 'true')
  await toggle.click()
  await expect.poll(() => state.chats.alpha.chat.timeout_exempt).toBe(false)
  await expect(page).toHaveURL(/\/chats\/beta$/)
  expect(state.chats.beta.chat.timeout_exempt).toBeFalsy()

  state.settingsFailure = true
  await openRowMenu(page)
  await toggle.click()
  await expect(page.getByText('Settings unavailable', { exact: true })).toBeVisible()
  await openRowMenu(page)
  await expect(toggle).toHaveAttribute('aria-checked', 'false')
})

for (const openChat of ['', 'alpha', 'beta']) {
  test(`list deletion confirms its target and preserves unrelated navigation (${openChat || 'list'})`, async ({ page, context }) => {
    const state = initial()
    await mockChats(context, state)
    await page.goto(`/chats${openChat ? `/${openChat}` : ''}`)
    await openRowMenu(page)
    await page.getByRole('button', { name: 'Delete chat', exact: true }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toContainText('Delete “alpha”?')
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
    expect(state.deletes || []).toEqual([])
    await openRowMenu(page)
    await page.getByRole('button', { name: 'Delete chat', exact: true }).click()
    await dialog.getByRole('button', { name: 'OK', exact: true }).click()
    await expect(chatRow(page, 'alpha')).toHaveCount(0)
    await expect(chatRow(page, 'beta')).toBeVisible()
    await expect(page).toHaveURL(openChat === 'beta' ? /\/chats\/beta$/ : /\/chats$/)
    expect(state.deletes).toEqual(['alpha'])
    await expect.poll(() => page.evaluate(async () => (await import('/src/chat-cache.js')).chatCache.get('alpha'))).toBeNull()
  })
}

test('failed list deletion reports the server error and leaves the conversation intact', async ({ page, context }) => {
  const state = initial()
  state.deleteFailure = true
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await openRowMenu(page)
  await page.getByRole('button', { name: 'Delete chat', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'OK', exact: true }).click()
  await expect(page.getByText('Stop the active response before deleting this chat', { exact: true })).toBeVisible()
  await expect(chatRow(page, 'alpha')).toBeVisible()
  await expect(page).toHaveURL(/\/chats\/alpha$/)
})

test('list deletion does not redirect a chat opened while deletion was pending', async ({ page, context }) => {
  const state = initial()
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  state.deleteWait = new Promise(resolve => { state.releaseDelete = resolve })
  await openRowMenu(page)
  await page.getByRole('button', { name: 'Delete chat', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'OK', exact: true }).click()
  await expect.poll(() => state.deletes).toEqual(['alpha'])
  await chatRow(page, 'beta').click()
  state.releaseDelete()
  await expect(chatRow(page, 'alpha')).toHaveCount(0)
  await expect(page).toHaveURL(/\/chats\/beta$/)
})

test('agent timeout exemption is saved only for the selected chat and can be restored', async ({ page, context }) => {
  const state = initial()
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  const toggle = page.getByRole('menuitemcheckbox', { name: 'Disable agent timeout' })
  await expect(toggle).toHaveAttribute('aria-checked', 'false')
  await toggle.click()
  await page.locator('.chat-heading__trigger').click()
  await expect(page.getByRole('dialog', { name: 'Chat details' })).toContainText('No agent timeout')
  await page.getByRole('button', { name: 'Close chat details' }).click()
  expect(state.chats.alpha.chat.timeout_exempt).toBe(true)
  expect(state.chats.beta.chat.timeout_exempt).toBeFalsy()

  await page.reload()
  await page.locator('.chat-heading__trigger').click()
  await expect(page.getByRole('dialog', { name: 'Chat details' })).toContainText('No agent timeout')
  await page.getByRole('button', { name: 'Close chat details' }).click()
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await expect(toggle).toHaveAttribute('aria-checked', 'true')
  await toggle.click()
  await page.locator('.chat-heading__trigger').click()
  await expect(page.getByRole('dialog', { name: 'Chat details' })).not.toContainText('No agent timeout')
  await page.getByRole('button', { name: 'Close chat details' }).click()
  expect(state.chats.alpha.chat.timeout_exempt).toBe(false)
})

test('agent timeout exemption reports failed saves without showing it as enabled', async ({ page, context }) => {
  const state = initial()
  state.settingsFailure = true
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await page.getByRole('menuitemcheckbox', { name: 'Disable agent timeout' }).click()
  await expect(page.getByText('Settings unavailable', { exact: true })).toBeVisible()
  await page.locator('.chat-heading__trigger').click()
  await expect(page.getByRole('dialog', { name: 'Chat details' })).not.toContainText('No agent timeout')
  await page.getByRole('button', { name: 'Close chat details' }).click()
  expect(state.chats.alpha.chat.timeout_exempt).toBeFalsy()
})

test('opening an old unread chat keeps it in the grouped list without affecting search results', async ({ page, context }) => {
  const state = await filteredChats(context, { chatGroupBy: 'project' })
  const timestamp = state.chats.alpha.chat.updated_at
  state.chats.alpha.messages = [{ id: 'reply', role: 'assistant', content: 'Please read this old reply', meta: {} }]
  await page.clock.install()
  await page.goto('/chats')
  const alpha = chatRow(page, 'alpha')
  await expect(alpha).toHaveAccessibleDescription('Inactive · Unread messages')
  await alpha.click()
  await expect.poll(() => state.chats.alpha.chat.unread).toBe(false)
  await expect(alpha).toHaveAccessibleDescription('Inactive')
  await page.clock.fastForward(300_000)
  await expect(alpha).toBeVisible()
  await expect(alpha).toHaveClass(/row-item--active/)
  await expect(page.locator('.side__group-count')).toHaveText('2 chats')
  await expect(page.getByRole('button', { name: 'Show 1 older', exact: true })).toHaveCount(0)
  const search = await searchWorkspace(page, 'chats', 'beta')
  await expect(workspaceSearch(page).getByRole('option', { name: /alpha/i })).toHaveCount(0)
  await search.press('Escape')
  await expect(alpha).toBeVisible()
  expect(state.chats.alpha.chat.updated_at).toBe(timestamp)
})

test('leaving a chat retains it for a minute and returning restarts the grace period', async ({ page, context }) => {
  await filteredChats(context)
  await page.clock.install()
  await page.goto('/chats/alpha')
  const alpha = chatRow(page, 'alpha')
  await expect(alpha).toBeVisible()
  await chatRow(page, 'beta').click()
  await page.clock.fastForward(50_000)
  await expect(alpha).toBeVisible()
  await alpha.click()
  await chatRow(page, 'beta').click()
  await page.clock.fastForward(15_000) // Past the first, cancelled expiry.
  await expect(alpha).toBeVisible()
  await page.clock.fastForward(46_000)
  await expect(alpha).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Show 1 older', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Show 1 older', exact: true }).click()
  await expect(alpha).toBeVisible()
})

for (const width of [1440, 390]) {
  test(`leaving a chat for the list retains it until grace expires at ${width}px`, async ({ page, context }) => {
    await filteredChats(context)
    await page.setViewportSize({ width, height: 900 })
    await page.clock.install()
    await page.goto('/chats/alpha')
    await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toBeVisible()
    if (width < 900) await page.getByRole('button', { name: 'Back to chats', exact: true }).click()
    else await mainNav(page).getByRole('link', { name: 'Chats', exact: true }).click()
    await expect(page).toHaveURL(/\/chats$/)
    await expect(chatRow(page, 'alpha')).toBeVisible()
    await page.clock.fastForward(61_000)
    await expect(chatRow(page, 'alpha')).toHaveCount(0)
  })
}

test('grace survives a sidebar unmount in Settings, but is not restarted on return', async ({ page, context }) => {
  await filteredChats(context)
  await page.clock.install()
  await page.goto('/chats/alpha')
  await expect(chatRow(page, 'alpha')).toBeVisible()
  await mainNav(page).getByRole('link', { name: 'Settings', exact: true }).click()
  await expect(page.locator('#shell-sidebar')).toHaveCount(0)
  await page.clock.fastForward(40_000)
  await mainNav(page).getByRole('link', { name: 'Chats', exact: true }).click()
  await expect(chatRow(page, 'alpha')).toBeVisible()
  await page.clock.fastForward(21_000)
  await expect(chatRow(page, 'alpha')).toHaveCount(0)
})

for (const resume of ['visibilitychange', 'focus', 'pageshow', 'navigation']) {
  test(`expired grace is cleared on ${resume} before throttled timers resume`, async ({ page, context }) => {
    await filteredChats(context)
    await page.clock.install()
    await page.goto('/chats/alpha')
    await expect(chatRow(page, 'alpha')).toBeVisible()
    await mainNav(page).getByRole('link', { name: 'Chats', exact: true }).click()
    await expect(page).toHaveURL(/\/chats$/)
    await expect(chatRow(page, 'alpha')).toBeVisible()
    const now = await page.evaluate(() => Date.now())
    await page.clock.setSystemTime(now + 61_000)
    if (resume === 'navigation') {
      await mainNav(page).getByRole('link', { name: 'Workflows', exact: true }).click()
      await expect(page.locator('.side__title')).toHaveText('Workflows')
      await mainNav(page).getByRole('link', { name: 'Chats', exact: true }).click()
    } else {
      await page.evaluate(event => (event === 'visibilitychange' ? document : window).dispatchEvent(new Event(event)), resume)
    }
    await expect(chatRow(page, 'alpha')).toHaveCount(0)
  })
}

for (const preferences of [{ chatKeepSelectedVisible: false }, { chatSelectionGraceSeconds: 0 }]) {
  test(`chat retention respects ${JSON.stringify(preferences)}`, async ({ page, context }) => {
    await filteredChats(context, preferences)
    await page.goto('/chats/alpha')
    await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toBeVisible()
    if (preferences.chatKeepSelectedVisible === false) await expect(chatRow(page, 'alpha')).toHaveCount(0)
    else await expect(chatRow(page, 'alpha')).toBeVisible()
    await chatRow(page, 'beta').click()
    await expect(chatRow(page, 'alpha')).toHaveCount(0)
  })
}

test('regenerate title updates the header and sidebar and prevents duplicate requests', async ({ page, context }) => {
  const state = initial()
  state.chats.alpha.messages = [{ id: 'question', role: 'user', content: 'Please fix the chat title' }]
  let finish
  state.titleWait = new Promise((resolve) => { finish = resolve })
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await page.getByRole('button', { name: 'Regenerate title', exact: true }).click()
  await expect.poll(() => state.titleRequests).toBe(1)
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Regenerating title…', exact: true })).toBeDisabled()
  finish()
  await expect(page.locator('.pane-head__title')).toHaveText('Repair chat titles')
  await expect(page.locator('.row-item__title').filter({ hasText: 'Repair chat titles' })).toBeVisible()
  expect(state.titleRequests).toBe(1)
})

test('regeneration errors preserve the title and allow retry', async ({ page, context }) => {
  const state = initial()
  state.titleFailure = true
  state.chats.alpha.messages = [{ id: 'question', role: 'user', content: 'Fix this title' }]
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await page.getByRole('button', { name: 'Regenerate title', exact: true }).click()
  await expect(page.getByText('Could not regenerate the title; try again shortly')).toBeVisible()
  await expect(page.locator('.pane-head__title')).toHaveText('alpha')
  state.titleFailure = false
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await page.getByRole('button', { name: 'Regenerate title', exact: true }).click()
  await expect(page.locator('.pane-head__title')).toHaveText('Repair chat titles')
})

test('empty chats cannot regenerate a title', async ({ page, context }) => {
  await mockChats(context, initial())
  await page.goto('/chats/alpha')
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Regenerate title', exact: true })).toBeDisabled()
})

test('late regeneration does not change a different chat after navigation', async ({ page, context }) => {
  const state = initial()
  state.chats.alpha.messages = [{ id: 'question', role: 'user', content: 'Fix title' }]
  let finish
  state.titleWait = new Promise((resolve) => { finish = resolve })
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await page.getByRole('button', { name: 'Regenerate title', exact: true }).click()
  await expect.poll(() => state.titleRequests).toBe(1)
  await page.locator('.row-item__title').filter({ hasText: /^beta$/ }).click()
  await expect(page.locator('.pane-head__title')).toHaveText('beta')
  finish()
  await expect.poll(() => state.chats.alpha.chat.title).toBe('Repair chat titles')
  await expect(page.locator('.pane-head__title')).toHaveText('beta')
})

test('send preserves mouse focus without sending on a canceled gesture, and keeps keyboard activation', async ({ page, context }) => {
  const state = initial()
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  const input = page.getByRole('textbox', { name: 'Message', exact: true })
  const send = page.getByRole('button', { name: 'Send message', exact: true })
  await expect(send).toBeDisabled()
  await input.fill('Keep this draft until activation')
  await expect(send).toBeEnabled()
  const bounds = await send.boundingBox()
  await page.mouse.move(bounds.x + bounds.width / 2, bounds.y + bounds.height / 2)
  await page.mouse.down()
  await expect(input).toBeFocused()
  expect(state.payloads).toHaveLength(0)
  await page.mouse.move(0, 0)
  await page.mouse.up()
  await expect(input).toHaveValue('Keep this draft until activation')
  expect(state.payloads).toHaveLength(0)
  await send.click()
  await expect.poll(() => state.payloads.length).toBe(1)

  for (const key of ['Enter', 'Space']) {
    await input.fill(`Activate with ${key}`)
    const queue = page.getByRole('button', { name: 'Queue message', exact: true })
    await queue.focus()
    await queue.press(key)
    await expect(input).toHaveValue('')
    await expect.poll(() => state.payloads.at(-1)?.text).toBe(`Activate with ${key}`)
  }
  expect(state.payloads).toHaveLength(3)
})

test.describe('mobile composer activation', () => {
  test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 800 } })

  for (const running of [false, true]) {
    test(`one tap ${running ? 'queues' : 'sends'} without blurring the draft before activation`, async ({ page, context }) => {
      const state = initial()
      if (running) state.chats.alpha.active_turn = { id: 'working', steps: [] }
      await mockChats(context, state)
      await page.goto('/chats/alpha')
      const input = page.getByRole('textbox', { name: 'Message', exact: true })
      await input.fill('Send on the first tap')
      const action = page.getByRole('button', { name: running ? 'Queue message' : 'Send message', exact: true })
      await expect(action).toBeEnabled()
      // A WebView can dismiss the IME when the native editor selection is
      // emptied, even while activeElement remains the textarea. Model the
      // resulting layout shift: focus-at-click alone did not catch this race.
      await page.evaluate(() => {
        document.documentElement.style.setProperty('--keyboard-inset', '320px')
        window.editorSelectionClears = []
        const selection = window.getSelection()
        for (const method of ['empty', 'removeAllRanges']) {
          if (!selection[method]) continue
          const original = selection[method].bind(selection)
          selection[method] = () => {
            if (document.activeElement?.matches('.composer__input')) {
              window.editorSelectionClears.push(method)
              document.documentElement.style.setProperty('--keyboard-inset', '0px')
            }
            return original()
          }
        }
      })
      await action.evaluate(button => {
        button.addEventListener('click', () => {
          window.draftFocusedAtActivation = document.activeElement === document.querySelector('.composer__input')
        }, { capture: true, once: true })
      })
      await action.tap()
      expect(await page.evaluate(() => window.editorSelectionClears)).toEqual([])
      await expect.poll(() => state.payloads.length).toBe(1)
      expect(state.payloads[0].text).toBe('Send on the first tap')
      expect(await page.evaluate(() => window.draftFocusedAtActivation)).toBe(true)
      await expect(input).toHaveValue('')
      await expect(input).toBeFocused()
      expect(state.attempts).toHaveLength(1)
      if (running) expect(state.chats.alpha.messages[0].meta.queued).toBe(true)
    })
  }

  test('message preparation keeps the editor focused without changing the pending draft', async ({ page, context }) => {
    const state = initial()
    let releaseSettings
    state.settingsWait = new Promise(resolve => { releaseSettings = resolve })
    await mockChats(context, state)
    await page.goto('/chats/alpha')
    await page.getByRole('button', { name: 'Chat options', exact: true }).click()
    await page.getByRole('menuitemcheckbox', { name: 'Disable agent timeout' }).click()
    // Isolate message preparation from Quasar's delayed menu refocus.
    await expect(page.locator('.q-menu')).toHaveCount(0)
    await expect(page.getByRole('button', { name: 'Chat options', exact: true })).toBeFocused()
    const input = page.getByRole('textbox', { name: 'Message', exact: true })
    await input.fill('Send these notes')
    await input.evaluate(el => {
      window.editorBlurs = 0
      el.addEventListener('blur', () => { window.editorBlurs++ })
    })
    // Enter isolates preparation from the button's touch/tooltip handling.
    await input.press('Enter')
    try {
      await expect(page.getByRole('button', { name: 'Send message', exact: true })).toBeDisabled()
      await expect(input).toBeFocused()
      expect(await input.evaluate(el => el.disabled || el.readOnly)).toBe(false)
      await page.keyboard.type('not part of this message')
      await expect(input).toHaveValue('Send these notes')
      // Some IMEs/autofill emit a non-cancelable input without beforeinput.
      await input.evaluate(el => {
        el.value = 'unexpected native edit'
        el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertCompositionText', isComposing: true }))
      })
      await expect(input).toHaveValue('Send these notes')
      expect(state.payloads).toHaveLength(0)
    } finally {
      releaseSettings()
    }
    await expect.poll(() => state.payloads.length).toBe(1)
    expect(state.payloads[0].text).toBe('Send these notes')
    await expect(input).toHaveValue('')
    await expect(input).toBeFocused()
    expect(await page.evaluate(() => window.editorBlurs)).toBe(0)
    await input.fill('Next message')
    await expect(page.locator('.composer__send')).toBeEnabled()
  })
})

function changeFixture () {
  const state = initial()
  state.chats.alpha.chat.project_ids = ['project-a', 'project-b', 'clean']
  state.chats.alpha.active_turn = { id: 'working', steps: [] }
  state.changes = { alpha: [
    { id: 'project-a', full_name: 'StromFLIX/nautionette', additions: 182, deletions: 22, file_count: 3, scope: 'conversation', files: [
      { path: 'services/frontend/src/components/ProjectChanges.vue', status: 'added', additions: 180, deletions: 0 },
      { path: 'services/backend/nautionette_backend/routers/chats.py', status: 'modified', additions: 2, deletions: 22 },
      { path: 'images/preview.png', status: 'untracked', additions: null, deletions: null, binary: true }
    ] },
    { id: 'project-b', full_name: 'StromFLIX/website', additions: 0, deletions: 8, file_count: 1, files: [
      { path: 'src/old.css', status: 'deleted', additions: 0, deletions: 8 }
    ] },
    { id: 'clean', full_name: 'StromFLIX/clean', additions: 0, deletions: 0, file_count: 0, files: [] }
  ] }
  return state
}

for (const width of [1440, 320]) {
  test(`project changes expand independently with relative paths and live counts at ${width}px`, async ({ page, context }) => {
    const state = changeFixture()
    await mockChats(context, state)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/alpha')
    const bar = page.getByRole('region', { name: 'Project changes', exact: true })
    const projects = bar.locator('.project-changes__project')
    const summary = projects.first().locator(':scope > summary')
    const tree = projects.first().getByRole('list', { name: 'Changed files in StromFLIX/nautionette', exact: true })
    const secondTree = projects.nth(1).getByRole('list', { name: 'Changed files in StromFLIX/website', exact: true })
    await expect(projects).toHaveCount(2)
    await expect(summary).toContainText('+182')
    await expect(summary).toContainText('−22')
    await expect(summary).toContainText('3 files')
    await expect(tree).not.toBeVisible()
    await summary.focus()
    await page.keyboard.press('Enter')
    await expect(tree).toBeVisible()
    const frontendFile = tree.locator('[title="services/frontend/src/components/ProjectChanges.vue"]')
    await expect(frontendFile).toHaveText('ProjectChanges.vue')
    await expect(frontendFile).toBeVisible()
    await expect(projects.first()).toContainText('Binary')
    await expect(secondTree).not.toBeVisible()
    await projects.nth(1).locator(':scope > summary').click()
    await expect(secondTree).toBeVisible()
    const frontendFolder = tree.locator('summary[aria-label="Folder services/frontend"]')
    await frontendFolder.focus()
    await page.keyboard.press('Enter')
    await expect(frontendFile).not.toBeVisible()
    await expect(tree.locator('[title="services/backend/nautionette_backend/routers/chats.py"]')).toBeVisible()
    state.changes.alpha[0].additions = 200
    state.changes.alpha[0].files[0].additions = 198
    await expect(summary).toContainText('+200', { timeout: 10000 })
    await expect(tree).toBeVisible()
    await expect(frontendFile).not.toBeVisible() // polling preserves collapsed directories
    await frontendFolder.focus()
    await page.keyboard.press('Space')
    await expect(frontendFile).toBeVisible()
    await expect(tree).toContainText('+198')
    const bounds = await bar.boundingBox()
    const composer = await page.locator('.composer').boundingBox()
    expect(bounds.y + bounds.height).toBeLessThanOrEqual(composer.y)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
    await page.screenshot({ path: `test-results/project-changes-${width}.png`, fullPage: true })
    await summary.focus()
    await page.keyboard.press('Space')
    await expect(tree).not.toBeVisible()
  })
}

for (const width of [1440, 768, 480, 320]) {
  test(`project changes match the composer width when collapsed and expanded at ${width}px`, async ({ page, context }) => {
    const state = changeFixture()
    state.chats.alpha.chat.project_ids = ['project-a']
    await mockChats(context, state)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/alpha')
    const bar = page.getByRole('region', { name: 'Project changes', exact: true })
    await expect(bar).toBeVisible()
    for (const expanded of [false, true, false]) {
      await bar.locator('details').first().evaluate((element, open) => { element.open = open }, expanded)
      const bounds = await bar.boundingBox()
      const composer = await page.locator('.composer').boundingBox()
      expect(bounds.x).toBeCloseTo(composer.x, 0)
      expect(bounds.width).toBeCloseTo(composer.width, 0)
      expect(bounds.y + bounds.height).toBeLessThanOrEqual(composer.y)
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    }
  })
}

test('project changes clear after push and refresh when an idle window regains focus', async ({ page, context }) => {
  const state = changeFixture()
  state.chats.alpha.active_turn = null
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  const bar = page.locator('.project-changes')
  await expect(bar).toBeVisible()
  state.changes.alpha = state.changes.alpha.map((project) => ({ ...project, files: [], file_count: 0, additions: 0, deletions: 0 }))
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(bar).not.toBeVisible()
  state.changes.alpha[0] = changeFixture().changes.alpha[0]
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(bar.locator('.project-changes__project')).toHaveCount(1)
})

test('project changes retain stale counts on failure, recover, and clear on navigation', async ({ page, context }) => {
  const state = changeFixture()
  await mockChats(context, state)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto('/chats/alpha')
  const bar = page.locator('.project-changes')
  await expect(bar.locator('.project-changes__project')).toHaveCount(2)
  state.changesFailure = true
  await expect(bar.locator('summary').first()).toHaveAttribute('title', /Showing last known counts/, { timeout: 10000 })
  await expect(bar.locator('.project-changes__notice')).toHaveCount(0)
  await expect(bar.locator('.project-changes__project')).toHaveCount(2)
  state.changesFailure = false
  state.changes.alpha = []
  await expect(bar).not.toBeVisible({ timeout: 10000 })
  state.changes.alpha = [{ id: 'project-a', full_name: 'StromFLIX/nautionette', error: 'Changes unavailable; retry shortly' }]
  await expect(bar).toContainText('Unavailable', { timeout: 10000 })
  await page.goto('/chats/beta')
  await expect(page.locator('.composer')).toBeVisible()
  await expect(bar).not.toBeVisible()
})

for (const width of [1440, 320]) {
  test(`chat list distinguishes unread replies and progress at ${width}px`, async ({ page, context }) => {
    const state = initial()
    state.chats.alpha.active_turn = { id: 'active', steps: [] }
    state.chats.beta.messages = [{ id: 'reply', role: 'assistant', content: 'Please review this', meta: {} }]
    await mockChats(context, state)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats')
    const alpha = page.locator('a[href="/chats/alpha"]')
    const beta = page.locator('a[href="/chats/beta"]')
    await expect(alpha.locator('.avatar, .row-item__sub, .row-item__activity')).toHaveCount(0)
    await expect(alpha).not.toContainText('In progress')
    await expect(alpha).toHaveClass(/row-item--running/)
    const indicator = alpha.locator('..').getByRole('img', { name: 'Active', exact: true })
    const idle = beta.locator('..').locator('.chat-status')
    await expect(indicator.locator('rect')).toHaveAttribute('width', '18')
    await expect(indicator.locator('circle, path')).toHaveCount(0)
    await expect(indicator).toHaveCSS('animation-name', 'chat-status-pulse')
    await expect(indicator).toHaveCSS('animation-duration', '1.8s')
    await expect(indicator).not.toHaveCSS('fill', 'none')
    const fill = await indicator.evaluate((el) => getComputedStyle(el).fill)
    await expect.poll(() => indicator.evaluate((el) => getComputedStyle(el).fill)).not.toBe(fill)
    const rem = await indicator.evaluate(() => parseFloat(getComputedStyle(document.documentElement).fontSize))
    expect((await indicator.boundingBox()).width).toBeLessThanOrEqual(rem)
    await expect(idle).toHaveCSS('animation-name', 'none')
    await expect(idle).not.toHaveCSS('fill', 'none')
    await expect(idle).toHaveCSS('stroke', 'none')
    expect(await indicator.evaluate(el => getComputedStyle(el).color)).not.toBe(await idle.evaluate(el => getComputedStyle(el).color))
    await expect(alpha).toHaveCSS('box-shadow', 'none')
    await expect(alpha).toHaveCSS('border-left-width', '0px')
    await expect(beta).not.toHaveClass(/row-item--running/)
    await expect(beta).toHaveAccessibleDescription('Inactive · Unread messages')
    await beta.click({ button: 'right' })
    await page.getByRole('button', { name: 'Mark as read', exact: true }).click()
    await expect(beta).toHaveAccessibleDescription('Inactive')
    await expect(idle).toHaveAttribute('aria-label', 'Inactive')
    await alpha.click({ button: 'right' })
    await page.getByRole('button', { name: 'Mark as unread', exact: true }).click()
    await expect(alpha).toHaveAccessibleDescription('Active · Unread messages')
    await page.reload()
    await expect(alpha).toHaveAccessibleDescription('Active · Unread messages')
    await page.screenshot({ path: `/tmp/nautionette-chat-states-${width}.png` })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await alpha.click()
    await expect.poll(() => state.chats.alpha.chat.unread).toBe(false)
  })

  test(`composer light follows progress and respects reduced motion at ${width}px`, async ({ page, context }) => {
    const state = initial()
    state.chats.alpha.active_turn = { id: 'active', steps: [{ kind: 'text', text: 'Working' }] }
    await mockChats(context, state)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/alpha')
    const composer = page.locator('.composer')
    await expect(composer).toHaveClass(/composer--running/)
    const light = () => composer.evaluate((el) => {
      const style = getComputedStyle(el, '::before')
      return { animation: style.animationName, angle: style.getPropertyValue('--composer-orbit-angle'), pointerEvents: style.pointerEvents }
    })
    expect((await light()).animation).toContain('composer-light-orbit')
    expect((await light()).pointerEvents).toBe('none')
    const angle = (await light()).angle
    await expect.poll(async () => (await light()).angle).not.toBe(angle)
    await page.locator('textarea').fill('Still editable')
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await expect.poll(async () => (await light()).animation).toBe('none')
    const square = page.locator('a[href="/chats/alpha"]').locator('..').locator('.chat-status')
    await expect(square).toHaveCSS('animation-name', 'none')
    await expect(square).not.toHaveCSS('fill', 'none')
    await page.locator('textarea').fill('')
    await page.getByRole('button', { name: 'Stop response' }).click()
    await expect(composer).not.toHaveClass(/composer--running/)
    // The sidebar is intentionally hidden from the accessibility tree on mobile.
    await expect(square).toHaveAttribute('aria-label', 'Inactive')
    await expect(square).not.toHaveCSS('fill', 'none')
    await expect(square).toHaveCSS('stroke', 'none')
    expect(await composer.evaluate((el) => getComputedStyle(el, '::before').content)).toBe('none')
  })

  test(`running chats share one button for stop and queue at ${width}px`, async ({ page, context }) => {
    const state = initial()
    state.chats.alpha.active_turn = { id: 'active', steps: [{ kind: 'text', text: 'Running command' }] }
    await mockChats(context, state)
    await page.setViewportSize({ width, height: width === 320 ? 568 : 1000 })
    await page.goto('/chats/alpha')
    const action = page.locator('.composer__send, .composer__stop')
    await expect(action).toHaveCount(1)
    await expect(action).toHaveAccessibleName('Stop response')
    await expect(action).toBeEnabled()
    const stop = await action.boundingBox()
    await page.locator('textarea').fill('x')
    await expect(action).toHaveAccessibleName('Queue message')
    await expect(action).toBeEnabled()
    await expect(page.getByRole('button', { name: 'Stop response' })).toHaveCount(0)
    const queue = await action.boundingBox()
    expect(queue.x).toBeCloseTo(stop.x)
    expect(queue.width).toBe(stop.width)
    await page.locator('textarea').fill('   ')
    await expect(action).toHaveAccessibleName('Stop response')
    await page.locator('textarea').press('Enter')
    expect(state.stops).toEqual([]) // The send shortcut must never stop a response.
    expect(state.payloads).toEqual([])
    await page.locator('textarea').fill('')
    await expect(action).toHaveAccessibleName('Stop response')
    await page.locator('textarea').fill('Use the smaller implementation')
    await page.getByRole('button', { name: 'Queue message', exact: true }).click()
    await expect(page.getByRole('region', { name: 'Queued messages' })).toContainText('Use the smaller implementation')
    await expect(page.locator('.msg--assistant')).toContainText('Running command')
    await expect(page.locator('textarea')).toHaveValue('')
    await expect(action).toHaveAccessibleName('Stop response')
    expect(state.payloads[0].queue).toBe(true)
    expect(state.stops).toEqual([])
    await page.reload()
    await expect(page.getByRole('region', { name: 'Queued messages' })).toContainText('Use the smaller implementation')
    await expect(action).toHaveCount(1)
    await expect(action).toHaveAccessibleName('Stop response')
    await expect(page.getByRole('button', { name: 'Queue message', exact: true })).toHaveCount(0)
    await page.screenshot({ path: `/tmp/nautionette-chat-queue-${width}.png` })
    state.stopFailure = true
    await page.getByRole('button', { name: 'Stop response' }).click()
    await expect(page.getByRole('alert')).toContainText('Stop could not be delivered')
    state.stopFailure = false
    await page.getByRole('button', { name: 'Stop response' }).click()
    await expect(page.getByRole('region', { name: 'Queued messages' })).toContainText('Queue paused')
    await expect(page.getByRole('button', { name: 'Stop response' })).toHaveCount(0)
    await expect(action).toHaveAccessibleName('Send message')
    await expect(action).toBeDisabled()
    expect(state.stops).toEqual([{ chatId: 'alpha', turn_id: 'active' }, { chatId: 'alpha', turn_id: 'active' }])
    await page.getByRole('button', { name: 'Resume queued messages' }).click()
    await expect(page.locator('.thread__body')).toContainText('Working on Use the smaller implementation')
    await expect(page.getByRole('region', { name: 'Queued messages' })).toHaveCount(0)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  })
}

test('web and mobile attach to the same live answer and switch between concurrent chats', async ({ browser }) => {
  const state = initial()
  const web = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
  const mobile = await browser.newContext({ viewport: { width: 320, height: 568 } })
  try {
    await mockChats(web, state)
    await mockChats(mobile, state)
    const desktop = await web.newPage()
    const android = await mobile.newPage()
    const errors = []
    desktop.on('pageerror', (error) => errors.push(error.message))
    android.on('pageerror', (error) => errors.push(error.message))
    await desktop.goto('/chats/alpha')
    await desktop.locator('textarea').fill('release notes')
    await desktop.locator('.composer__send').click()
    await expect(desktop.locator('.msg--assistant')).toContainText('Working on release notes')
    await android.goto('/chats/alpha')
    await expect(android.locator('.msg--user')).toContainText('release notes')
    await expect(android.locator('.msg--assistant')).toContainText('Working on release notes')
    await desktop.goto('/chats/beta')
    await desktop.locator('textarea').fill('another task')
    await desktop.locator('.composer__send').click()
    await expect(desktop.locator('.msg--assistant')).toContainText('Working on another task')
    state.chats.alpha.active_turn.steps[0].text = 'Still working while beta runs'
    await expect(android.locator('.msg--assistant')).toContainText('Still working while beta runs')
    state.chats.alpha.messages.push({ id: 'answer-alpha', role: 'assistant', content: 'Finished alpha', meta: {}, created_at: Date.now() / 1000 })
    state.chats.alpha.active_turn = null
    await expect(android.locator('.msg--assistant')).toContainText('Finished alpha')
    await expect(android.locator('textarea')).toBeEnabled()
    await android.reload()
    await expect(android.locator('.msg--assistant')).toContainText('Finished alpha')
    await desktop.screenshot({ path: '/tmp/nautionette-chat-desktop.png' })
    await android.screenshot({ path: '/tmp/nautionette-chat-mobile.png' })
    expect(await android.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(errors).toEqual([])
  } finally {
    await web.close()
    await mobile.close()
  }
})

test('cached chats survive offline navigation and reload while replies queue behind stale turns', async ({ page, context }) => {
  const state = initial()
  state.chats.alpha.messages = [{ id: 'alpha-answer', role: 'assistant', content: 'Saved alpha answer', meta: {} }]
  state.chats.alpha.active_turn = { id: 'active-alpha', steps: [{ kind: 'text', text: 'Last known progress' }] }
  state.chats.beta.messages = [{ id: 'beta-answer', role: 'assistant', content: 'Saved beta answer', meta: {} }]
  await mockChats(context, state)
  await page.setViewportSize({ width: 320, height: 568 })
  await page.goto('/chats/alpha')
  await expect(page.locator('.thread__body')).toContainText('Saved alpha answer')
  await expect(page.locator('.thread__body')).toContainText('Last known progress')
  await page.goto('/chats/beta')
  await expect(page.locator('.thread__body')).toContainText('Saved beta answer')
  await expect.poll(() => page.evaluate(async () => {
    const { chatCache } = await import('/src/chat-cache.js')
    return Boolean(await chatCache.get('alpha')) && Boolean(await chatCache.get('beta'))
  })).toBe(true)
  state.disconnected = true
  await page.reload()
  await expect(page.locator('.thread__body')).toContainText('Saved beta answer')
  await page.locator('.pane-head__back').click()
  await page.locator('a[href="/chats/alpha"]').click()
  await expect(page.locator('.thread__body')).toContainText('Saved alpha answer')
  await expect(page.locator('.thread__body')).toContainText('Last known progress')
  await page.locator('textarea').fill('Continue after reconnect')
  await page.locator('.composer__send').click()
  await expect(page.locator('.msg__delivery')).toContainText('Sending')
  await page.reload()
  await expect(page.locator('.thread__body')).toContainText('Saved alpha answer')
  await expect(page.locator('.msg--user')).toContainText('Continue after reconnect')
  await page.screenshot({ path: '/tmp/nautionette-offline-chat-mobile.png' })
  state.chats.alpha.active_turn = null
  state.disconnected = false
  await page.evaluate(() => window.dispatchEvent(new Event('online')))
  await expect(page.locator('.thread__body')).toContainText('Working on Continue after reconnect', { timeout: 10000 })
  await expect(page.locator('.msg--user')).toHaveCount(1)
  state.chats.alpha.active_turn.steps[0].text = 'Fresh streamed progress'
  await expect(page.locator('.thread__body')).toContainText('Fresh streamed progress')
  expect(new Set(state.attempts).size).toBe(1)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

test('the latest 100 chats are cached without opening each conversation', async ({ page, context }) => {
  const state = initial()
  state.chats = Object.fromEntries(Array.from({ length: 105 }, (_, index) => {
    const id = `chat-${index}`
    return [id, { chat: { id, title: id, updated_at: 1000 - index }, messages: [{ id: `answer-${index}`, role: 'assistant', content: `Saved conversation ${index}`, meta: {} }], active_turn: null }]
  }))
  await mockChats(context, state)
  await page.goto('/chats')
  await expect.poll(() => page.evaluate(async () => {
    const { chatCache } = await import('/src/chat-cache.js')
    return Boolean(await chatCache.get('chat-99'))
  })).toBe(true)
  expect(await page.evaluate(async () => {
    const { chatCache } = await import('/src/chat-cache.js')
    return await chatCache.get('chat-100')
  })).toBeNull()
  state.disconnected = true
  await page.goto('/chats/chat-99')
  await expect(page.locator('.thread__body')).toContainText('Saved conversation 99')
})

test('an uncached offline chat shows a connection state and accepts queued messages', async ({ page, context }) => {
  const state = initial()
  state.disconnected = true
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await expect(page.locator('.thread__body').getByRole('status')).toContainText('Waiting for connection')
  await page.locator('textarea').fill('Queue without history')
  await page.locator('.composer__send').click()
  await expect(page.locator('.msg--user')).toContainText('Queue without history')
  await page.reload()
  await expect(page.locator('.msg--user')).toContainText('Queue without history')
})

test('unavailable local history storage does not prevent chatting', async ({ page, context }) => {
  await mockChats(context, initial())
  await context.addInitScript(() => {
    Object.defineProperty(window, 'indexedDB', { value: { open () { throw new Error('Storage unavailable') } } })
  })
  await page.goto('/chats/alpha')
  await expect(page.getByRole('alert')).toContainText('Offline history could not be saved')
  await page.locator('textarea').fill('Keep chatting')
  await page.locator('.composer__send').click()
  await expect(page.locator('.msg--assistant')).toContainText('Working on Keep chatting')
})

test('context meter uses live provider tokens, persists on reload and rejects a different model', async ({ page, context }) => {
  const state = initial()
  state.models = [{ id: 'test/model', context_length: 10000 }]
  const data = state.chats.alpha
  data.messages = [{ id: 'user-1', role: 'user', content: 'short', meta: {} }]
  data.active_turn = { id: 'user-1', steps: [], context: null }
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  const meter = page.locator('.chat-heading__trigger')
  await expect(meter).toHaveAccessibleDescription('Context unknown')
  const usage = { model: 'test/model', tokens: 4600, source: 'provider' }
  data.active_turn.context = usage
  await expect(meter).toHaveAccessibleDescription('46% context')
  await meter.click()
  await expect(page.getByRole('dialog', { name: 'Chat details' })).toContainText('4,600 of 10,000 tokens')
  await page.keyboard.press('Escape')
  data.active_turn.context = { ...usage, tokens: 1000 }
  await expect(meter).toHaveAccessibleDescription('10% context')
  data.messages.push({ id: 'answer-1', role: 'assistant', content: 'done', meta: { context: data.active_turn.context } })
  data.active_turn = null
  await page.reload()
  await expect(meter).toHaveAccessibleDescription('10% context')
  await page.locator('textarea').fill('This draft must not count as reported usage')
  await expect(meter).toHaveAccessibleDescription('10% context')
  data.chat.model = 'another/model'
  await expect(meter).toHaveAccessibleDescription('Context unknown')
})

for (const width of [320, 390, 1440]) test(`context gauge changes color without moving the layout at ${width}px`, async ({ page, context }, info) => {
  const state = initial()
  state.models = [{ id: 'test/model', context_length: 10000 }]
  const data = state.chats.alpha
  data.chat.title = 'A chat with a long title that must stay on one line'
  const usage = { model: 'test/model', tokens: 2400, source: 'provider' }
  data.messages = [{ id: 'answer-1', role: 'assistant', content: 'A saved reply', meta: { context: usage } }]
  await mockChats(context, state)
  await page.setViewportSize({ width, height: 800 })
  await page.goto('/chats/alpha')
  const title = page.getByRole('heading', { name: data.chat.title, exact: true })
  const trigger = title.getByRole('button')
  const gauge = trigger.locator('.chat-heading__gauge')
  const fill = gauge.locator('.chat-heading__fill')
  await expect(trigger).toHaveAccessibleDescription('24% context')
  const blue = await fill.evaluate(el => getComputedStyle(el).fill)
  const before = await connectionGeometry(page)
  const toolbar = page.locator('.thread__header')
  expect(before['.pane-head'].height).toBe(width <= 900 ? 48 : 52)
  await expect(title).toHaveText(data.chat.title)
  const gaugeBounds = await gauge.boundingBox()
  expect(gaugeBounds.width).toBe(88)
  if (width <= 900) {
    await expect(page.getByRole('tablist', { name: 'Chat views' })).toBeHidden()
    await expect(toolbar.getByRole('button', { name: 'Open Workspace' })).toBeInViewport({ ratio: 1 })
  }
  data.messages[0].meta.context = { ...usage, tokens: 8900 }
  await expect(trigger).toHaveAccessibleDescription('89% context')
  await expect(fill).not.toHaveCSS('fill', blue)
  expect(await gauge.boundingBox()).toEqual(gaugeBounds)
  expect(await connectionGeometry(page)).toEqual(before)
  await expect(title).toHaveText(data.chat.title)
  await page.screenshot({ path: info.outputPath('compact-header.png') })
  await trigger.click()
  const details = page.getByRole('dialog', { name: 'Chat details' })
  await expect(details).toBeInViewport({ ratio: 1 })
  const bounds = await details.boundingBox()
  expect(bounds.x).toBeGreaterThanOrEqual(0)
  expect(bounds.x + bounds.width).toBeLessThanOrEqual(width)
  expect(await details.evaluate(el => el.scrollWidth)).toBe(await details.evaluate(el => el.clientWidth))
  await expect(details.getByRole('button', { name: 'Close chat details' })).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: info.outputPath('context-details.png') })
  const usagePanel = details.getByRole('region', { name: 'Context window' })
  await expect(usagePanel).toContainText('8,900 of 10,000 tokens')
  await expect(usagePanel.getByText('89%', { exact: true })).toBeVisible()
  await expect(usagePanel.getByText(/excludes unsent text/)).toBeHidden()
  await usagePanel.getByText('About usage', { exact: true }).press('Enter')
  await expect(usagePanel.getByText(/excludes unsent text/)).toBeVisible()
  await usagePanel.getByText('About usage', { exact: true }).press('Enter')
  await details.getByRole('button', { name: 'Insert /compact', exact: true }).click()
  const draft = page.getByRole('textbox', { name: 'Message', exact: true })
  await expect(draft).toHaveValue('/compact ')
  await expect(draft).toBeFocused()
  await expect(details).toBeHidden()
  expect(state.attempts).toHaveLength(0)
  await draft.fill('Keep this draft')
  await trigger.click()
  await expect(details.getByRole('button', { name: 'Insert /compact', exact: true })).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(draft).toHaveValue('Keep this draft')
})

test('offline CLI details show a model limit without implying zero usage', async ({ page, context }, info) => {
  const state = initial()
  state.models = [{ id: 'test/model', context_length: 1_000_000 }]
  const data = state.chats.alpha
  Object.assign(data.chat, {
    title: 'Can you tell me how many servers I have?',
    agent_name: 'Coding with skillzz · CLI',
    cli: { connected: false, device_name: 'Stromflix-PC' }
  })
  data.messages = [
    { id: 'question', role: 'user', content: data.chat.title, meta: {} },
    { id: 'answer', role: 'assistant', content: 'I can check the server inventory.', meta: {} }
  ]
  await mockChats(context, state)
  await page.setViewportSize({ width: 390, height: 800 })
  await page.goto('/chats/alpha')
  const trigger = page.getByRole('heading', { level: 1 }).getByRole('button')
  await expect(trigger.locator('.chat-heading__gauge')).toBeHidden()
  await trigger.click()
  const details = page.getByRole('dialog', { name: 'Chat details' })
  await expect(details.getByRole('heading', { level: 2 })).toHaveText(data.chat.title)
  await expect(details.locator('dt')).toHaveText(['Agent', 'Messages', 'CLI device', 'Connection', 'Denkzeug host'])
  await expect(details.getByText('Coding with skillzz · CLI', { exact: true })).toBeVisible()
  await expect(details.getByText('Stromflix-PC', { exact: true })).toBeVisible()
  await expect(details.getByText('Offline · Browser prompts disabled', { exact: true })).toBeVisible()
  await expect(details).toContainText('Model limit: 1,000,000 tokens')
  await expect(details).toContainText('Usage hasn’t been reported yet.')
  await expect(details.locator('.chat-details__bar')).toHaveCount(0)
  await expect(details.getByRole('button', { name: 'Insert /compact' })).toHaveCount(0)
  await page.screenshot({ path: info.outputPath('offline-chat-details.png') })
  await page.keyboard.press('Escape')
  await expect(trigger).toBeFocused()
})

test('context meter works with model tiers and failover windows', async ({ page, context }) => {
  const state = initial()
  state.models = [
    { id: 'copilot/primary', context_length: 100000 },
    { id: 'copilot/fallback', context_length: 50000 }
  ]
  state.model_tiers = [
    {
      id: 'tier:copilot:genius',
      name: 'Genius (GitHub Copilot)',
      primary_model: 'copilot/primary',
      fallback_models: ['copilot/fallback'],
      context_length: 100000
    },
    {
      id: 'tier:copilot:general',
      name: 'General (GitHub Copilot)',
      primary_model: 'copilot/fallback',
      fallback_models: [],
      context_length: 50000
    }
  ]
  const data = state.chats.alpha
  data.chat.model = 'tier:copilot:genius'
  data.messages = [{ id: 'user-1', role: 'user', content: 'hi', meta: {} }]
  data.active_turn = { id: 'user-1', steps: [], context: null, model_tier: { selection: 'tier:copilot:genius' } }
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  const meter = page.locator('.chat-heading__trigger')
  await expect(meter).toHaveAccessibleDescription('Context unknown')
  await meter.click()
  const details = page.getByRole('dialog', { name: 'Chat details' })
  await expect(details).toContainText('Model limit: 100,000 tokens')
  await expect(details).toContainText('Usage hasn’t been reported yet.')
  await expect(details.locator('.chat-details__bar')).toHaveCount(0)
  // Failover uses the responding fallback model's actual context window (50,000, not 100,000)
  data.active_turn.context = { model: 'copilot/fallback', tokens: 25000, source: 'provider' }
  await expect(meter).toHaveAccessibleDescription('50% context')
  await expect(details).toContainText('25,000 of 50,000 tokens')
  data.messages.push({
    id: 'answer-1',
    role: 'assistant',
    content: 'done',
    meta: { context: data.active_turn.context, model_tier: { selection: 'tier:copilot:genius' } }
  })
  data.active_turn = null
  await page.reload()
  await expect(meter).toHaveAccessibleDescription('50% context')
  data.chat.model = 'tier:copilot:general'
  await expect(meter).toHaveAccessibleDescription('Context unknown')
})

test('offline messages show Sending, survive reload, and retry with the original ID', async ({ page, context }) => {
  const state = initial()
  state.offline = true
  await page.setViewportSize({ width: 320, height: 568 })
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await page.locator('textarea').fill('send after reconnect')
  await page.locator('.composer__send').click()
  await expect(page.locator('.msg__delivery')).toContainText('Sending')
  await expect.poll(() => state.attempts.length).toBeGreaterThan(0)
  const messageId = state.attempts[0]
  await page.screenshot({ path: '/tmp/nautionette-chat-sending-mobile.png' })
  const status = await page.locator('.msg__delivery').boundingBox()
  expect(status.x).toBeGreaterThanOrEqual(0)
  expect(status.x + status.width).toBeLessThanOrEqual(320)
  await page.reload()
  await expect(page.locator('.msg--user')).toContainText('send after reconnect')
  await expect(page.locator('.msg__delivery')).toContainText('Sending')
  state.offline = false
  await expect(page.locator('.msg--assistant')).toContainText('Working on send after reconnect', { timeout: 10000 })
  await expect(page.locator('.msg--user')).toHaveCount(1)
  await expect(page.getByLabel('Sent', { exact: true })).toBeVisible()
  expect(new Set(state.attempts)).toEqual(new Set([messageId]))
  await expect.poll(() => page.evaluate(() => Object.keys(localStorage).filter((key) => key.startsWith('nautionette.outbox.')).length)).toBe(0)
  await expect(page.getByLabel('Sent', { exact: true })).toHaveCount(0, { timeout: 5000 })
})

test('rejected messages expose retry and discard controls', async ({ page, context }) => {
  const state = initial()
  state.reject = true
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await page.locator('textarea').fill('retry me')
  await page.locator('.composer__send').click()
  await expect(page.locator('.msg__delivery')).toContainText('Not sent')
  await expect(page.getByRole('button', { name: 'Discard message' })).toBeVisible()
  state.reject = false
  await page.getByRole('button', { name: 'Retry message' }).click()
  await expect(page.locator('.msg--assistant')).toContainText('Working on retry me')
  expect(new Set(state.attempts).size).toBe(1)
})

test('a transient network error does not force a connection dialog', async ({ page, context }) => {
  const state = initial()
  state.systemOffline = true
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await expect(page.locator('textarea')).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.locator('textarea').fill('still connected')
  await page.locator('.composer__send').click()
  await expect(page.locator('.msg--assistant')).toContainText('Working on still connected')
})

for (const width of [1440, 320]) {
  test(`legacy network state never displays approval controls at ${width}px`, async ({ page, context }) => {
    const state = initial()
    await page.setViewportSize({ width, height: width === 320 ? 568 : 1000 })
    await mockChats(context, state)
    for (const status of ['pending', 'deciding', 'denied', 'allowed']) {
      Object.assign(state.chats.alpha.chat, {
        internet_status: status, internet_reason: 'Legacy request', internet_turn_id: 'old-turn'
      })
      await page.goto('/chats/alpha')
      await expect(page.locator('.composer')).toBeVisible()
      await expect(page.getByRole('region', { name: 'Internet access request' })).toHaveCount(0)
      await expect(page.getByRole('button', { name: 'Allow for this chat' })).toHaveCount(0)
      await expect(page.getByRole('img', { name: 'Internet allowed for this chat' })).toHaveCount(0)
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  })
}

test('marking an open chat unread keeps the reminder until it is reopened', async ({ page, context }) => {
  const state = initial()
  state.chats.alpha.messages = [{ id: 'reply', role: 'assistant', content: 'Finished work', meta: {} }]
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await expect.poll(() => state.chats.alpha.chat.last_read_message_id).toBe('reply')
  await page.getByRole('button', { name: 'Chat options', exact: true }).click()
  await page.getByRole('button', { name: 'Mark as unread', exact: true }).click()
  await expect(page).toHaveURL(/\/chats$/)
  const alpha = page.locator('a[href="/chats/alpha"]')
  await expect(alpha).toHaveAccessibleDescription('Inactive · Unread messages')
  await page.reload()
  await expect(alpha).toHaveAccessibleDescription('Inactive · Unread messages')
  await alpha.click()
  await expect(alpha).toHaveAccessibleDescription('Inactive')
  state.chats.alpha.messages.push({ id: 'next', role: 'assistant', content: 'Fresh result', meta: {} })
  await expect.poll(() => state.chats.alpha.chat.last_read_message_id).toBe('next')
})

test('hidden chats and replies below the scroll position are not acknowledged', async ({ page, context }) => {
  const state = initial()
  state.chats.alpha.messages = [{ id: 'long', role: 'assistant', content: 'A paragraph.\n\n'.repeat(100), meta: {} }]
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await expect.poll(() => state.chats.alpha.chat.last_read_message_id).toBe('long')
  await page.locator('.thread__body').evaluate((el) => { el.scrollTop = 0 })
  state.chats.alpha.messages.push({ id: 'below', role: 'assistant', content: 'New reply below', meta: {} })
  await expect(page.locator('.thread__body')).toContainText('New reply below')
  expect(state.chats.alpha.chat.last_read_message_id).toBe('long')
  await page.evaluate(() => Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' }))
  await page.locator('.thread__body').evaluate((el) => { el.scrollTop = el.scrollHeight })
  state.chats.alpha.messages.push({ id: 'hidden', role: 'assistant', content: 'Reply while hidden', meta: {} })
  await expect(page.locator('.thread__body')).toContainText('Reply while hidden')
  expect(state.chats.alpha.chat.last_read_message_id).toBe('long')
  await page.evaluate(() => {
    delete document.visibilityState
    document.dispatchEvent(new Event('visibilitychange'))
  })
  await expect.poll(() => state.chats.alpha.chat.last_read_message_id).toBe('hidden')
})

test('read-state failures are visible and do not fake success', async ({ page, context }) => {
  const state = initial()
  state.readFailure = true
  await mockChats(context, state)
  await page.goto('/chats')
  await page.locator('a[href="/chats/alpha"]').hover()
  await page.getByRole('button', { name: 'Options for alpha' }).click()
  await page.getByRole('button', { name: 'Mark as unread', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Could not update read status')
  await expect(page.getByLabel('Unread messages')).toHaveCount(0)
})

const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=', 'base64')
const imageFile = { name: 'screenshot.png', mimeType: 'image/png', buffer: png }

for (const width of [1440, 320]) {
  test(`image attachments preview, send without text, and survive reload at ${width}px`, async ({ page, context }) => {
    const state = initial()
    state.models = [{ id: 'test/model', supports_images: true }]
    await mockChats(context, state)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/alpha')
    await page.locator('input[type=file]').setInputFiles(imageFile)
    const preview = page.locator('.composer img')
    await expect(preview).toBeVisible()
    await expect.poll(() => preview.evaluate((el) => el.naturalWidth)).toBe(1)
    await page.getByRole('button', { name: 'View screenshot.png' }).click()
    await expect(page.getByRole('dialog')).toBeVisible()
    await page.getByRole('button', { name: 'Close image' }).click()
    await page.getByRole('button', { name: 'Send message', exact: true }).click()
    await expect(page.locator('.msg--user img')).toBeVisible()
    expect(state.payloads[0].text).toBe('')
    expect(state.payloads[0].attachment_ids).toEqual(['image-0'])
    expect(state.uploads[0].bytes.equals(png)).toBe(true)
    await expect(page.locator('.composer img')).toHaveCount(0)
    await page.reload()
    await expect(page.locator('.msg--user img')).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.screenshot({ path: `/tmp/nautionette-images-${width}.png` })
  })
}

for (const queued of [false, true]) {
  test(`${queued ? 'queued' : 'saved'} images and the open viewer stay stable across agent snapshots`, async ({ page, context }) => {
    const state = initial()
    const images = ['first', 'second'].map((id) => ({ id, name: `${id}.png`, mime_type: 'image/png', size: png.length }))
    state.uploads = images.map((image) => ({ chatId: 'alpha', image, bytes: png }))
    state.chats.alpha.messages = [{ id: 'with-images', role: 'user', content: 'See these screenshots', meta: { queued, attachments: images } }]
    state.chats.alpha.active_turn = { id: 'running', steps: [{ kind: 'text', text: 'Agent update 0' }] }
    const downloads = []
    page.on('request', (request) => {
      if (new URL(request.url()).pathname.startsWith('/api/chats/alpha/attachments/')) downloads.push(request.url())
    })
    await mockChats(context, state)
    await page.goto('/chats/alpha')
    await expect(page.locator('.msg--assistant')).toContainText('Agent update 0')
    const thumbnails = page.locator('.thread__body .chat-image__open img')
    await expect(thumbnails).toHaveCount(2)
    for (const image of await thumbnails.all()) await expect.poll(() => image.evaluate((el) => el.naturalWidth)).toBe(1)
    const nodes = await Promise.all([thumbnails.nth(0).elementHandle(), thumbnails.nth(1).elementHandle()])
    const sizes = await thumbnails.evaluateAll((images) => images.map((el) => [el.clientWidth, el.clientHeight]))
    const urls = await thumbnails.evaluateAll((images) => images.map((el) => el.src))
    await page.getByRole('button', { name: 'View first.png', exact: true }).click()
    const viewer = page.getByRole('dialog').locator('img')
    await expect(viewer).toBeVisible()
    await expect.poll(() => viewer.evaluate((el) => el.naturalWidth)).toBe(1)

    for (let update = 1; update <= 3; update++) {
      // Each SSE snapshot deserializes fresh message/attachment objects.
      state.chats.alpha.active_turn.steps[0].text = `Agent update ${update}`
      await expect(page.locator('.msg--assistant')).toContainText(`Agent update ${update}`)
      expect(downloads).toHaveLength(2)
      expect(await thumbnails.evaluateAll((images) => images.map((el) => el.src))).toEqual(urls)
      expect(await thumbnails.evaluateAll((images) => images.map((el) => [el.clientWidth, el.clientHeight]))).toEqual(sizes)
      for (let index = 0; index < nodes.length; index++) {
        expect(await thumbnails.nth(index).evaluate((el, original) => el === original, nodes[index])).toBe(true)
      }
      await expect(viewer).toHaveAttribute('src', urls[0])
      await expect.poll(() => viewer.evaluate((el) => el.naturalWidth)).toBe(1)
    }
    await page.getByRole('button', { name: 'Close image' }).click()
    for (const node of nodes) await node.dispose()
  })
}

test('failed images are not automatically reloaded by snapshots and can be retried explicitly', async ({ page, context }) => {
  const state = initial()
  const image = { id: 'failed', name: 'failed.png', mime_type: 'image/png', size: png.length }
  state.chats.alpha.messages = [{ id: 'with-image', role: 'user', content: 'See screenshot', meta: { attachments: [image] } }]
  state.chats.alpha.active_turn = { id: 'running', steps: [{ kind: 'text', text: 'Agent update 0' }] }
  await mockChats(context, state)
  let downloads = 0
  let available = false
  await context.route('**/api/chats/alpha/attachments/failed', (route) => {
    downloads++
    return available
      ? route.fulfill({ contentType: 'image/png', body: png })
      : route.fulfill({ status: 503, json: { detail: 'Temporarily unavailable' } })
  })
  await page.goto('/chats/alpha')
  await expect(page.locator('.chat-image')).toContainText('Could not load image: Temporarily unavailable')
  state.chats.alpha.active_turn.steps[0].text = 'Agent update 1'
  await expect(page.locator('.msg--assistant')).toContainText('Agent update 1')
  expect(downloads).toBe(1)
  available = true
  await page.getByRole('button', { name: 'Retry image', exact: true }).click()
  const thumbnail = page.locator('.msg--user img')
  await expect.poll(() => thumbnail.evaluate((el) => el.naturalWidth)).toBe(1)
  expect(downloads).toBe(2)
  await expect(page.getByRole('button', { name: 'Retry image', exact: true })).toHaveCount(0)
  const url = await thumbnail.getAttribute('src')
  state.chats.alpha.active_turn.steps[0].text = 'Agent update 2'
  await expect(page.locator('.msg--assistant')).toContainText('Agent update 2')
  expect(downloads).toBe(2)
  await expect(thumbnail).toHaveAttribute('src', url)
})

test('paste and drop supported images, remove previews, and download other formats', async ({ page, context }) => {
  const state = initial()
  state.models = [{ id: 'test/model', supports_images: true }]
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  for (const type of ['paste', 'drop']) {
    await page.locator('textarea').evaluate((el, { type, bytes }) => {
      const transfer = new DataTransfer()
      transfer.items.add(new File([new Uint8Array(bytes)], `${type}.png`, { type: 'image/png' }))
      const event = type === 'paste'
        ? new ClipboardEvent('paste', { clipboardData: transfer, bubbles: true, cancelable: true })
        : new DragEvent('drop', { dataTransfer: transfer, bubbles: true, cancelable: true })
      el.dispatchEvent(event)
    }, { type, bytes: [...png] })
  }
  await expect(page.locator('.composer img')).toHaveCount(2)
  await expect(page.getByRole('button', { name: 'Send message', exact: true })).toBeEnabled()
  await page.getByRole('button', { name: 'Remove paste.png' }).click()
  await page.getByRole('button', { name: 'Remove drop.png' }).click()
  await page.locator('textarea').fill('Text still works')
  await expect(page.getByRole('button', { name: 'Send message', exact: true })).toBeEnabled()
  await page.locator('input[type=file]').setInputFiles({ name: 'script.svg', mimeType: 'image/svg+xml', buffer: Buffer.from('<svg/>') })
  await expect(page.locator('.composer img')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Download script.svg' })).toBeVisible()
  await expect(page.locator('.composer svg')).toHaveCount(0)
  expect(state.uploads).toEqual([])
})

for (const reason of ['The provider marks this model as text-only.', 'No compatible image API route.']) {
  test(`unsupported images block file selection, paste and drop: ${reason}`, async ({ page, context }) => {
    const state = initial()
    state.models = [{ id: 'test/model', supports_images: false, image_support_reason: reason }]
    await mockChats(context, state)
    await page.goto('/chats/alpha')
    await expect(page.getByRole('button', { name: 'Attach files' })).toBeEnabled()
    await expect(page.locator('input[type=file]')).toBeEnabled()
    await expect(page.getByRole('button', { name: 'Attach files' })).toHaveAttribute('title', new RegExp(reason.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
    await openChatConfiguration(page)
    await expect(page.getByRole('region', { name: 'Chat preferences' }).getByRole('status')).toContainText(reason)
    await closeChatConfiguration(page)
    for (const type of ['paste', 'drop', 'change']) {
      await page.locator(type === 'change' ? 'input[type=file]' : 'textarea').evaluate((el, { type, bytes }) => {
        const transfer = new DataTransfer()
        transfer.items.add(new File([new Uint8Array(bytes)], 'blocked.png', { type: 'image/png' }))
        if (type === 'change') {
          el.files = transfer.files
          el.dispatchEvent(new Event('change', { bubbles: true }))
        } else {
          el.dispatchEvent(type === 'paste'
            ? new ClipboardEvent('paste', { clipboardData: transfer, bubbles: true, cancelable: true })
            : new DragEvent('drop', { dataTransfer: transfer, bubbles: true, cancelable: true }))
        }
      }, { type, bytes: [...png] })
    }
    await expect(page.locator('.composer img')).toHaveCount(0)
    await page.locator('textarea').fill('Text still works')
    await page.getByRole('button', { name: 'Send message', exact: true }).click()
    await expect(page.locator('.msg--user')).toContainText('Text still works')
    expect(state.uploads).toEqual([])
  })
}

test('unknown image support is labelled unverified and remains usable', async ({ page, context }) => {
  const state = initial()
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await expect(page.getByRole('button', { name: 'Attach files' })).toBeEnabled()
  await expect(page.getByRole('button', { name: 'Attach files' })).toHaveAttribute('title', /Image support unverified/)
  await page.locator('input[type=file]').setInputFiles(imageFile)
  await expect(page.locator('.composer [role=status]')).toContainText('Image support unverified')
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(page.locator('.msg--user img')).toBeVisible()
})

test('switching to an unsupported route preserves drafts but blocks sending images', async ({ page, context }) => {
  const state = initial()
  state.models = [
    { id: 'test/model', name: 'Vision', supports_images: true },
    { id: 'test/blocked', name: 'Blocked route', supports_images: false, api: 'openai-completions', image_support_reason: 'No compatible image API route.' }
  ]
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await page.locator('input[type=file]').setInputFiles(imageFile)
  await page.locator('textarea').fill('Keep this draft')
  await openChatConfiguration(page)
  await page.getByRole('button', { name: 'Select model', exact: true }).click()
  await page.getByPlaceholder('Search models').fill('Blocked route')
  await expect(page.locator('.picker__row').filter({ hasText: 'Blocked route' })).toContainText('No images')
  await page.getByPlaceholder('Search models').press('Enter')
  await closeChatConfiguration(page)
  await page.locator('textarea').click()
  await expect(page.locator('.composer img')).toHaveCount(1)
  await expect(page.locator('textarea')).toHaveValue('Keep this draft')
  await expect(page.getByRole('button', { name: 'Send message', exact: true })).toBeDisabled()
  await page.locator('textarea').press('Enter')
  expect(state.payloads).toEqual([])
  await page.getByRole('button', { name: 'Remove screenshot.png' }).click()
  await expect(page.getByRole('button', { name: 'Send message', exact: true })).toBeEnabled()
})

test('image-only drafts switch the running action between stop and queue', async ({ page, context }) => {
  const state = initial()
  state.models = [{ id: 'test/model', supports_images: true }]
  state.chats.alpha.active_turn = { id: 'running', steps: [] }
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  const action = page.locator('.composer__send, .composer__stop')
  await expect(action).toHaveAccessibleName('Stop response')
  await page.locator('input[type=file]').setInputFiles(imageFile)
  await expect(action).toHaveCount(1)
  await expect(action).toHaveAccessibleName('Queue message')
  await expect(action).toBeEnabled()
  await page.getByRole('button', { name: 'Remove screenshot.png' }).click()
  await expect(action).toHaveAccessibleName('Stop response')
  await page.locator('input[type=file]').setInputFiles(imageFile)
  await page.getByRole('button', { name: 'Queue message', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Queued messages' }).locator('img')).toBeVisible()
  await expect(action).toHaveAccessibleName('Stop response')
  expect(state.payloads[0].queue).toBe(true)
  expect(state.payloads[0].attachment_ids).toEqual(['image-0'])
  expect(state.stops).toEqual([])
})

test('failed image uploads preserve the draft and queued images retain metadata across retries', async ({ page, context }) => {
  const state = initial()
  state.uploadFailure = true
  state.chats.alpha.active_turn = { id: 'running', steps: [] }
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await page.locator('textarea').fill('See screenshot')
  await page.locator('input[type=file]').setInputFiles(imageFile)
  await page.getByRole('button', { name: 'Queue message', exact: true }).click()
  await expect(page.getByRole('alert').filter({ hasText: 'Invalid image' })).toBeVisible()
  await expect(page.locator('textarea')).toHaveValue('See screenshot')
  await expect(page.locator('.composer img')).toBeVisible()
  state.uploadFailure = false
  state.offline = true
  await page.getByRole('button', { name: 'Queue message', exact: true }).click()
  await expect(page.locator('.msg--user img')).toBeVisible()
  await page.reload()
  await expect(page.locator('.msg--user img')).toBeVisible()
  state.offline = false
  await page.evaluate(() => window.dispatchEvent(new Event('online')))
  await expect(page.getByRole('region', { name: 'Queued messages' }).locator('img')).toBeVisible()
  expect(state.uploads).toHaveLength(1)
  expect(new Set(state.payloads.map((item) => item.message_id)).size).toBe(1)
  expect(state.payloads.every((item) => item.attachment_ids[0] === 'image-0')).toBe(true)
})

test('an image can start a new chat from the welcome composer', async ({ page, context }) => {
  const state = initial()
  await mockChats(context, state)
  await page.goto('/chats')
  await page.locator('input[type=file]').setInputFiles(imageFile)
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(page).toHaveURL(/\/chats\/created$/)
  await expect(page.locator('.msg--user img')).toBeVisible()
  expect(state.uploads[0].chatId).toBe('created')
})

const pdfFile = { name: 'report.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.7\noriginal PDF bytes\x00\xff', 'latin1') }

for (const width of [1440, 320]) {
  test(`PDF-only messages work with text models and download unchanged after reload at ${width}px`, async ({ page, context }) => {
    const state = initial()
    state.models = [{ id: 'test/model', supports_images: false }]
    await mockChats(context, state)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/alpha')
    await page.locator('input[type=file]').setInputFiles(pdfFile)
    await expect(page.locator('.composer img')).toHaveCount(0)
    await expect(page.locator('.composer').getByRole('button', { name: 'Download report.pdf' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Send message', exact: true })).toBeEnabled()
    await page.getByRole('button', { name: 'Send message', exact: true }).click()
    await expect(page.locator('.msg--user .chat-file')).toBeVisible()
    expect(state.payloads[0].text).toBe('')
    expect(state.payloads[0].attachment_ids).toEqual(['image-0'])
    expect(state.uploads[0].bytes.equals(pdfFile.buffer)).toBe(true)
    await page.reload()
    const downloadPromise = page.waitForEvent('download')
    await page.locator('.msg--user').getByRole('button', { name: 'Download report.pdf' }).click()
    const download = await downloadPromise
    expect(download.suggestedFilename()).toBe('report.pdf')
    const chunks = []
    for await (const chunk of await download.createReadStream()) chunks.push(chunk)
    expect(Buffer.concat(chunks).equals(pdfFile.buffer)).toBe(true)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  })
}

test('generic files can start a chat, be pasted/dropped, and be removed without rendering content', async ({ page, context }) => {
  const state = initial()
  state.models = [{ id: 'test/model', supports_images: false }]
  await mockChats(context, state)
  await page.goto('/chats')
  for (const type of ['paste', 'drop']) {
    await page.locator('textarea').evaluate((el, type) => {
      const transfer = new DataTransfer()
      transfer.items.add(new File(['<script>window.untrusted = true</script>'], `${type}.html`, { type: 'text/html' }))
      el.dispatchEvent(type === 'paste'
        ? new ClipboardEvent('paste', { clipboardData: transfer, bubbles: true, cancelable: true })
        : new DragEvent('drop', { dataTransfer: transfer, bubbles: true, cancelable: true }))
    }, type)
  }
  await expect(page.locator('.composer .chat-file')).toHaveCount(2)
  await page.getByRole('button', { name: 'Remove paste.html' }).click()
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(page).toHaveURL(/\/chats\/created$/)
  await expect(page.locator('.msg--user .chat-file')).toContainText('drop.html')
  expect(await page.evaluate(() => window.untrusted)).toBeUndefined()
})

test('failed file upload preserves the draft; queued files retain metadata across reload and retries', async ({ page, context }) => {
  const state = initial()
  state.models = [{ id: 'test/model', supports_images: false }]
  state.uploadFailure = true
  state.chats.alpha.active_turn = { id: 'running', steps: [] }
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await page.locator('input[type=file]').setInputFiles(pdfFile)
  await page.getByRole('button', { name: 'Queue message', exact: true }).click()
  await expect(page.getByRole('alert').filter({ hasText: 'Invalid image' })).toBeVisible()
  await expect(page.locator('.composer .chat-file')).toBeVisible()
  state.uploadFailure = false
  state.offline = true
  await page.getByRole('button', { name: 'Queue message', exact: true }).click()
  await expect(page.locator('.msg--user .chat-file')).toBeVisible()
  await page.reload()
  await expect(page.locator('.msg--user .chat-file')).toBeVisible()
  state.offline = false
  await page.evaluate(() => window.dispatchEvent(new Event('online')))
  await expect(page.getByRole('region', { name: 'Queued messages' }).locator('.chat-file')).toBeVisible()
  expect(state.uploads).toHaveLength(1)
  expect(new Set(state.payloads.map(item => item.message_id)).size).toBe(1)
})

function reasoningModels () {
  return [
    { id: 'test/model', name: 'Astra', reasoning_efforts: ['low', 'medium', 'high', 'xhigh', 'max'] },
    { id: 'test/flash', name: 'Flash', reasoning_efforts: ['low', 'medium', 'high'] },
    { id: 'test/unknown', name: 'Unknown', reasoning_efforts: [] }
  ]
}

for (const width of [1440, 320]) {
  test(`reasoning choices are model-specific and persisted per chat at ${width}px`, async ({ page, context }) => {
    const state = initial()
    state.models = reasoningModels()
    await mockChats(context, state)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats/alpha')
    await openChatConfiguration(page)
    const picker = page.getByRole('button', { name: 'Reasoning effort', exact: true })
    await expect(picker).toContainText('default')
    await picker.click()
    await expect(page.getByRole('menuitemradio').locator('.grow')).toHaveText(['Provider default', 'Low', 'Medium', 'High', 'Extra high', 'Max'])
    await page.getByRole('menuitemradio', { name: 'Max', exact: true }).click()
    await expect.poll(() => state.chats.alpha.chat.reasoning_effort).toBe('max')
    await expect(picker).toContainText('Max')
    await page.reload()
    await openChatConfiguration(page)
    await expect(picker).toContainText('Max')
    await page.goto('/chats/beta')
    await openChatConfiguration(page)
    await expect(picker).toContainText('default')
    await page.goto('/chats/alpha')
    await openChatConfiguration(page)
    await expect(picker).toContainText('Max')
    await page.getByRole('button', { name: 'Select model', exact: true }).click()
    await page.getByPlaceholder('Search models').fill('Flash')
    await page.getByPlaceholder('Search models').press('Enter')
    await expect(picker).toContainText('default')
    await expect.poll(() => state.chats.alpha.chat.reasoning_effort).toBe(null)
    await picker.click()
    await expect(page.getByRole('menuitemradio').locator('.grow')).toHaveText(['Provider default', 'Low', 'Medium', 'High'])
    await page.getByRole('menuitemradio', { name: 'High', exact: true }).click()
    await expect(picker).toContainText('High')
    await picker.click()
    await page.getByRole('menuitemradio', { name: 'Provider default', exact: true }).click()
    await expect.poll(() => state.chats.alpha.chat.reasoning_effort).toBe(null)
    await page.getByRole('button', { name: 'Select model', exact: true }).click()
    await page.getByPlaceholder('Search models').fill('Unknown')
    await page.getByPlaceholder('Search models').press('Enter')
    await expect(picker).toBeDisabled()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  })
}

test('chat and welcome pick a tier without an effort step', async ({ page, context }) => {
  const state = initial()
  state.models = reasoningModels()
  const tier = 'tier:copilot:smart'
  state.model_tiers = [{ id: tier, integration: 'copilot', gateway: 'GitHub Copilot', tier: 'smart',
    tier_label: 'Smart', name: 'Smart (GitHub Copilot)', primary_name: 'Astra',
    benchmark_reasoning_effort: 'max', automatic_reasoning_effort: 'max', reasoning_efforts: ['medium', 'high', 'max'] }]
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  await openChatConfiguration(page)
  const model = page.getByRole('button', { name: 'Select model', exact: true })
  await model.click()
  const search = page.getByPlaceholder('Search models')
  await search.fill('Smart')
  const patch = page.waitForRequest(request => request.method() === 'PATCH' && new URL(request.url()).pathname === '/api/chats/alpha')
  await search.press('Enter')
  expect((await patch).postDataJSON()).toEqual({ model: tier, reasoning_effort: null })
  await expect(search).toHaveCount(0)
  const reasoning = page.getByRole('button', { name: 'Reasoning effort', exact: true })
  await expect(reasoning).toContainText('Automatic (Max)')
  await expect(reasoning).toBeDisabled()

  await page.goto('/chats?welcome=1')
  await openChatConfiguration(page)
  await model.click()
  await page.getByRole('button', { name: /^Smart .*reasoning$/ }).click()
  await expect(search).toHaveCount(0)
  await closeChatConfiguration(page)
  await page.getByRole('textbox', { name: 'Message', exact: true }).fill('Use this tier')
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(page).toHaveURL(/\/chats\/created$/)
  expect(state.chats.created.chat).toMatchObject({ model: tier, reasoning_effort: null })
})

test('welcome composer includes reasoning selection in chat creation', async ({ page, context }) => {
  const state = initial()
  state.models = reasoningModels()
  await mockChats(context, state)
  await page.goto('/chats')
  await openChatConfiguration(page)
  await page.getByRole('button', { name: 'Reasoning effort', exact: true }).click()
  await page.getByRole('menuitemradio', { name: 'Extra high', exact: true }).click()
  await closeChatConfiguration(page)
  await page.locator('textarea').fill('Think carefully')
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(page).toHaveURL(/\/chats\/created$/)
  expect(state.chats.created.chat.reasoning_effort).toBe('xhigh')
  await openChatConfiguration(page)
  await expect(page.getByRole('button', { name: 'Reasoning effort', exact: true })).toContainText('Extra high')
})

for (const offline of [false, true]) {
  test(`composer drafts survive immediate chat switching and reload with files (sync offline: ${offline})`, async ({ page, context }) => {
    const state = initial()
    state.syncDrafts = !offline
    await mockChats(context, state)
    await page.goto('/chats/alpha')
    const input = page.getByRole('textbox', { name: 'Message', exact: true })
    await input.fill('  Keep my long draft\nincluding whitespace  ')
    await page.locator('input[type=file]').setInputFiles([{ name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('Never lose these bytes') }, imageFile])
    await chatRow(page, 'beta').click()
    await expect(input).toHaveValue('')
    await input.fill('A different draft')
    await chatRow(page, 'alpha').click()
    await expect(input).toHaveValue('  Keep my long draft\nincluding whitespace  ')
    await expect(page.locator('.composer__attachments')).toContainText('notes.txt')
    await page.reload()
    await expect(input).toHaveValue('  Keep my long draft\nincluding whitespace  ')
    await expect(page.locator('.composer__attachments')).toContainText('notes.txt')
    await expect(page.locator('.composer__attachments img')).toBeVisible()
    await chatRow(page, 'beta').click()
    await expect(input).toHaveValue('A different draft')
  })
}

test('the latest draft edit and explicit clear survive an immediate reload', async ({ page, context }) => {
  const state = initial()
  await mockChats(context, state)
  await page.goto('/chats/alpha')
  const input = page.getByRole('textbox', { name: 'Message', exact: true })
  for (const text of ['First long draft', 'Changed at the last instant', '']) {
    await input.fill(text)
    await page.reload()
    await expect(input).toHaveValue(text)
  }
  await page.locator('input[type=file]').setInputFiles(imageFile)
  await page.reload()
  await expect(page.locator('.composer__attachments img')).toBeVisible()
})

test('composer draft text and images sync to a fresh device without becoming messages', async ({ browser }) => {
  const state = initial()
  state.syncDrafts = true
  state.models = [{ id: 'test/model', name: 'Vision', image_support: true }]
  const first = await browser.newContext(), second = await browser.newContext()
  try {
    await mockChats(first, state); await mockChats(second, state)
    const web = await first.newPage(), mobile = await second.newPage()
    await web.goto('/chats/alpha')
    await web.getByRole('textbox', { name: 'Message', exact: true }).fill('Draft from another device')
    const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a4xkAAAAASUVORK5CYII=', 'base64')
    await web.locator('input[type=file]').setInputFiles({ name: 'pixel.png', mimeType: 'image/png', buffer: png })
    await expect.poll(() => state.drafts?.alpha?.attachments.length).toBe(1)
    await mobile.goto('/chats/alpha')
    await expect(mobile.getByRole('textbox', { name: 'Message', exact: true })).toHaveValue('Draft from another device')
    await expect(mobile.locator('.composer__attachments img')).toBeVisible()
    expect(state.chats.alpha.messages).toEqual([])
    await mobile.getByRole('button', { name: 'Send message', exact: true }).click()
    await expect.poll(() => state.drafts.alpha.text).toBe('')
    expect(state.attempts).toHaveLength(1)
    expect(state.uploads).toHaveLength(1)
  } finally { await first.close(); await second.close() }
})