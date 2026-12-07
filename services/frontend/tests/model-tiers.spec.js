import { test, expect } from './account-fixture.js'
import { mockDesign } from './design-fixture.js'

async function setup(context, { unqualified = false } = {}) {
  const state = await mockDesign(context)
  const keys = ['cheap', 'general', 'smart', 'genius']
  const levels = keys.map((key, i) => ({ key, name: ['Basic', 'General', 'Smart', 'Genius'][i], min_score: [0, 20, 40, 90][i] }))
  const models = levels.flatMap((level, i) => Array.from({ length: 4 }, (_, j) => ({
    id: `copilot/model-${i}-${j}`, name: ['Compact', 'Everyday', 'Reasoner', 'Research'][i] + ` ${j + 1}`,
    tier: keys[Math.min(i, 2)], intelligence_index: 8 + i * 15 + j * 2,
    usd_per_100_requests: (i + 1) ** 2 * 0.65 + j * 0.25,
    openrouter_usd_per_100_requests: (i + 1) ** 2 * 0.72 + j * 0.28,
    tokens_per_100_requests: { input: 800000, cache_read: 4200000, cache_write: 100000, output: 45000 + j * 60000, reasoning: j * 40000, total: 5145000 + j * 60000 },
    cost_source: 'workspace_and_openrouter_tokens',
    composite_usd_per_million: (i + 1) ** 2 * 0.12 + j * 0.03,
    input_usd_per_million: 0.1, output_usd_per_million: 0.5, pareto_frontier: j === 3
  })))
  if (unqualified) { levels[0].min_score = 10; models[0].tier = null }
  const tiers = Object.fromEntries(levels.map(level => {
    const items = models.filter(m => m.intelligence_index >= level.min_score)
    return [level.key, { tier: level.key, label: level.name, min_score: level.min_score,
      available: !!items.length, disabled_reason: items.length ? null : 'unmapped', dominated_by: [],
      count: items.length, models: items, primary: items[0] }]
  }))
  const providers = { copilot: { integration: 'copilot', label: 'GitHub Copilot', available_tiers: keys.slice(0, 3), tiers } }
  state.catalog.model_tiers = levels.slice(0, 3).map(level => ({
    id: `tier:copilot:${level.key}`, integration: 'copilot', gateway: 'GitHub Copilot', tier: level.key,
    tier_label: level.name, name: `${level.name} (GitHub Copilot)`, primary_name: tiers[level.key].primary.name,
    benchmark_reasoning_effort: level.key === 'cheap' ? null : 'max',
    automatic_reasoning_effort: level.key === 'smart' ? 'max' : null,
    reasoning_efforts: { cheap: [], general: ['low', 'medium'], smart: ['low', 'medium', 'high', 'max'] }[level.key],
    usd_per_100_requests: tiers[level.key].primary.usd_per_100_requests
  }))
  const data = { ready: true, models, providers, levels, tier_labels: Object.fromEntries(levels.map(l => [l.key, l.name])),
    failover: { sticky_enabled: true, sticky_minutes: 60 },
    fetched_at: Date.now() / 1000, next_refresh_at: Date.now() / 1000 + 86400,
    usage: { source: 'usage', requests: 200, tokens: { total: 1000000 }, days: 30,
      weights: { input: 0.9, output: 0.1, cache_read: 0, cache_write: 0 },
      cost_basis: 'workspace_and_openrouter_tokens',
      prompt_per_100_requests: { input: 800000, cache_read: 4200000, cache_write: 100000, total: 5100000 } },
    stats: { excluded_batch: 37, excluded_unscored: 364, with_request_tokens: 16, with_openrouter_request_cost: 16 },
    clusters: levels.map(level => ({ tier: level.key, label: level.name, min_score: level.min_score, count: tiers[level.key].count })) }
  await context.route('**/api/model-tiers', route => route.fulfill({ json: data }))
  await context.route('**/api/model-tiers/settings', async route => {
    const body = route.request().postDataJSON()
    if (body.levels) {
      data.levels = body.levels
      data.tier_labels = Object.fromEntries(body.levels.map(l => [l.key, l.name]))
      data.clusters.forEach((cl, i) => { cl.label = body.levels[i].name; cl.min_score = body.levels[i].min_score })
    }
    if (body.failover) {
      data.failover = { ...data.failover, ...body.failover }
    }
    await route.fulfill({ json: data })
  })
  return state
}

for (const width of [1440, 390]) {
  test(`calm level layout and collapsed provider details at ${width}px`, async ({ page, context }, testInfo) => {
    await setup(context)
    await page.setViewportSize({ width, height: 1000 })
    await page.goto('/settings/model-tiers/overview')
    await expect(page.getByRole('heading', { name: 'Model tiers overview', exact: true })).toBeVisible()
    await expect(page.getByText('No matched models')).toBeVisible()
    const provider = page.locator('.tiers__provider')
    await expect(provider.locator('.tiers__chain')).toHaveCount(3)
    await expect(provider.locator('.tiers__chain').first()).not.toBeVisible()
    await provider.locator('summary').first().click()
    await expect(provider.locator('.tiers__chain').first()).toBeVisible()
    await provider.locator('summary').first().click()
    expect(await page.locator('.settings__body').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    await page.screenshot({ path: testInfo.outputPath(`model-levels-provider-${width}.png`) })
    await page.locator('.settings__body').evaluate(el => { el.scrollTop = 0 })
    await page.screenshot({ path: testInfo.outputPath(`model-levels-${width}.png`) })
    // Theme colors must resolve, rather than falling back to black SVG dots.
    const fill = await page.locator('.tiers__point circle').last().evaluate(el => getComputedStyle(el).fill)
    expect(fill).not.toBe('rgb(0, 0, 0)')
  })
}

for (const width of [1440, 390]) {
  test(`tier and supported reasoning can be chosen together at ${width}px`, async ({ page, context }, testInfo) => {
    const state = await setup(context)
    await page.setViewportSize({ width, height: 1000 })
    await page.goto('/settings/general')
    await page.locator('#default-input-model').click()
    const levels = page.getByRole('region', { name: 'GitHub Copilot smartness levels' })
    await expect(levels).toBeVisible()
    await expect(levels.getByRole('button', { name: /Genius/ })).toHaveCount(0)
    await expect(levels.getByRole('button')).toHaveCount(3)
    await expect(levels.getByRole('button', { name: 'Basic Provider default' })).toBeVisible()
    await expect(levels.getByRole('button', { name: 'General Provider default' })).toHaveAttribute('title', /Benchmarked at Max, which this route doesn’t advertise/)
    const smart = levels.getByRole('button', { name: 'Smart Max reasoning' })
    await expect(smart).toBeVisible()
    expect(await levels.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    await smart.press('Enter')
    const effortPanel = page.getByRole('region', { name: 'Reasoning for Smart' })
    const automatic = effortPanel.getByRole('button', { name: 'Automatic (Max)', exact: true })
    await expect(automatic).toBeFocused()
    await expect(effortPanel.locator('.picker__effort')).toHaveText(['Automatic (Max)', 'Low', 'Medium', 'High', 'Max'])
    await expect(effortPanel).toContainText('Benchmarked at Max. Other efforts may perform differently.')
    await expect(effortPanel).toBeInViewport({ ratio: 1 })
    await expect(page.locator('.q-menu.picker')).toHaveCSS('opacity', '1')
    await effortPanel.screenshot({ path: testInfo.outputPath('tier-reasoning.png') })
    const save = page.getByRole('button', { name: 'Save changes', exact: true })
    await expect(save).toBeDisabled()
    await effortPanel.getByRole('button', { name: 'Back to models' }).click()
    await expect(smart).toBeFocused()
    await levels.getByRole('button', { name: 'General Provider default' }).click()
    const general = page.getByRole('region', { name: 'Reasoning for General' })
    await expect(general.getByRole('button', { name: 'Provider default', exact: true })).toBeVisible()
    await expect(general.getByRole('button', { name: /^(Max|High)$/ })).toHaveCount(0)
    await page.keyboard.press('Escape')
    const model = page.locator('#default-input-model')
    await expect(model).toBeFocused()
    await expect(save).toBeDisabled()
    expect(state.writes).toEqual([])

    await model.click()
    await smart.click()
    const reasoning = page.getByLabel('Default reasoning', { exact: true })
    await effortPanel.getByRole('button', { name: 'Medium', exact: true }).click()
    await expect(effortPanel).toHaveCount(0)
    await expect(reasoning).toContainText('Medium')
    await save.click()
    await expect.poll(() => state.writes.at(-1)).toMatchObject({ default_model: 'tier:copilot:smart', default_reasoning_effort: 'medium' })
    await model.click()
    await levels.getByRole('button', { name: 'Smart Medium reasoning' }).click()
    await expect(effortPanel.getByRole('button', { name: 'Medium', exact: true })).toBeFocused()
    await automatic.click()
    await save.click()
    await expect.poll(() => state.writes.at(-1)).toMatchObject({ default_reasoning_effort: null })
    await expect(reasoning).toContainText('Automatic (Max)')
  })
}

test('changing the default tier preserves the explicitly selected effort even if its value is unchanged', async ({ page, context }) => {
  const state = await setup(context)
  state.settings.default_reasoning_effort = 'low'
  await page.goto('/settings/general')
  await page.locator('#default-input-model').click()
  await page.getByRole('button', { name: 'General Provider default' }).click()
  await page.getByRole('region', { name: 'Reasoning for General' }).getByRole('button', { name: 'Low', exact: true }).click()
  await page.getByRole('button', { name: 'Save changes', exact: true }).click()
  await expect.poll(() => state.writes.at(-1)).toMatchObject({ default_model: 'tier:copilot:general', default_reasoning_effort: 'low' })
})

test('a tier without advertised efforts is selected in one step', async ({ page, context }) => {
  const state = await setup(context)
  await page.goto('/settings/general')
  await page.locator('#default-input-model').click()
  await page.getByRole('button', { name: 'Basic Provider default' }).click()
  await expect(page.getByPlaceholder('Search models')).toHaveCount(0)
  await expect(page.getByLabel('Default reasoning', { exact: true })).toBeDisabled()
  await page.getByRole('button', { name: 'Save changes', exact: true }).click()
  await expect.poll(() => state.writes.at(-1)).toMatchObject({ default_model: 'tier:copilot:cheap' })
})

test('workflow self-healing saves the selected tier and effort together', async ({ page, context }) => {
  const state = await setup(context)
  const model = 'tier:copilot:smart'
  let saved
  await context.route('**/api/workflows/digest/settings', async route => {
    saved = route.request().postDataJSON()
    Object.assign(state.workflow.settings, saved)
    await route.fulfill({ json: state.workflow.settings })
  })
  await page.goto('/workflows/digest?tab=Settings')
  const section = page.locator('#workflow-self-healing')
  await section.getByLabel('Enable self-healing on failure').check()
  await section.getByRole('button', { name: /Agent default/ }).click()
  await page.getByRole('button', { name: 'Smart Max reasoning' }).click()
  await page.getByRole('region', { name: 'Reasoning for Smart' }).getByRole('button', { name: 'High', exact: true }).click()
  await expect(section.getByLabel('Self-healing reasoning level')).toContainText('High')
  await section.getByRole('button', { name: 'Save self-healing' }).click()
  await expect.poll(() => saved?.self_healing).toMatchObject({ enabled: true, model, reasoning_effort: 'high' })
})

test('below-minimum reference points keep theme colors and explain ineligibility', async ({ page, context }) => {
  await setup(context, { unqualified: true })
  await page.goto('/settings/model-tiers/overview')
  const point = page.getByRole('button', { name: /Compact 1, Below minimum level/ })
  await point.focus()
  await expect(page.getByText('Below minimum', { exact: true })).toBeVisible()
  const colors = await point.locator('circle').last().evaluate(el => ({ fill: getComputedStyle(el).fill,
    expected: getComputedStyle(document.documentElement).getPropertyValue('--text-dim').trim() }))
  expect(colors.fill).not.toBe('rgb(0, 0, 0)')
})

test('names and intelligence minimums are editable without another catalog fetch', async ({ page, context }) => {
  await setup(context)
  await page.goto('/settings/model-tiers/levels')
  await page.locator('#level-name-2').fill('Deep')
  await page.locator('#level-score-2').fill('45')
  await page.getByRole('button', { name: 'Save levels', exact: true }).click()
  await expect(page.getByText('Levels saved', { exact: true })).toBeVisible()
  await expect(page.locator('#level-score-2')).toHaveValue('45')
  await page.goto('/settings/model-tiers/overview')
  await expect(page.locator('.tiers__breakpoint').filter({ hasText: 'Deep ≥ 45' })).toHaveCount(1)
})

test('chart and fallback chain surface 100-request cost and output verbosity', async ({ page, context }) => {
  await setup(context)
  await page.goto('/settings/model-tiers/overview')
  await expect(page.getByRole('heading', { name: 'Intelligence vs. cost per 100 requests', exact: true })).toBeVisible()
  await expect(page.getByText('Estimated cost (USD / 100 requests, log scale)')).toBeVisible()

  const point = page.getByRole('button', { name: /Reasoner 4, Smart level/ })
  await point.focus()
  const inspector = page.locator('.tiers__inspector')
  await expect(inspector).toContainText('100 req')
  await expect(inspector).toContainText('Avg output')
  await expect(inspector).toContainText('OpenRouter')

  const provider = page.locator('.tiers__provider')
  await provider.locator('summary').first().click()
  await expect(provider.locator('.tiers__chain').first()).toContainText('/100 req')
  await expect(provider.locator('.tiers__chain').first()).toContainText('out/req')
})

test('session failover toggle and window are editable in model tiers settings', async ({ page, context }) => {
  await setup(context)
  await page.goto('/settings/model-tiers/failover')
  await expect(page.getByText(/Resume working fallback for 1 hour/)).toBeVisible()
  await page.locator('#failover-sticky-minutes').fill('45')
  await page.getByRole('button', { name: 'Save failover', exact: true }).click()
  await expect(page.getByText('Failover settings saved', { exact: true })).toBeVisible()
  await expect(page.getByText('Resume working fallback for 45 min', { exact: false })).toBeVisible()

  await page.locator('#failover-sticky-enabled').uncheck()
  await expect(page.locator('#failover-sticky-minutes')).toBeDisabled()
  await page.getByRole('button', { name: 'Save failover', exact: true }).click()
  await expect(page.getByText('Always start from primary', { exact: false })).toBeVisible()
})
