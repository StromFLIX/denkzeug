import { expect, test } from './account-fixture.js'

async function workspace (page, configurable = false) {
  const state = { started: null, searches: [], writes: [] }
  const workflow = { name: 'weekly_summary', title: 'Weekly summary', description: 'Collect product updates.', settings: {}, runs: [], schedule: null, code: 'MANIFEST = {}', graph: { nodes: [], edges: [] }, manifest: { inputs: { type: 'object', properties: {
    mode: { title: 'Report type', type: ['string', 'null'], enum: ['weekly', 'release'], x_ui: { enum_labels: ['Weekly summary', 'Release notes'] } },
    agent: { title: 'Agent', type: 'string', x_resource: { kind: 'agent' } },
    zero: { title: 'Look back', type: 'integer' }, empty: { title: 'Notes', type: 'string' }, nil: { title: 'Destination', type: ['string', 'null'] }
  }, required: ['mode', 'agent'] } } }
  if (configurable) workflow.workspace = { revision: 'a'.repeat(64), overrides: {}, steps: [
    { id: 'collect', kind: 'agent', title: 'Collect activity', fields: { prompt: { title: 'Prompt', type: 'string' }, timeout: { title: 'Timeout', type: 'integer', minimum: 1 } } },
    { id: 'save', kind: 'activity', title: 'Save report', after: ['collect'], fields: { content: { title: 'Content', type: 'string' } } }
  ] }
  const agents = [{ value: 'release-a', label: 'Release assistant', description: 'Automation' }, { value: 'release-b', label: 'Release assistant', description: 'Docs team' }]
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname
    if (path.startsWith('/api/auth/')) return route.fallback()
    if (path === '/api/events') return route.fulfill({ contentType: 'text/event-stream', body: ': connected\n\n' })
    let data = {}
    if (path === '/api/catalog') data = { models: [], tools: [], agents: [], agent_sets: [] }
    if (path === '/api/system') data = { components: [] }
    if (path === '/api/chats') data = { chats: [] }
    if (path === '/api/drafts') data = { drafts: [] }
    if (path === '/api/workflows') data = { workflows: [workflow] }
    if (path === '/api/workflows/weekly_summary') data = workflow
    if (path.endsWith('/workspace')) {
      const action = route.request().postDataJSON()
      state.writes.push(action)
      if (action.publish) workflow.workspace = { ...workflow.workspace, revision: 'b'.repeat(64), overrides: action.values }
      data = action.publish ? { ready: true } : { diff: '+ New prompt' }
    }
    if (path.endsWith('/input-options')) {
      state.searches.push(url.searchParams.get('q'))
      const selected = agents.find(item => item.value === url.searchParams.get('selected')) || null
      data = { items: agents.filter(item => item.label.toLowerCase().includes((url.searchParams.get('q') || '').toLowerCase())), selected, next_offset: null }
    }
    if (path.endsWith('/run')) { state.started = route.request().postDataJSON(); data = { workflow_id: 'new-run' } }
    if (path === '/api/runs') data = { runs: [], next_cursor: '' }
    if (path === '/api/runs/new-run') data = { run: { workflow: 'weekly_summary', workflow_id: 'new-run', status: 'running', input: state.started?.input }, temporal: { status: 'RUNNING' } }
    return route.fulfill({ json: data })
  })
  await page.goto('/workflows/weekly_summary')
  // Mobile history seeding briefly renders the list before the selected pane.
  // Measure the workspace only after its data-backed detail view is visible.
  await expect(page.getByRole('button', { name: 'Run workflow', exact: true })).toBeVisible()
  return state
}

test('desktop reviews and publishes step settings, without changing run inputs', async ({ page }) => {
  const state = await workspace(page, true)
  await page.getByRole('button', { name: 'Definition', exact: true }).click()
  await page.getByRole('combobox', { name: 'Prompt source' }).selectOption('literal')
  await page.getByRole('textbox', { name: 'Prompt', exact: true }).fill('New prompt')
  await page.getByRole('combobox', { name: 'Timeout source' }).selectOption('input')
  await page.getByRole('button', { name: 'Review changes' }).click()
  await expect(page.locator('.workspace-editor pre')).toContainText('New prompt')
  await page.getByRole('button', { name: 'Publish revision' }).click()
  await expect(page.getByText('Definition · Revision bbbbbbbb')).toBeVisible()
  expect(state.writes.map(item => item.publish)).toEqual([false, true])
  expect(state.writes[1].values.collect).toEqual({ prompt: { source: 'literal', value: 'New prompt' }, timeout: { source: 'input', key: 'zero' } })
  expect(state.started).toBeNull()
})

test('mobile shows the shared definition without exposing structural editing', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await workspace(page, true)
  await page.getByRole('button', { name: 'Definition', exact: true }).click()
  await expect(page.getByRole('button', { name: /Collect activity/ })).toBeVisible()
  await expect(page.getByRole('combobox', { name: 'Prompt source' })).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

test('human typed inputs, enums and searchable names submit stable references', async ({ page }) => {
  const state = await workspace(page)
  await expect(page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Runs', exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: 'Run workflow', exact: true }).click()
  await expect(page.getByLabel('Report type', { exact: true }).locator('option[value="null"]')).toHaveCount(0)
  await page.getByLabel('Report type', { exact: true }).selectOption({ label: 'Release notes' })
  const agent = page.getByLabel('Agent', { exact: true })
  await agent.fill('release')
  await page.getByRole('option').filter({ hasText: 'Docs team' }).click()
  await expect.poll(() => state.searches.length).toBeGreaterThan(0)
  await page.getByLabel('Look back', { exact: true }).fill('0')
  await page.getByLabel('Notes value mode').selectOption('value')
  await page.getByLabel('Notes', { exact: true }).fill('')
  await page.getByLabel('Destination value mode').selectOption('null')
  await page.getByRole('button', { name: 'Run now', exact: true }).click()
  await expect.poll(() => state.started).toEqual({ input: { mode: 'release', agent: 'release-b', zero: 0, empty: '', nil: null } })
  await expect(page).toHaveURL(/\/workflows\/weekly_summary\/runs\/new-run$/)
  await expect(page.getByRole('button', { name: 'Details', exact: true })).toHaveClass(/tab--active/)
  await expect(page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Workflows', exact: true })).toHaveAttribute('aria-current', 'page')
})

test('resource inputs are available to scheduled runs with an owner notice', async ({ page }) => {
  await workspace(page)
  await page.getByRole('button', { name: 'Settings', exact: true }).click()
  await expect(page.getByText('When you save a schedule, it runs with your access.', { exact: false })).toBeVisible()
  const add = page.getByRole('button', { name: 'Add schedule', exact: true })
  await expect(add).toBeEnabled()
  await add.click()
  const form = page.getByRole('dialog', { name: 'Add schedule' })
  await expect(form.getByLabel('Agent', { exact: true })).toBeVisible()
})

test('field errors preserve the draft and missing inputs do not start execution', async ({ page }) => {
  const state = await workspace(page)
  await page.getByRole('button', { name: 'Run workflow', exact: true }).click()
  await page.getByRole('button', { name: 'Run now', exact: true }).click()
  await expect(page.getByText('Supply a value for this required input.')).toHaveCount(2)
  expect(state.started).toBeNull()
  await page.getByLabel('Report type', { exact: true }).selectOption({ label: 'Weekly summary' })
  await expect(page.getByLabel('Report type', { exact: true })).toHaveValue('choice-0')
  await page.getByRole('button', { name: 'Close run form' }).click()
  await expect(page.getByText('Discard run inputs?', { exact: true })).toBeVisible()
})

for (const width of [320, 390, 1440]) {
  test(`overview, manual form and all runs fit at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 })
    await workspace(page)
    await expect(page.getByRole('navigation', { name: 'Workflow views' })).toBeVisible()
    await page.evaluate(() => document.fonts.ready)
    expect(await page.locator('.shell__main').evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
    await page.getByRole('button', { name: 'Run workflow', exact: true }).click()
    await expect(page.getByRole('heading', { name: 'Run Weekly summary', exact: true })).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    await page.getByRole('button', { name: 'Run now', exact: true }).click({ trial: true })
    await page.screenshot({ path: test.info().outputPath('manual-run.png') })
    await page.getByRole('button', { name: 'Close run form' }).click()
    await page.goto('/workflows?view=runs')
    await expect(page.getByRole('heading', { name: 'All runs', exact: true })).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  })
}
