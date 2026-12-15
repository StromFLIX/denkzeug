import { test, expect } from './account-fixture.js'
import { mockDesign } from './design-fixture.js'
import { PREFERENCES_KEY } from '../src/preferences-schema.js'

for (const { width, scale, theme } of [
  { width: 3440, scale: 125, theme: 'denkzeug' },
  { width: 3440, scale: 150, theme: 'denkzeug-night' },
  { width: 1920, scale: 125, theme: 'denkzeug' },
  { width: 1280, scale: 125, theme: 'denkzeug' },
  { width: 1000, scale: 150, theme: 'denkzeug-night' },
  { width: 768, scale: 150, theme: 'denkzeug-night' },
  { width: 390, scale: 125, theme: 'denkzeug' },
  { width: 320, scale: 150, theme: 'denkzeug-night' }
]) {
  test(`shared pane hierarchy at ${width}px / ${scale}% in ${theme}`, async ({ context, page }, info) => {
    await context.addInitScript(({ key, scale, theme }) => {
      if (window === window.top) localStorage.setItem(key, JSON.stringify({ interfaceSize: scale, theme, sideWidth: 560 }))
    }, { key: PREFERENCES_KEY, scale, theme })
    await page.setViewportSize({ width, height: 844 })
    const fixture = await mockDesign(context)
    fixture.data.messages[0].content = 'What did we decide in the review?'
    fixture.data.messages[1].content = '## Review notes\n\nWe agreed that the sidebar should stay in the same place when switching views. Long replies should stay easy to read, even when the chat has enough room for wide tables, code, and previews.'
    const run = { workflow: 'digest', workflow_id: 'sample-run', status: 'completed', trigger: 'manual', created_at: 1700000000, result: 'Digest sent.' }
    await page.route('**/api/runs/sample-run', route => route.fulfill({ json: { run, chat_id: 'alpha', temporal: {
      status: 'COMPLETED', start_time: '2023-11-14T22:13:20Z', close_time: '2023-11-14T22:13:28Z'
    } } }))
    const heading = name => page.getByRole('heading', { level: 1, name, exact: true })
    const check = async (name, shot) => {
      await expect(heading(name)).toHaveCSS('font-size', `${24 * scale / 100}px`)
      await expect(heading(name)).toHaveCSS('font-weight', '650')
      expect(await page.locator('.shell__main').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
      await page.screenshot({ path: info.outputPath(`${shot}.png`) })
    }

    await page.goto('/workflows/digest')
    await expect(page.getByRole('heading', { name: 'Schedule', exact: true })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'No runs yet' })).toBeVisible()
    const inset = async locator => locator.evaluate(el => Math.round(el.getBoundingClientRect().left))
    const bounds = locator => locator.evaluate(el => {
      const { left, right, width } = el.getBoundingClientRect()
      return { left, right, width }
    })
    const search = page.getByRole('button', { name: 'Search workspace', exact: true })
    const checkSearch = async article => {
      await expect(search).toBeVisible()
      // On wide screens the header has enough room to follow both article gutters.
      if (width < 3440) return
      const [bar, content] = await Promise.all([bounds(search), bounds(article)])
      expect(bar.left).toBeCloseTo(content.left, 0)
      expect(bar.right).toBeCloseTo(content.right, 0)
      expect(bar.width).toBeLessThanOrEqual(54 * 16 * scale / 100)
    }
    if (width > 900) await checkSearch(page.getByRole('navigation', { name: 'Workflow views' }))
    expect(await inset(heading('Morning digest'))).toBe(await inset(page.getByRole('heading', { name: 'Schedule', exact: true })))
    await check('Morning digest', 'workflow')
    const sidebar = page.locator('.shell__side')
    const workflowInset = await inset(heading('Morning digest'))
    const workflowTitle = await heading('Morning digest').boundingBox()
    const sidebarBackground = width > 900 ? await sidebar.evaluate(el => getComputedStyle(el).backgroundColor) : ''
    const navigationSize = `${14 * scale / 100}px`
    if (width > 900) await expect(sidebar.locator('.row-item__title').first()).toHaveCSS('font-size', navigationSize)

    await page.goto('/workflows/digest/runs/sample-run')
    await expect(page.getByText('Completed', { exact: true })).toBeVisible()
    const times = page.locator('.facts').first().locator('div:nth-child(n+2) > dd')
    const clock = await page.evaluate(() => [20, 28].map(second => new Date(`2023-11-14T22:13:${second}Z`).toLocaleString()))
    await expect(times).toHaveText(clock)
    await expect(page.getByRole('heading', { name: 'Result', exact: true })).toBeVisible()
    await check('Morning digest run', 'run')
    if (width > 900) await checkSearch(page.getByRole('navigation', { name: 'Run views' }))
    await page.getByRole('link', { name: 'Open workflow chat' }).click()
    await check('Design review', 'chat')
    const chatRailTitle = width > 900 ? await page.locator('.side__title').boundingBox() : null
    if (width > 900) {
      await expect(sidebar.locator('.row-item__title').first()).toHaveCSS('font-size', navigationSize)
      const chatTitle = await heading('Design review').boundingBox()
      expect(chatTitle.x).toBeCloseTo(workflowTitle.x, 0)
      expect(chatTitle.y).toBeCloseTo(workflowTitle.y, 0)
    }
    const chatPane = page.locator('.thread')
    const [tabs, transcript, composer, outgoing, prose] = await chatPane.evaluate(el => [
      '.thread__tabs', '.thread__inner', '.thread__foot .composer', '.msg--user .bubble', '.msg--assistant .bubble__body p'
    ].map(selector => {
      const { left, right, width } = el.querySelector(selector).getBoundingClientRect()
      return { left, right, width }
    }))
    if (width > 900) await checkSearch(chatPane.locator('.thread__foot .composer'))
    expect(transcript.left).toBeCloseTo(tabs.left, 0)
    expect(composer.left).toBeCloseTo(tabs.left, 0)
    expect(composer.right).toBeCloseTo(tabs.right, 0)
    // Native scrollbars may reserve a few pixels in the transcript only.
    expect(Math.abs(outgoing.right - composer.right)).toBeLessThanOrEqual(10)
    if (width > 1280) expect(prose.width).toBeLessThan(transcript.width);
    await page.getByRole('tab', { name: 'Workspace', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'No outputs yet' })).toBeVisible()

    await page.goto('/settings/workspace')
    await check('Device preferences', 'settings')
    if (width > 900) await checkSearch(page.locator('.settings__inner'))
    const compactSettings = width <= 900 || (width <= 1024 && scale >= 150)
    if (!compactSettings) {
      const settingsRail = page.getByRole('complementary', { name: 'Settings sidebar' })
      await expect(settingsRail).toHaveCSS('background-color', sidebarBackground)
      await expect(settingsRail).toHaveCSS('width', '560px')
      expect(await inset(heading('Device preferences'))).toBe(workflowInset)
      const railTitle = await settingsRail.getByRole('link', { name: 'Settings index' }).boundingBox()
      expect(railTitle.x).toBeCloseTo(chatRailTitle.x, 0)
      expect(railTitle.y).toBeCloseTo(chatRailTitle.y, 0)
    }
    await page.getByText('On this page', { exact: true }).click()
    await page.getByRole('link', { name: 'Animations', exact: true }).click()
    await expect(page).toHaveURL(/#workspace-animations$/)
    await expect(page.locator('.preference-jumps')).not.toHaveAttribute('open', '')
    await page.goto('/settings')
    await expect(page.getByRole('button', { name: 'Search settings', exact: true })).toHaveCount(1)
    if (compactSettings) {
      const links = page.locator('.settings__index .settings-link-row__copy')
      await expect(links.first()).toHaveCSS('font-size', navigationSize)
    } else {
      const settingsRail = page.getByRole('complementary', { name: 'Settings sidebar' })
      await expect(settingsRail.getByRole('button', { name: 'Search settings', exact: true })).toBeVisible()
      await expect(settingsRail.getByRole('link', { name: 'Agents & models', exact: true })).toHaveCSS('font-size', navigationSize)
    }
    await check('Settings', 'settings-index')
    if (!compactSettings) {
      await page.goto('/settings/agents/providers')
      const settingsRail = page.getByRole('complementary', { name: 'Settings sidebar' })
      await expect(settingsRail.getByRole('link', { name: 'Model providers', exact: true })).toHaveCSS('font-size', navigationSize)
      await expect(settingsRail.getByRole('heading', { name: 'Build & connect' })).toHaveCSS('font-size', `${12 * scale / 100}px`)
      await page.screenshot({ path: info.outputPath('settings-branch.png') })
    }
  })
}
