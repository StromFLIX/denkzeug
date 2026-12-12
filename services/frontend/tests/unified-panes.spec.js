import { test, expect } from './account-fixture.js'
import { mockDesign } from './design-fixture.js'
import { PREFERENCES_KEY } from '../src/preferences-schema.js'

for (const { width, scale, theme } of [
  { width: 1280, scale: 125, theme: 'denkzeug' },
  { width: 768, scale: 150, theme: 'denkzeug-night' },
  { width: 390, scale: 125, theme: 'denkzeug' },
  { width: 320, scale: 150, theme: 'denkzeug-night' }
]) {
  test(`shared pane hierarchy at ${width}px / ${scale}% in ${theme}`, async ({ context, page }, info) => {
    await context.addInitScript(({ key, scale, theme }) => {
      if (window === window.top) localStorage.setItem(key, JSON.stringify({ interfaceSize: scale, theme }))
    }, { key: PREFERENCES_KEY, scale, theme })
    await page.setViewportSize({ width, height: 844 })
    await mockDesign(context)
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
    expect(await inset(heading('Morning digest'))).toBe(await inset(page.getByRole('heading', { name: 'Schedule', exact: true })))
    await check('Morning digest', 'workflow')

    await page.goto('/workflows/digest/runs/sample-run')
    await expect(page.getByText('Completed', { exact: true })).toBeVisible()
    const times = page.locator('.facts').first().locator('div:nth-child(n+2) > dd')
    const clock = await page.evaluate(() => [20, 28].map(second => new Date(`2023-11-14T22:13:${second}Z`).toLocaleString()))
    await expect(times).toHaveText(clock)
    await expect(page.getByRole('heading', { name: 'Result', exact: true })).toBeVisible()
    await check('Morning digest run', 'run')
    await page.getByRole('link', { name: 'Open workflow chat' }).click()
    await check('Design review', 'chat')
    await page.getByRole('tab', { name: 'Workspace', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'No outputs yet' })).toBeVisible()

    await page.goto('/settings/workspace')
    await check('Device preferences', 'settings')
    await page.getByText('On this page', { exact: true }).click()
    await page.getByRole('link', { name: 'Animations', exact: true }).click()
    await expect(page).toHaveURL(/#workspace-animations$/)
    await expect(page.locator('.preference-jumps')).not.toHaveAttribute('open', '')
  })
}
