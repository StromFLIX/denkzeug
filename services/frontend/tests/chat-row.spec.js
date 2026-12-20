import { test, expect } from './account-fixture.js'
import { PREFERENCES_KEY } from '../src/preferences-schema.js'
import { mockDesign } from './design-fixture.js'

const longTitle = 'Investigate spinners and timing attribution without wasting space in the conversation list'

async function fixture (context, preferences = {}) {
  const state = await mockDesign(context)
  state.data.chat.title = longTitle
  await context.addInitScript(({ key, preferences }) => {
    localStorage.setItem(key, JSON.stringify({ sideWidth: 260, ...preferences }))
  }, { key: PREFERENCES_KEY, preferences })
  return state
}

const chatRow = page => page.locator('.chat-list-item')

for (const width of [1440, 390]) {
  test(`two-line chat rows show independent tags without wrapping at ${width}px`, async ({ page, context }, testInfo) => {
    const state = await fixture(context, { sideWidth: 360 })
    state.workflow.settings.chat_list_name = 'HN Digest'
    Object.assign(state.data.chat, { agent_id: 'infra', agent_name: 'Infrastructure', workspace_file_count: 12,
      cli_origin: { device_host: 'lab-01', server_host: 'denkzeug.test' }, source_workflow: 'digest' })
    await context.route('**/api/agents', route => route.fulfill({ json: { agents: [{ id: 'infra', name: 'Infrastructure', chat_list_name: 'Infra' }] } }))
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats')
    const row = chatRow(page).first()
    const title = row.locator('.row-item__title')
    const status = row.locator('.chat-status')
    const tags = row.locator('.chat-list-item__tag')
    const link = row.getByRole('link', { name: longTitle, exact: true })
    const settings = await context.newPage()
    await settings.setViewportSize({ width, height: 900 })
    await settings.goto('/settings/workspace')
    await expect(settings.getByRole('button', { name: 'One line', exact: true })).toHaveAttribute('aria-pressed', 'true')
    await expect(tags).toHaveCount(0)
    expect((await status.boundingBox()).x).toBeGreaterThan((await title.boundingBox()).x)
    await settings.getByRole('button', { name: 'Left', exact: true }).click()
    await settings.getByRole('button', { name: 'Two lines', exact: true }).click()
    await expect(tags).toHaveCount(4)
    await expect(link).toHaveAccessibleDescription(/Infra · Workspace · 12 files · CLI · lab-01 · Workflow · HN Digest/)
    expect((await status.boundingBox()).x).toBeLessThan((await title.boundingBox()).x)
    const positions = await tags.evaluateAll(items => items.map(item => item.getBoundingClientRect().y))
    expect(new Set(positions).size).toBe(1)
    await page.screenshot({ path: testInfo.outputPath(`chat-tags-${width}.png`) })
    const clipped = await tags.locator('.truncate').evaluateAll(items => items.filter(item => item.scrollWidth > item.clientWidth + 1).map(item => [item.textContent, item.scrollWidth, item.clientWidth]))
    expect(clipped).toEqual([])
    expect(await row.evaluate(item => item.scrollWidth)).toBe(await row.evaluate(item => item.clientWidth))
    await settings.getByRole('switch', { name: 'Agent image and short name' }).click()
    await settings.getByRole('switch', { name: 'Workspace and file count' }).click()
    await settings.getByRole('switch', { name: 'CLI and server name' }).click()
    await expect(tags).toHaveCount(1)
    await expect(link).toHaveAccessibleDescription(/Workflow · HN Digest/)
    await settings.getByRole('button', { name: 'One line', exact: true }).click()
    await expect(tags).toHaveCount(0)
    await settings.getByRole('button', { name: 'Two lines', exact: true }).click()
    await expect(tags).toHaveCount(1)
  })
}
for (const [width, side] of [[1440, 'left'], [390, 'left'], [320, 'right']]) {
  test(`a busy two-line chat list stays compact at ${width}px with the tile on the ${side}`, async ({ page, context }, testInfo) => {
    const state = await fixture(context, { theme: 'denkzeug-night', interfaceSize: 125, sideWidth: 520,
      chatGroupBy: 'none', chatStatusPosition: side, chatRowLayout: 'details' })
    const chats = [
      ['Prepare Denkzeug release 19 Dec 18:47', { source_workflow: 'digest' }],
      ['Prepare Denkzeug release 19 Dec 17:44', { source_workflow: 'digest' }],
      ['General conversation', { agent_name: 'Leonard - Questions', unread: true }],
      ['Diagnose failing GitHub Actions verification', { agent_name: 'Marvin - Denkzeug', answering: true }],
      ['Fix Denkzeug’s PostgreSQL credential reset', { agent_name: 'Marvin - Denkzeug', cli_origin: { device_host: 'home-server-1' } }],
      ['Add configurable chat list tags', { agent_name: 'Marvin - Denkzeug', workspace_file_count: 6 }],
      ['Daily Hacker News Digest', {}],
      ['Run backups on staging', { agent_name: 'Marvin - Denkzeug', workspace_file_count: 12,
        cli_origin: { device_host: 'backup-host' }, source_workflow: 'digest' }]
    ].map(([title, metadata], i) => ({ ...state.data.chat, ...metadata, title, id: `busy-${i}`,
      created_at: state.data.chat.created_at - i * 60, updated_at: state.data.chat.updated_at - i * 60 }))
    await context.route('**/api/chats', route => route.fulfill({ json: { chats } }))
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/chats')
    await expect(chatRow(page)).toHaveCount(chats.length)
    await page.evaluate(() => document.fonts.ready)
    const rows = await chatRow(page).evaluateAll(items => items.map(row => {
      const box = selector => row.querySelector(selector)?.getBoundingClientRect()
      const tag = row.querySelector('.chat-list-item__tag')
      const fileCount = row.querySelector('.chat-list-item__tag--count .truncate')
      return { height: row.getBoundingClientRect().height, titleX: box('.row-item__title').left,
        titleY: box('.row-item__title').top, statusY: box('.chat-status').top,
        tagX: box('.chat-list-item__tags')?.left, tagY: box('.chat-list-item__tags')?.top,
        tagBackground: tag && getComputedStyle(tag).backgroundColor,
        fileCountClipped: fileCount && fileCount.scrollWidth > fileCount.clientWidth + 1,
        overflow: row.scrollWidth > row.clientWidth }
    }))
    for (const row of rows) {
      expect(row.overflow).toBe(false)
      if (width < 901) expect(row.height).toBeGreaterThanOrEqual(44)
      if (row.tagY !== undefined) {
        expect(row.height).toBeLessThanOrEqual(55)
        expect(row.tagX).toBeCloseTo(row.titleX)
        expect(row.tagY).toBeGreaterThan(row.titleY)
        expect(row.statusY).toBeLessThan(row.tagY)
        expect(row.tagBackground).toBe('rgba(0, 0, 0, 0)')
        expect(row.fileCountClipped).not.toBe(true)
      }
    }
    if (side === 'left') expect(new Set(rows.map(row => row.titleX)).size).toBe(1)
    await page.locator('.side__list--chats').screenshot({ path: testInfo.outputPath(`dense-chat-list-${width}.png`) })
  })
}

test('workflow chat list short name saves and can be cleared', async ({ page, context }) => {
  const state = await fixture(context)
  await context.route('**/api/workflows/digest/settings', async route => {
    Object.assign(state.workflow.settings, route.request().postDataJSON())
    await route.fulfill({ json: state.workflow.settings })
  })
  await page.goto('/workflows/digest?tab=Settings')
  const field = page.getByLabel('Chat list short name')
  const save = page.getByRole('button', { name: 'Save short name' })
  await field.fill('HN Digest')
  await save.click()
  await expect(page.getByText('Short name saved.')).toBeVisible()
  await page.reload()
  await expect(field).toHaveValue('HN Digest')
  await field.clear()
  await save.click()
  await expect(page.getByText('Short name saved.')).toBeVisible()
  expect(state.workflow.settings.chat_list_name).toBe('')
})

const options = page => page.getByRole('button', { name: `Options for ${longTitle}`, exact: true })

async function expectFullWidth (row) {
  const wrapper = await row.boundingBox()
  const link = await row.locator('a').boundingBox()
  expect(link.x).toBeCloseTo(wrapper.x)
  expect(link.width).toBeCloseTo(wrapper.width)
}

async function expectActionFits (row, menu) {
  const box = await row.boundingBox()
  const action = await menu.boundingBox()
  const status = await row.locator('.chat-status').boundingBox()
  const title = await row.locator('.row-item__title').boundingBox()
  expect(title.width).toBeGreaterThan(0)
  expect(title.x + title.width).toBeLessThan(status.x)
  expect(status.x + status.width).toBeLessThan(action.x)
  await expect(row.locator('.row-item__time')).toBeHidden()
  expect(action.x + action.width).toBeLessThanOrEqual(box.x + box.width)
  expect(action.y).toBeGreaterThanOrEqual(box.y)
  expect(action.y + action.height).toBeLessThanOrEqual(box.y + box.height)
}

for (const theme of ['orbit', 'daylight']) {
  for (const interfaceSize of [100, 150]) {
    test(`chat time and options share a stable slot in ${theme} at ${interfaceSize}%`, async ({ page, context }) => {
      await fixture(context, { theme, interfaceSize })
      await page.goto('/chats/alpha')
      const row = chatRow(page)
      const menu = options(page)
      const title = row.locator('.row-item__title')
      await expect(row.locator('a')).toHaveClass(/row-item--active/)
      await expectFullWidth(row)
      await expect(menu).toHaveCSS('opacity', '0')
      await expect(menu).toHaveCSS('pointer-events', 'none')
      await expect(title).toHaveCSS('font-weight', '400')
      await expect(title).toHaveCSS('text-overflow', 'ellipsis')
      const before = await title.boundingBox()
      const height = (await row.boundingBox()).height
      const fontSize = await title.evaluate(el => getComputedStyle(el).fontSize)
      await expect(row.locator('.row-item__time')).toBeVisible()
      const slot = await row.locator('.chat-list-item__trailing').boundingBox()
      const status = await row.locator('.chat-status').boundingBox()
      const link = await row.locator('a').boundingBox()
      expect(slot.x + slot.width).toBeLessThanOrEqual(link.x + link.width)
      expect(before.x + before.width).toBeLessThan(status.x)
      const spacing = await row.evaluate(el => {
        const time = el.querySelector('.row-item__time')
        const range = document.createRange()
        range.selectNodeContents(time)
        const square = el.querySelector('.chat-status').getBoundingClientRect()
        return { width: el.querySelector('.chat-list-item__meta').getBoundingClientRect().width,
          gap: range.getBoundingClientRect().left - square.right,
          rem: parseFloat(getComputedStyle(document.documentElement).fontSize) }
      })
      expect(spacing.width).toBeLessThan(6 * spacing.rem)
      expect(spacing.gap).toBeLessThan(1.5 * spacing.rem)
      if (interfaceSize === 150) await page.screenshot({ path: `/tmp/nautionette-chat-row-${theme}-idle.png` })

      await row.hover()
      await expect(menu).toHaveCSS('opacity', '1')
      await expect(menu).toHaveCSS('pointer-events', 'auto')
      await expectActionFits(row, menu)
      await expectFullWidth(row)
      expect((await title.boundingBox()).width).toBeCloseTo(before.width)
      expect((await row.locator('.chat-status').boundingBox()).x).toBeCloseTo(status.x)
      expect((await row.locator('.chat-list-item__trailing').boundingBox()).x).toBeCloseTo(slot.x)
      expect((await row.boundingBox()).height).toBeCloseTo(height)
      await expect(title).toHaveCSS('font-size', fontSize)
      await expect(title).toHaveCSS('font-weight', '400')
      if (interfaceSize === 150) await page.screenshot({ path: `/tmp/nautionette-chat-row-${theme}-hover.png` })

      await page.mouse.move(0, 0)
      await expect(menu).toHaveCSS('opacity', '0')
      expect((await title.boundingBox()).width).toBeCloseTo(before.width)
      expect(await page.locator('.side__list').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    })
  }
}

test('keyboard focus reveals options and an open popover keeps its trigger visible', async ({ page, context }) => {
  await fixture(context)
  await page.goto('/chats')
  const row = chatRow(page)
  const menu = options(page)
  await row.locator('a').focus()
  await expect(menu).toHaveCSS('opacity', '1')
  await expectActionFits(row, menu)
  await page.keyboard.press('Tab')
  await expect(menu).toBeFocused()
  await expect(menu).toHaveAttribute('aria-expanded', 'false')
  await page.keyboard.press('Enter')
  const markUnread = page.getByRole('button', { name: 'Mark as unread', exact: true })
  await expect(markUnread).toBeVisible()
  await markUnread.focus()
  await page.mouse.move(0, 0)
  await expect(menu).toHaveAttribute('aria-expanded', 'true')
  await expect(menu).toHaveCSS('opacity', '1')
  await expectActionFits(row, menu)
  await expect(page).toHaveURL(/\/chats$/)
  await page.keyboard.press('Escape')
  await expect(markUnread).toBeHidden()
  await expect(menu).toBeFocused()
  await expect(menu).toHaveAttribute('aria-expanded', 'false')
  await page.getByRole('button', { name: 'Search workspace', exact: true }).focus()
  await expect(menu).toHaveCSS('opacity', '0')
})

for (const theme of ['orbit', 'daylight', 'denkzeug', 'denkzeug-night']) {
  test(`unread has a steady colored ring independent of the stronger active pulse in ${theme}`, async ({ page, context }) => {
    const state = await fixture(context, { theme })
    state.data.chat.unread = true
    await page.goto('/chats')
    const row = chatRow(page)
    const square = row.locator('.chat-status')
    await expect(row.locator('.row-item__title')).toHaveCSS('font-weight', '600')
    await expect(row.locator('a')).toHaveAccessibleDescription('Inactive · Unread messages')
    await expect(square).toHaveClass(/chat-status--unread/)
    await expect(square).toHaveCSS('outline-style', 'solid')
    await expect(square).not.toHaveCSS('fill', 'none')
    await expect(row.locator('.row-item__unread, circle, .chat-status__lines, .chat-list-item__tree, .chat-list-item__count')).toHaveCount(0)
    await expect(square.locator('rect')).toHaveAttribute('width', '18')
    const unreadColor = await square.evaluate(el => getComputedStyle(el).color)
    state.data.chat.unread = false
    state.data.chat.answering = true
    await page.evaluate(async () => (await import('/src/store.js')).actions.loadChats())
    await expect(row.locator('a')).toHaveAccessibleDescription('Active')
    await expect(row.locator('.row-item__title')).toHaveCSS('font-weight', '400')
    await expect(square).toHaveCSS('outline-style', 'none')
    await expect(square).toHaveCSS('animation-name', 'chat-status-pulse')
    await expect(square).toHaveCSS('animation-duration', '1.8s')
    expect(await square.evaluate(el => getComputedStyle(el).color)).not.toBe(unreadColor)
    state.data.chat.unread = true
    await page.evaluate(async () => (await import('/src/store.js')).actions.loadChats())
    await expect(row.locator('a')).toHaveAccessibleDescription('Active · Unread messages')
    await expect(square).toHaveClass(/chat-status--unread/)
    // Sample both pulse phases deterministically. Only the fill may change: the
    // unread ring, opacity and geometry must remain constant and readable.
    const [bright, dim] = await square.evaluate(el => {
      const animation = el.getAnimations()[0]
      animation.pause()
      const context = document.createElement('canvas').getContext('2d')
      return [0, 900].map(time => {
        animation.currentTime = time
        const style = getComputedStyle(el)
        context.clearRect(0, 0, 1, 1)
        context.fillStyle = style.fill
        context.fillRect(0, 0, 1, 1)
        return { color: [...context.getImageData(0, 0, 1, 1).data].slice(0, 3),
          outline: style.outline, opacity: style.opacity, width: el.getBoundingClientRect().width }
      })
    })
    expect(Math.hypot(...bright.color.map((v, i) => v - dim.color[i]))).toBeGreaterThan(80)
    expect(bright.outline).toBe(dim.outline)
    expect(bright.opacity).toBe('1')
    expect(dim.opacity).toBe('1')
    expect(bright.width).toBe(dim.width)
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await expect(square).toHaveCSS('animation-name', 'none')
    await expect(square).toHaveCSS('outline-style', 'solid')
    await expect(square).not.toHaveCSS('fill', 'none')
    state.data.chat.unread = false
    await page.evaluate(async () => (await import('/src/store.js')).actions.loadChats())
    await expect(square).toHaveCSS('outline-style', 'none')
    await expect(square).toHaveClass(/chat-status--active/)
    await expect(row.locator('.row-item__title')).toHaveCSS('font-weight', '400')
  })
}

async function alignmentFixture (page, context, preferences = {}) {
  await fixture(context, preferences)
  await page.clock.setFixedTime(new Date('2026-11-11T15:00:00Z'))
  const times = ['2026-11-11T13:11:00Z', '2026-11-11T12:27:00Z', '2026-11-11T11:29:00Z',
    '2026-11-11T10:42:00Z', '2026-11-08T10:19:00Z', '2026-10-01T10:19:00Z']
  const chats = []
  for (const [i, count] of [0, 1, 7, 10, 99, 103].entries()) {
    const timestamp = Date.parse(times[i]) / 1000
    const root = { id: `aligned-${i}`, title: i === 1 ? longTitle : `Aligned chat ${i}`,
      created_at: timestamp, updated_at: timestamp, last_activity_at: timestamp, unread: [1, 2, 4].includes(i) }
    chats.push(root)
    for (let child = 0; child < count; child++) chats.push({
      ...root, id: `${root.id}-child-${child}`, title: `Agent ${child}`, delegated_parent_chat_id: root.id,
      unread: false, answering: [1, 3].includes(i) && child === 0
    })
  }
  await context.route('**/api/chats', route => route.fulfill({ json: { chats } }))
  return chats
}

async function expectAlignedMetadata (page) {
  await expect(page.locator('.side__list .chat-list-item').first()).toBeVisible()
  const rows = await page.locator('.side__list .chat-list-item').evaluateAll(elements => elements.map(el => {
    const bounds = selector => {
      const { x, y, width, height } = el.querySelector(selector).getBoundingClientRect()
      return { x, y, width, height }
    }
    return { square: bounds('.chat-status'), slot: bounds('.chat-list-item__status'),
      time: bounds('.row-item__time'), trailing: bounds('.chat-list-item__trailing'), title: bounds('.row-item__title'),
      badge: el.querySelector('.chat-list-item__count') ? bounds('.chat-list-item__count') : null }
  }))
  expect(rows.length).toBeGreaterThan(1)
  for (const row of rows) {
    expect(row.square.x).toBeCloseTo(rows[0].square.x)
    expect(row.square.width).toBeCloseTo(rows[0].square.width)
    expect(row.square.y + row.square.height / 2).toBeCloseTo(row.time.y + row.time.height / 2, 1)
    expect(row.trailing.x).toBeCloseTo(rows[0].trailing.x)
    expect(row.trailing.width).toBeCloseTo(rows[0].trailing.width)
    expect(row.title.width).toBeGreaterThan(0)
    expect(row.title.x + row.title.width).toBeLessThan(row.slot.x)
    if (row.badge) {
      expect(row.badge.x).toBeGreaterThanOrEqual(row.slot.x)
      expect(row.badge.x + row.badge.width).toBeLessThanOrEqual(row.slot.x + row.slot.width + .1)
      expect(row.badge.x + row.badge.width).toBeLessThan(row.trailing.x)
    }
  }
  expect(await page.locator('.side__list').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
}

for (const [width, theme, interfaceSize] of [[1440, 'orbit', 100], [1440, 'daylight', 150], [320, 'orbit', 100], [320, 'daylight', 150]]) {
  test(`squares align across counts and timestamp widths at ${width}px in ${theme} at ${interfaceSize}%`, async ({ page, context }) => {
    await alignmentFixture(page, context, { theme, interfaceSize })
    await page.setViewportSize({ width, height: 1000 })
    await page.goto('/chats')
    await expect(page.locator('.chat-list-item')).toHaveCount(6)
    await expectAlignedMetadata(page)
    const badges = page.locator('.chat-list-item__count')
    await expect(badges).toHaveText(['1', '7', '10', '99', '99+'])
    const large = page.locator('a[href="/chats/aligned-5"]').locator('..')
    await expect(large.getByRole('button', { name: 'Expand agent chats for Aligned chat 5 (103)', exact: true })).toHaveAttribute('title', /^103 agent chats/)
    await expect(badges.first()).toHaveCSS('animation-name', 'none')
    const root = page.locator('a[href="/chats/aligned-1"]').locator('..')
    const before = await root.locator('.row-item__title').boundingBox()
    await root.hover()
    await expectAlignedMetadata(page)
    expect((await root.locator('.row-item__title').boundingBox()).width).toBeCloseTo(before.width)
    await root.getByRole('button', { name: `Expand agent chats for ${longTitle} (1)`, exact: true }).click()
    await expect(page.locator('.chat-list-item')).toHaveCount(7)
    await expectAlignedMetadata(page)
    await expect(page).toHaveURL(/\/chats$/)
    await page.screenshot({ path: `/tmp/chat-row-alignment-${width}-${theme}.png` })
    for (const time of await page.locator('.row-item__time').all()) {
      await expect(time).toHaveCSS('font-variant-numeric', 'tabular-nums')
      expect(await time.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    }
  })
}

test.describe('sidebar clock alignment', () => {
  test.use({ locale: 'en-GB', timezoneId: 'UTC' })

  test('rendered clock digits line up across rows, not just their slots', async ({ page, context }) => {
    await alignmentFixture(page, context)
    await page.goto('/chats')
    const times = page.locator('.side__list .row-item__time')
    await expect(times).toHaveText(['13:11', '12:27', '11:29', '10:42', 'Sun', '01 Oct'])
    await page.evaluate(() => document.fonts.ready)
    const clocks = await times.evaluateAll(elements => elements.slice(0, 4).map(el => {
      const range = document.createRange()
      range.selectNodeContents(el)
      const { left, right } = range.getBoundingClientRect()
      return { left, right }
    }))
    for (const clock of clocks) {
      expect(clock.left).toBeCloseTo(clocks[0].left)
      expect(clock.right).toBeCloseTo(clocks[0].right)
    }
  })
})

test('changing a tree count or removing its last agent never shifts the tile or title', async ({ page, context }) => {
  const chats = await alignmentFixture(page, context)
  await page.goto('/chats')
  const row = page.locator('a[href="/chats/aligned-1"]').locator('..')
  const before = await row.locator('.row-item__title').boundingBox()
  const child = chats.find(chat => chat.delegated_parent_chat_id === 'aligned-1')
  for (let i = 1; i < 10; i++) chats.push({ ...child, id: `new-agent-${i}` })
  await page.evaluate(async () => (await import('/src/store.js')).actions.loadChats())
  await expect(row.locator('.chat-list-item__count')).toHaveText('10')
  await expectAlignedMetadata(page)
  expect((await row.locator('.row-item__title').boundingBox()).width).toBeCloseTo(before.width)
  for (let i = chats.length - 1; i >= 0; i--) if (chats[i].delegated_parent_chat_id === 'aligned-1') chats.splice(i, 1)
  await page.evaluate(async () => (await import('/src/store.js')).actions.loadChats())
  await expect(row.locator('.chat-list-item__count, .chat-status__lines, .chat-list-item__tree')).toHaveCount(0)
  await expectAlignedMetadata(page)
  expect((await row.locator('.row-item__title').boundingBox()).width).toBeCloseTo(before.width)
})

// Playwright exposes native hold/move injection only through Chromium CDP.
// Other engines exercise the same touch handlers with DOM events, then use a
// real touchscreen tap to verify navigation. Do not call CDP in WebKit.
async function touchDriver (context, page, target, browserName) {
  if (browserName === 'chromium') return context.newCDPSession(page)
  return {
    send: (_, { type, touchPoints }) => target.evaluate((element, { type, touchPoints }) => {
      const event = new Event({ touchStart: 'touchstart', touchMove: 'touchmove', touchEnd: 'touchend', touchCancel: 'touchcancel' }[type], { bubbles: true, cancelable: true })
      const touches = touchPoints.map((point, identifier) => ({ ...point, identifier, target: element, clientX: point.x, clientY: point.y, pageX: point.x + scrollX, pageY: point.y + scrollY }))
      Object.defineProperty(event, 'touches', { value: touches })
      Object.defineProperty(event, 'changedTouches', { value: touches })
      element.dispatchEvent(event)
    }, { type, touchPoints })
  }
}

test.describe('touch actions', () => {
  test.use({ hasTouch: true })
  test('tree badges share the standalone tile column on touch at 150%', async ({ page, context }) => {
    await alignmentFixture(page, context, { interfaceSize: 150 })
    await page.setViewportSize({ width: 320, height: 1000 })
    await page.goto('/chats')
    await expectAlignedMetadata(page)
    for (const toggle of await page.locator('.chat-list-item__tree').all()) {
      const box = await toggle.boundingBox()
      expect(box.width).toBeGreaterThanOrEqual(44)
      expect(box.height).toBeGreaterThanOrEqual(44)
    }
  })
  for (const side of ['left', 'right']) {
    test(`two-line tree controls stay aligned and tappable with the tile on the ${side}`, async ({ page, context }) => {
      const chats = await alignmentFixture(page, context, { chatStatusPosition: side, chatRowLayout: 'details' })
      chats.forEach(chat => { chat.workspace_file_count = 5 })
      await page.setViewportSize({ width: 390, height: 900 })
      await page.goto('/chats')
      const list = chatRow(page)
      await expect(list).toHaveCount(6)
      const metrics = await list.evaluateAll(rows => rows.map(row => {
        const box = selector => row.querySelector(selector)?.getBoundingClientRect()
        const square = box('.chat-status'), time = box('.row-item__time'), tree = box('.chat-list-item__tree')
        return { squareX: square.x, squareY: square.y + square.height / 2, timeY: time.y + time.height / 2,
          treeHeight: tree?.height, treeWidth: tree?.width }
      }))
      for (const row of metrics) {
        expect(row.squareX).toBeCloseTo(metrics[0].squareX)
        expect(row.squareY).toBeCloseTo(row.timeY)
        if (row.treeWidth) {
          expect(row.treeWidth).toBeGreaterThanOrEqual(44)
          expect(row.treeHeight).toBeGreaterThanOrEqual(44)
        }
      }
      const row = page.locator('a[href="/chats/aligned-1"]').locator('..')
      await row.getByRole('button', { name: /^Expand agent chats/ }).tap()
      await expect(list).toHaveCount(7)
      await expect(page).toHaveURL(/\/chats$/)
    })
  }

  test('quick taps navigate, scrolling and cancelled holds do not open actions', async ({ page, context, browserName }) => {
    await fixture(context)
    await page.setViewportSize({ width: 390, height: 900 })
    await page.goto('/chats')
    const link = chatRow(page).locator('a')
    const box = await link.boundingBox()
    const client = await touchDriver(context, page, link, browserName)
    const point = { x: box.x + 30, y: box.y + box.height / 2 }
    const markUnread = page.getByRole('button', { name: 'Mark as unread', exact: true })
    await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] })
    await client.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ ...point, y: point.y + 60 }] })
    await page.waitForTimeout(400) // Beyond Quasar's 300ms hold threshold.
    await client.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
    await expect(markUnread).toBeHidden()
    await expect(page).toHaveURL(/\/chats$/)
    await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] })
    await client.send('Input.dispatchTouchEvent', { type: 'touchCancel', touchPoints: [] })
    await page.waitForTimeout(400)
    await expect(markUnread).toBeHidden()
    await link.tap()
    await expect(page).toHaveURL(/\/chats\/alpha$/)
    await expect(markUnread).toBeHidden()
  })

  test('mobile keyboard users can reveal the button or open actions from the link', async ({ page, context, browserName }) => {
    await fixture(context)
    await page.setViewportSize({ width: 390, height: 900 })
    await page.goto('/chats')
    await chatRow(page).locator('a').focus()
    await page.keyboard.press('Shift+F10')
    await expect(page.getByRole('button', { name: 'Mark as unread', exact: true })).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.locator('.q-menu')).toHaveCount(0)
    await expect(chatRow(page).locator('a')).toBeFocused()
    // WebKit's default Tab traversal excludes buttons; Option+Tab includes them.
    await page.keyboard.press(browserName === 'webkit' ? 'Alt+Tab' : 'Tab')
    await expect(options(page)).toBeFocused()
    await expect(options(page)).toHaveCSS('opacity', '1')
    await expectActionFits(chatRow(page), options(page))
    await page.keyboard.press('Enter')
    await expect(page.getByRole('button', { name: 'Mark as unread', exact: true })).toBeVisible()
    await expect(page).toHaveURL(/\/chats$/)
  })

  for (const width of [390, 1440]) {
    test(`long press replaces dots without navigating at ${width}px`, async ({ page, context, browserName }) => {
      await fixture(context, { interfaceSize: 150 })
      await page.setViewportSize({ width, height: 900 })
      await page.goto('/chats')
      const row = chatRow(page)
      const menu = options(page)
      await expect(menu).toHaveCSS('opacity', '0')
      await expect(menu).toHaveCSS('pointer-events', 'none')
      await expect(row.locator('.row-item__time')).toBeVisible()
      await expectFullWidth(row)
      await page.screenshot({ path: `/tmp/nautionette-chat-row-touch-${width}-idle.png` })
      const box = await row.locator('a').boundingBox()
      expect(box.height).toBeGreaterThanOrEqual(44)
      const client = await touchDriver(context, page, row.locator('a'), browserName)
      await client.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: box.x + 30, y: box.y + box.height / 2 }] })
      await expect(page.getByRole('button', { name: 'Mark as unread', exact: true })).toBeVisible()
      await client.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] })
      await expect(page.getByRole('button', { name: 'Mark as unread', exact: true })).toBeVisible()
      await page.screenshot({ path: `/tmp/nautionette-chat-row-touch-${width}.png` })
      await expect(page).toHaveURL(/\/chats$/)
      expect(await page.locator('.side__list').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    })
  }
})
