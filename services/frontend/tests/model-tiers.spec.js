import { test, expect } from './account-fixture.js'
import { mockDesign } from './design-fixture.js'

async function setup(context, { unqualified = false, minimums = [0, 20, 40, 90] } = {}) {
  const state = await mockDesign(context)
  const keys = ['cheap', 'general', 'smart', 'genius']
  const levels = keys.map((key, i) => ({ key, name: ['Basic', 'General', 'Smart', 'Genius'][i], min_score: minimums[i] }))
  const models = levels.flatMap((level, i) => Array.from({ length: 4 }, (_, j) => ({
    id: `copilot/model-${i}-${j}`, name: ['Compact', 'Everyday', 'Reasoner', 'Research'][i] + ` ${j + 1}`,
    tier: keys[Math.min(i, 2)], intelligence_index: 8 + i * 15 + j * 2,
    usd_per_100_requests: (i + 1) ** 2 * 0.65 + j * 0.25,
    openrouter_usd_per_100_requests: (i + 1) ** 2 * 0.72 + j * 0.28,
    tokens_per_100_requests: { input: 800000, cache_read: 4200000, cache_write: 100000, output: 45000 + j * 60000, reasoning: j * 40000, total: 5145000 + j * 60000 },
    cost_source: 'workspace_and_openrouter_tokens',
    benchmark_reasoning_effort: i === 3 && j === 3 ? 'high' : null,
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
  const availableLevels = levels.filter(level => tiers[level.key].available)
  const providers = { copilot: { integration: 'copilot', label: 'GitHub Copilot', matched_models: models.length, available_tiers: availableLevels.map(level => level.key), tiers } }
  state.catalog.model_tiers = availableLevels.map(level => ({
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
  return { ...state, tiersView: data }
}

test('manual groups save an ordered route while ranking feeds are off', async ({ page, context }) => {
  const { catalog, tiersView } = await setup(context)
  tiersView.ready = false
  catalog.models = [
    { id: 'copilot/primary', name: 'Primary test model', integration: 'copilot', gateway: 'GitHub Copilot' },
    { id: 'copilot/fallback', name: 'Fallback test model', integration: 'copilot', gateway: 'GitHub Copilot' }
  ]
  let saved
  await context.route('**/api/model-tiers/manual-groups', async route => {
    saved = route.request().postDataJSON()
    tiersView.manual_groups = saved
    await route.fulfill({ json: saved })
  })
  await page.setViewportSize({ width: 390, height: 760 })
  await page.goto('/settings/model-tiers/overview')
  await expect(page.getByText(/Ranking feeds are off/)).toBeVisible()
  await page.getByText('Manual model groups', { exact: true }).click()
  await page.getByLabel('Add a group').selectOption('tier:copilot:smart')
  await page.getByLabel('Primary model').selectOption('copilot/primary')
  await page.getByLabel('Fallback 1').count().then(count => expect(count).toBe(0))
  await page.getByRole('button', { name: 'Add fallback' }).click()
  await page.getByLabel('Fallback 1').selectOption('copilot/fallback')
  await page.getByRole('button', { name: 'Save groups' }).click()
  await expect.poll(() => saved).toEqual({ 'tier:copilot:smart': ['copilot/primary', 'copilot/fallback'] })
  await expect(page.getByRole('button', { name: 'Save groups' })).toBeDisabled()
})

for (const width of [1440, 390]) {
  test(`fallback inspector keeps long chains off the overview at ${width}px`, async ({ page, context }, testInfo) => {
    await setup(context)
    await page.setViewportSize({ width, height: width === 390 ? 640 : 1000 })
    await page.goto('/settings/model-tiers/overview')
    await expect(page.getByRole('heading', { name: 'Model tiers overview', exact: true })).toBeVisible()
    await expect(page.getByText('No matched models')).toBeVisible()
    const overview = page.locator('.settings__body')
    const basic = page.getByRole('button', { name: /GitHub Copilot, Basic: Primary Compact 1, 15 fallbacks/ })
    const dialog = page.getByRole('dialog', { name: 'Fallback order' })
    const close = dialog.getByRole('button', { name: 'Close fallback order' })
    const attempts = dialog.getByRole('region', { name: 'Model attempts in order' })
    await expect(basic).toContainText('Primary: Compact 1')
    await expect(dialog).toHaveCount(0)
    await basic.scrollIntoViewIfNeeded()
    await page.screenshot({ path: testInfo.outputPath(`model-levels-provider-${width}.png`) })
    const pageGeometry = () => overview.evaluate(el => ({ top: el.scrollTop, height: el.scrollHeight, width: el.scrollWidth }))
    const before = await pageGeometry()
    if (width === 390) await basic.click()
    else await basic.press('Enter')
    await expect(dialog).toBeVisible()
    await expect(dialog).toHaveAccessibleDescription(/GitHub Copilot \/ Basic · 15 fallbacks/)
    await expect(close).toBeFocused()
    const rows = attempts.getByRole('listitem')
    await expect(rows).toHaveCount(16)
    await expect(rows.first()).toContainText('Primary')
    await expect(rows.nth(1)).toContainText('Retry 1')
    await expect(rows.last()).toContainText('Retry 15')
    expect(await attempts.evaluate(el => el.scrollHeight > el.clientHeight && el.scrollWidth === el.clientWidth)).toBe(true)
    await page.screenshot({ path: testInfo.outputPath(`model-levels-fallbacks-${width}.png`) })
    await page.keyboard.press('Tab')
    await expect(attempts).toBeFocused()
    await page.keyboard.press('End')
    await expect.poll(() => attempts.evaluate(el => el.scrollHeight - el.clientHeight - el.scrollTop)).toBeLessThan(2)
    await expect(rows.last()).toBeInViewport()
    await expect(rows.last()).toContainText('Research 4')
    await expect(close).toBeInViewport()
    // Even at the end of the chain, wheel input must not move the overview.
    await attempts.hover()
    await page.mouse.wheel(0, 600)
    expect(await pageGeometry()).toEqual(before)
    if (width === 390) await close.click()
    else await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(basic).toBeFocused()
    expect(await pageGeometry()).toEqual(before)
    expect(await overview.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)

    const smart = page.getByRole('button', { name: /GitHub Copilot, Smart: Primary Reasoner 2, 6 fallbacks/ })
    await smart.click()
    await expect(dialog).toHaveAccessibleDescription(/GitHub Copilot \/ Smart · 6 fallbacks/)
    await expect(rows).toHaveCount(7)
    expect(await attempts.evaluate(el => el.scrollTop)).toBe(0)
    await close.click()
    await expect(smart).toBeFocused()

    await overview.evaluate(el => { el.scrollTop = 0 })
    await page.screenshot({ path: testInfo.outputPath(`model-levels-${width}.png`) })
    // Theme colors must resolve, rather than falling back to black SVG dots.
    const fill = await page.locator('.tiers__point circle').last().evaluate(el => getComputedStyle(el).fill)
    expect(fill).not.toBe('rgb(0, 0, 0)')
  })
}

for (const width of [1440, 390]) {
  test(`tier selection takes one step at ${width}px`, async ({ page, context }) => {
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
    await expect(page.getByPlaceholder('Search models')).toHaveCount(0)
    const reasoning = page.getByLabel('Default reasoning', { exact: true })
    await expect(reasoning).toBeDisabled()
    await expect(reasoning).toContainText('Automatic (Max)')
    await page.getByRole('button', { name: 'Save changes', exact: true }).click()
    await expect.poll(() => state.writes.at(-1)).toMatchObject({ default_model: 'tier:copilot:smart', default_reasoning_effort: null })
  })
}

test('changing the default tier clears the previous effort', async ({ page, context }) => {
  const state = await setup(context)
  state.settings.default_reasoning_effort = 'low'
  await page.goto('/settings/general')
  await page.locator('#default-input-model').click()
  await page.getByRole('button', { name: 'General Provider default' }).click()
  await page.getByRole('button', { name: 'Save changes', exact: true }).click()
  await expect.poll(() => state.writes.at(-1)).toMatchObject({ default_model: 'tier:copilot:general', default_reasoning_effort: null })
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

test('workflow self-healing saves only the selected tier', async ({ page, context }) => {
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
  await expect(section.getByLabel('Self-healing reasoning level')).toBeDisabled()
  await expect(section.getByLabel('Self-healing reasoning level')).toContainText('Automatic (Max)')
  await section.getByRole('button', { name: 'Save self-healing' }).click()
  await expect.poll(() => saved?.self_healing).toMatchObject({ enabled: true, model, reasoning_effort: null })
})

for (const width of [1440, 390, 320]) {
  test(`connect, inspect and disconnect live benchmark routing at ${width}px`, async ({ page, context }, testInfo) => {
    const { tiersView } = await setup(context)
    const legacy = { ...tiersView }
    const points = [
      { pair_id: 'p-low', model_key: 'terra', name: 'Terra', intelligence_index: 28, usd_per_100_tasks: 0.15, benchmark_reasoning_effort: 'low' },
      { pair_id: 'p-high', model_key: 'terra', name: 'Terra', intelligence_index: 46, usd_per_100_tasks: 1.8, benchmark_reasoning_effort: 'high' },
      { pair_id: 'p-max', model_key: 'terra', name: 'Terra', intelligence_index: 58, usd_per_100_tasks: 4.1, benchmark_reasoning_effort: 'max' },
      { pair_id: 'p-other', model_key: 'sol', name: 'Sol', intelligence_index: 51, usd_per_100_tasks: 3.75, benchmark_reasoning_effort: 'medium' }
    ]
    const [low, high, , other] = points.map(p => ({ ...p, id: p.model_key === 'terra' ? 'copilot/terra' : 'copilot/sol' }))
    const tiers = Object.fromEntries(legacy.levels.map(level => {
      const pairs = level.key === 'genius' ? [] : [level.key === 'smart' ? high : low, other]
      return [level.key, { available: !!pairs.length, primary: pairs[0], fallbacks: pairs.slice(1), models: pairs }]
    }))
    const connected = { ...legacy, source_url: 'https://artificialanalysis.ai/', benchmark: { version: 5, points },
      providers: { copilot: { integration: 'copilot', label: 'GitHub Copilot', benchmark_pairs: [low, high, other],
        available_tiers: ['cheap', 'general', 'smart'], tiers } } }
    let writes = 0
    await context.route('**/api/model-tiers/benchmark', async route => {
      if (route.request().method() === 'DELETE') {
        Object.assign(tiersView, legacy, { benchmark: null })
        return route.fulfill({ status: 204 })
      }
      expect(route.request().method()).toBe('PUT')
      const body = route.request().postDataJSON()
      writes++
      expect(body).toEqual({ api_key: writes === 2 ? 'test-fixture' : 'rejected-fixture' })
      if (body.api_key === 'rejected-fixture') return route.fulfill({ status: 422, json: { detail: 'Artificial Analysis rejected the key.' } })
      Object.assign(tiersView, connected)
      return route.fulfill({ json: connected })
    })
    await page.setViewportSize({ width, height: 900 })
    await page.goto('/settings/model-tiers/overview')
    const routing = page.getByRole('region', { name: 'Benchmark routing', exact: true })
    const key = routing.getByLabel('Artificial Analysis API key', { exact: true })
    const enable = routing.getByRole('button', { name: 'Enable routing' })
    await expect(routing.getByRole('link', { name: 'Get a free API key' })).toHaveAttribute('href', 'https://artificialanalysis.ai/data-api#access')
    await expect(key).toHaveAttribute('type', 'password')
    await expect(enable).toBeDisabled()
    await key.fill('rejected-fixture')
    await enable.click()
    await expect(routing.getByRole('alert')).toContainText('rejected the key')
    await expect(routing).toContainText('Off · Using OpenRouter')
    await expect(key).toHaveValue('')
    await key.fill('test-fixture')
    await enable.click()
    await expect(routing).toContainText('On · Artificial Analysis')
    await expect(key).toHaveCount(0)

    const chart = page.getByRole('region', { name: 'Intelligence vs. cost by reasoning effort' })
    const pick = chart.getByRole('complementary', { name: 'Automatic pick' })
    await expect(pick).toContainText('High reasoning')
    await expect(chart.getByRole('link', { name: 'Artificial Analysis · Index v5' })).toBeVisible()
    await expect(chart.locator('.benchmark__point')).toHaveCount(points.length)
    await expect(chart).toContainText('Benchmark costs are not what you pay for chats')
    await chart.getByRole('button', { name: /Terra, Max reasoning.*reference only/ }).press('Enter')
    await expect(chart.locator('.benchmark__inspect')).toContainText('Reference only')
    await expect(chart.locator('.benchmark__trace')).toHaveCount(1)
    await chart.getByRole('button', { name: /Genius/ }).click()
    await expect(pick).toContainText('No supported pair')
    await chart.getByRole('button', { name: /Smart/ }).click()
    expect(await page.locator('.settings__body').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    await chart.screenshot({ path: testInfo.outputPath('benchmark-chart.png') })

    await routing.getByRole('button', { name: 'Replace key' }).click()
    await expect(key).toBeFocused()
    await key.fill('rejected-fixture')
    await routing.getByRole('button', { name: 'Save new key' }).click()
    await expect(routing.getByRole('alert')).toContainText('rejected the key')
    await expect(chart).toBeVisible()
    await routing.getByRole('button', { name: 'Cancel' }).click()
    await routing.getByRole('button', { name: 'Disconnect' }).click()
    await expect(chart).toHaveCount(0)
    await expect(routing).toContainText('Off · Using OpenRouter')
    await expect(key).toHaveValue('')
    expect(writes).toBe(3)
  })
}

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
  await page.getByRole('button', { name: /GitHub Copilot, Deep: Primary/ }).click()
  await expect(page.getByRole('dialog', { name: 'Fallback order' })).toHaveAccessibleDescription(/GitHub Copilot \/ Deep/)
})

test('primary details remain available with one or no fallbacks', async ({ page, context }) => {
  await setup(context, { minimums: [0, 20, 57, 59] })
  await page.goto('/settings/model-tiers/overview')
  const dialog = page.getByRole('dialog', { name: 'Fallback order' })
  const close = dialog.getByRole('button', { name: 'Close fallback order' })
  await page.getByRole('button', { name: /Smart: Primary Research 3, 1 fallback\./ }).click()
  await expect(dialog.getByRole('listitem')).toHaveCount(2)
  await close.click()
  await page.getByRole('button', { name: /Genius: Primary Research 4, No fallbacks/ }).click()
  await expect(dialog.getByRole('listitem')).toHaveCount(1)
  await expect(dialog.getByRole('listitem')).toContainText('Primary')
  await expect(dialog.getByRole('listitem')).toContainText('Research 4')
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

  const scope = page.getByRole('combobox', { name: 'Filter scatter plot by provider' })
  await page.getByRole('button', { name: 'Show on chart' }).click()
  await expect(scope).toHaveValue('copilot')
  const mappedPoint = page.getByRole('button', { name: /Research 4, Smart level/ })
  await mappedPoint.press('Enter')
  await expect(inspector).toContainText('Research 4')
  await page.getByRole('button', { name: /GitHub Copilot, Smart: Primary Reasoner 2/ }).click()
  const dialog = page.getByRole('dialog', { name: 'Fallback order' })
  const row = dialog.getByRole('listitem').last()
  await expect(row).toContainText('copilot/model-3-3')
  await expect(row).toContainText('Index 59.0 at High')
  await expect(row).toContainText('out/req')
  await expect(row).toContainText(/\$11\.15\s*\/100 req/)
  await dialog.getByRole('button', { name: 'Close fallback order' }).click()
  await expect(scope).toHaveValue('copilot')
  await expect(inspector).toContainText('Research 4')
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
