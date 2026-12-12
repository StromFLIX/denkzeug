import { test, expect } from './account-fixture.js'
import { searchWorkspace, workspaceSearch } from './helpers.js'
import { mockDesign } from './design-fixture.js'
import { SETTINGS_GROUPS, SETTINGS_SECTIONS } from '../src/settings-registry.js'
import { THEMES } from '../src/themes.js'
import { PREFERENCES_KEY } from '../src/preferences-schema.js'

const body = page => page.locator('.settings__body')
const index = page => page.getByRole('navigation', { name: 'All settings' })
const rail = page => page.getByRole('navigation', { name: 'Settings categories' })
const heading = (page, name) => page.getByRole('heading', { name, exact: true, level: 1 })

for (const width of [1440, 390]) {
  test(`the index groups every category and shows device scope at ${width}px`, async ({ page, context }, testInfo) => {
    await mockDesign(context)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/settings')
    const navigation = width > 900 ? rail(page) : index(page)
    if (width > 900) await expect(index(page)).toBeHidden()
    else await expect(rail(page)).toBeHidden()
    for (const label of SETTINGS_GROUPS) {
      const group = navigation.locator('section').filter({ has: page.getByRole('heading', { name: label, exact: true }) })
      await expect(group.getByRole('heading')).toHaveCSS('text-transform', 'none')
      const keys = SETTINGS_SECTIONS.filter(section => section.group === label).map(section => section.key)
      await expect(group.getByRole('link')).toHaveCount(keys.length)
      for (const key of keys) await expect(group.locator(`a[href="/settings/${key}"]`)).toHaveCount(1)
    }
    await navigation.getByRole('link', { name: 'Device preferences', exact: true }).click()
    await expect(heading(page, 'Device preferences')).toBeFocused()
    await expect(page.getByText('Changes save automatically on this device.')).toBeVisible()
    expect(await body(page).evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    await page.screenshot({ path: testInfo.outputPath(`settings-workspace-${width}.png`) })
  })

  test(`search preserves drafts and focuses context compaction at ${width}px`, async ({ page, context }) => {
    const state = await mockDesign(context)
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/settings/general#subagent-limits')
    const depth = page.getByLabel('Maximum depth', { exact: true })
    await expect(depth).toBeEnabled()
    await depth.fill('7')
    const search = await searchWorkspace(page, 'settings', 'devices sessions')
    const dialog = workspaceSearch(page)
    await expect(dialog.getByRole('option', { name: 'Devices & sessions' })).toContainText('Profile & security › Devices & sessions')
    await search.press('Escape')
    await expect(depth).toHaveValue('7')
    await searchWorkspace(page, 'settings', 'conversation memory')
    await dialog.getByRole('option', { name: 'Context compaction', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Context compaction', exact: true, level: 2 })).toBeFocused()
    await expect(page.getByRole('checkbox', { name: 'Automatic compaction' })).toBeVisible()
    await expect(depth).toHaveValue('7')
    expect(state.writes).toEqual([])
  })
}

for (const mode of ['light', 'dark']) {
  test(`settings use the ${mode} theme tokens`, async ({ page, context }) => {
    await mockDesign(context)
    const theme = THEMES.find(theme => theme.mode === mode)
    await page.goto('/settings/appearance/themes')
    await page.getByRole('button', { name: `${theme.name} theme`, exact: true }).click()
    await page.goto('/settings/general')
    await expect(page.locator('html')).toHaveCSS('color-scheme', mode)
    const colors = await page.locator('.settings__rail').evaluate(el => {
      const probe = document.createElement('span')
      probe.style.color = 'var(--surface-panel)'
      el.appendChild(probe)
      const colors = [getComputedStyle(el).backgroundColor, getComputedStyle(probe).color]
      probe.remove()
      return colors
    })
    expect(colors[0]).toBe(colors[1])
    await expect(heading(page, 'Chat defaults')).toBeVisible()
  })
}

test('desktop rail expands the current branch and scrolls independently', async ({ page, context }) => {
  await mockDesign(context)
  await page.setViewportSize({ width: 1440, height: 550 })
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto('/settings/storage/limits')
  const current = rail(page).getByRole('link', { name: 'Limits & retention', exact: true })
  await expect(current).toHaveAttribute('aria-current', 'page')
  await expect(current).toBeInViewport({ ratio: 1 })
  await rail(page).evaluate(el => { el.scrollTop = 0 })
  await expect(current).not.toBeInViewport()
  expect(await body(page).evaluate(el => el.scrollTop)).toBe(0)
  await rail(page).getByRole('link', { name: 'Agents & models', exact: true }).click()
  await expect(rail(page).getByRole('link', { name: 'Model providers', exact: true })).toHaveCount(0)
  await page.getByRole('navigation', { name: 'Agents & models pages' }).getByRole('link', { name: /^Model providers/ }).click()
  await expect(page.getByRole('navigation', { name: 'Agents & models pages' })).toHaveCount(0)
  await expect(rail(page).getByRole('link', { name: 'Model providers', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(current).toHaveCount(0)
  expect(errors).toEqual([])
})

test.describe('touch settings', () => {
  test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } })
  test('index → category → destination, then labelled Back restores the invoking row', async ({ page, context }, testInfo) => {
    await mockDesign(context)
    await page.goto('/settings')
    const category = index(page).getByRole('link', { name: 'Agents & models', exact: true })
    await expect(rail(page)).toBeHidden()
    await category.scrollIntoViewIfNeeded()
    const scroll = await body(page).evaluate(el => el.scrollTop)
    await category.tap()
    await expect(heading(page, 'Agents & models')).toBeFocused()
    const child = page.getByRole('navigation', { name: 'Agents & models pages' }).getByRole('link', { name: /^Model providers/ })
    await expect(child).toBeVisible()
    await child.tap()
    await expect(page).toHaveURL('/settings/agents/providers')
    await expect(heading(page, 'Model providers')).toBeFocused()
    await expect(page.getByRole('combobox', { name: 'Agents & models view' })).toHaveCount(0)
    await page.screenshot({ path: testInfo.outputPath('mobile-model-providers.png') })
    await page.getByRole('button', { name: 'Back to Agents & models' }).tap()
    await expect(child).toBeFocused()
    await page.getByRole('button', { name: 'Back to Settings' }).tap()
    await expect(category).toBeFocused()
    expect(await body(page).evaluate(el => el.scrollTop)).toBeGreaterThanOrEqual(scroll)
  })

  test('short viewport at 150% keeps search and the parent control in reach', async ({ page, context }) => {
    await mockDesign(context)
    await context.addInitScript(key => localStorage.setItem(key, JSON.stringify({ interfaceSize: 150 })), PREFERENCES_KEY)
    await page.setViewportSize({ width: 320, height: 520 })
    await page.goto('/settings/account#account-password')
    await expect(heading(page, 'Password')).toBeVisible()
    const back = page.getByRole('button', { name: 'Back to Profile & security', exact: true })
    await expect(back).toBeInViewport({ ratio: 1 })
    expect((await back.boundingBox()).height).toBeGreaterThanOrEqual(44)
    const search = await searchWorkspace(page, 'settings')
    await expect(search).toBeFocused()
    await search.press('Escape')
    expect(await body(page).evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  })
})
