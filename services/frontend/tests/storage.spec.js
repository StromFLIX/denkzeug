import { test, expect } from './account-fixture.js'
import { searchWorkspace, workspaceSearch } from './helpers.js'
import { mockAgents } from './agent-fixture.js'

const MiB = 1024 ** 2, GiB = 1024 ** 3
async function mockStorage (context) {
  await mockAgents(context)
  const now = Date.now() / 1000
  const row = (id, revision, size, days) => ({
    output_id: id.repeat(32), revision, title: id === 'a' ? 'Drone body' : 'Weekly report',
    chat_id: 'alpha', chat_title: 'Design compact drone', created_at: now - days * 86400,
    is_current: revision === (id === 'a' ? 2 : 1), current_revision: id === 'a' ? 2 : 1,
    total_bytes: size, original_bytes: size - 100, preview_bytes: 100, file_count: 2,
    files: [{ id: 'f'.repeat(32), name: id === 'a' ? 'drone.dxf' : 'report.pdf', size: size - 100 }]
  })
  const state = {
    writes: [], previews: [], deletes: [], outage: false, saveFailure: false, deleteFailure: false,
    rows: [row('a', 1, 4 * MiB, 90), row('a', 2, 8 * MiB, 45), row('b', 1, MiB, 1)],
    policy: { global_limit_bytes: 10 * GiB, chat_limit_bytes: 256 * MiB, max_file_bytes: 20 * MiB, max_publication_bytes: 40 * MiB, minimum_free_bytes: 512 * MiB, retention_days: 0, retention_keep_latest: true },
    maintenance: { errors: [{ code: 'output_storage_unavailable', message: 'A legacy copy failed verification. Original bytes are retained.' }] }
  }
  let plan
  await context.route('**/api/settings/storage**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname
    const body = request.method() === 'GET' ? {} : request.postDataJSON()
    const reply = (json, status = 200) => route.fulfill({ json, status })
    if (path.endsWith('/outputs')) {
      const query = url.searchParams.get('query')?.toLowerCase() || ''
      const rows = state.rows.filter(row => `${row.title} ${row.chat_title} ${row.files[0].name}`.toLowerCase().includes(query))
      const sort = url.searchParams.get('sort')
      rows.sort(sort === 'oldest' ? (a, b) => a.created_at - b.created_at : sort === 'newest' ? (a, b) => b.created_at - a.created_at : (a, b) => b.total_bytes - a.total_bytes)
      const offset = Number(url.searchParams.get('offset') || 0), limit = Number(url.searchParams.get('limit') || 50)
      return reply({ outputs: rows.slice(offset, offset + limit), total: rows.length, offset, limit, has_more: offset + limit < rows.length })
    }
    if (path.endsWith('/cleanup/preview')) {
      state.previews.push(body)
      const revisions = state.rows.filter(row => body.revisions ? body.revisions.some(item => item.output_id === row.output_id && item.revision === row.revision) : body.output_ids ? body.output_ids.includes(row.output_id) : row.created_at < now - body.older_than_days * 86400 && (!body.keep_latest || !row.is_current))
      plan = { plan_id: state.previews.length.toString(16).padStart(32, '0'), revisions: structuredClone(revisions), revision_count: revisions.length, output_count: new Set(revisions.map(row => row.output_id)).size, bytes: revisions.reduce((sum, row) => sum + row.total_bytes, 0), includes_current: revisions.some(row => row.is_current) }
      return reply(plan)
    }
    if (path.endsWith('/cleanup')) {
      state.deletes.push(body)
      if (state.deleteFailure || body.plan_id !== plan?.plan_id || body.confirm !== true) return reply({ detail: { message: 'Cleanup preview expired. Review it again.', code: 'expired' } }, 409)
      state.rows = state.rows.filter(row => !plan.revisions.some(item => item.output_id === row.output_id && item.revision === row.revision))
      return reply({ deleted_revisions: plan.revision_count, deleted_bytes: plan.bytes, collection: { reclaimed_bytes: plan.bytes, errors: [] } })
    }
    if (path.endsWith('/maintenance')) {
      state.maintenance.errors = []
      return reply({ migrated_files: 2, deleted_revisions: 0, errors: [] })
    }
    if (path.endsWith('/compact')) return reply({ ok: true })
    if (request.method() === 'PUT') {
      state.writes.push(body)
      if (state.saveFailure) return reply({ detail: { code: 'invalid_policy', message: 'File limit cannot exceed the publication limit.', settings_url: '/settings/storage' } }, 422)
      state.policy = body
      return reply({ policy: state.policy })
    }
    if (state.outage) return reply({ detail: 'Storage status unavailable' }, 503)
    const original = state.rows.reduce((sum, row) => sum + row.original_bytes, 0), previews = state.rows.reduce((sum, row) => sum + row.preview_bytes, 0)
    return reply({
      provider: 'S3-compatible (MaxIO in Compose)', endpoint: 'http://maxio:9000', bucket: 'nautionette-outputs', region: 'us-east-1', health: { status: 'ok' },
      policy: state.policy, usage: { original_bytes: original, preview_bytes: previews, used_bytes: original + previews, charged_bytes: original + previews + 3 * MiB, reserved_bytes: 2 * MiB, pending_deletion_bytes: MiB, temporary_bytes: 5 * MiB, output_count: 2, revision_count: state.rows.length, file_count: state.rows.length * 2, legacy_file_count: 2 },
      filesystems: [{ label: 'MaxIO backing filesystem', available: true, total_bytes: 100 * GiB, used_bytes: 60 * GiB, available_bytes: 40 * GiB }, { label: 'Backend data filesystem', available: false, reason: 'Not mounted' }],
      database: { bytes: 20 * MiB, reclaimable_bytes: 10 * MiB }, maintenance: state.maintenance,
      maxio_notice: 'MaxIO is under active upstream development and is not yet recommended for production. Back up its volume and the metadata database together.'
    })
  })
  return state
}

for (const width of [1440, 320]) {
  test(`Storage inventories every revision, distinguishes disk capacity from quotas, and saves limits at ${width}px`, async ({ page, context }) => {
    const state = await mockStorage(context)
    await page.setViewportSize({ width, height: 1000 })
    await page.goto('/settings/storage/overview')
    await expect(page.getByRole('heading', { name: 'Storage overview', exact: true })).toBeVisible()
    await expect(page.getByRole('article')).toHaveCount(0)
    const quota = page.getByRole('region', { name: 'Output storage usage' })
    const progress = quota.getByRole('progressbar', { name: 'Output storage quota' })
    await expect(progress).toHaveAttribute('value', String(16 * MiB))
    await expect(progress).toHaveAttribute('max', String(10 * GiB))
    const breakdown = quota.getByText('Usage breakdown', { exact: true })
    await breakdown.click()
    await expect(quota.getByText('Temporary copies (not charged)', { exact: true })).toBeVisible()
    await breakdown.click()
    await expect(page.getByRole('region', { name: 'MaxIO backing filesystem' })).toContainText('40 GiB')
    await expect(page.getByRole('region', { name: 'Backend data filesystem' })).toContainText('Capacity unavailable')
    await expect(page.getByText('Increasing an output quota does not create physical disk space.', { exact: false })).toBeVisible()
    await expectStorageColumn(page)
    await page.screenshot({ path: `test-results/storage-overview-${width}.png` })
    await openDestination(page, '/settings/storage/limits')
    await expect(page.getByRole('checkbox', { name: 'Enable automatic permanent cleanup' })).not.toBeChecked()
    await page.getByLabel('Instance output quota (GiB)', { exact: true }).fill('20')
    await page.getByLabel('Maximum original file size (MiB)', { exact: true }).fill('32')
    await page.getByRole('button', { name: 'Save changes', exact: true }).click()
    await expect(page.getByRole('status').filter({ hasText: 'Storage settings saved' })).toBeVisible()
    expect(state.writes.at(-1).global_limit_bytes).toBe(20 * GiB)
    expect(state.writes.at(-1).max_file_bytes).toBe(32 * MiB)
    expect(state.writes.at(-1).retention_days).toBe(0)
    expect(state.deletes).toHaveLength(0)
    await expectStorageColumn(page)
    await page.getByRole('heading', { name: 'Limits & retention', exact: true }).scrollIntoViewIfNeeded()
    await page.screenshot({ path: `test-results/storage-${width}.png` })
    await openDestination(page, '/settings/storage/outputs')
    await expect(page).toHaveURL(url => url.pathname === '/settings/storage/outputs')
    await expect(page.getByRole('article')).toHaveCount(3)
    await expect(page.getByRole('article').first()).toContainText('Revision 2')
    await expectStorageColumn(page)
    if (width === 320) expect((await page.getByLabel('Search outputs', { exact: true }).boundingBox()).width).toBeGreaterThan(250)
    await page.screenshot({ path: `test-results/management-outputs-${width}.png` })
    await page.getByRole('combobox', { name: 'Sort outputs', exact: true }).selectOption('oldest')
    await expect(page.getByRole('article').first()).toContainText('Revision 1')
    await page.getByLabel('Search outputs', { exact: true }).fill('report.pdf')
    await page.getByRole('button', { name: 'Search', exact: true }).click()
    await expect(page.getByRole('article')).toHaveCount(1)
    await expect(page.getByRole('article')).toContainText('Weekly report')
    await openDestination(page, '/settings/storage/maintenance')
    await expect(page.getByRole('heading', { name: 'Legacy migration', exact: true })).toBeVisible()
    await expectStorageColumn(page)
    await page.screenshot({ path: `test-results/storage-maintenance-${width}.png` })
  })
}

test('selected and age-based cleanup require a preview, support cancellation, and preserve new revisions', async ({ page, context }) => {
  const state = await mockStorage(context)
  await page.goto('/settings/storage#storage-outputs')
  await page.getByRole('checkbox', { name: 'Select Drone body revision 1', exact: true }).check()
  await page.getByRole('button', { name: 'Delete selected revisions (1)', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('1 revision from 1 output')
  expect(state.deletes).toHaveLength(0)
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
  expect(state.deletes).toHaveLength(0)
  await page.getByRole('button', { name: 'Delete selected revisions (1)', exact: true }).click()
  await dialog.getByRole('button', { name: 'Permanently delete', exact: true }).click()
  await expect(page.getByRole('article')).toHaveCount(2)
  expect(state.previews.at(-1)).toEqual({ revisions: [{ output_id: 'a'.repeat(32), revision: 1 }] })
  expect(state.deletes[0]).toEqual({ plan_id: '2'.padStart(32, '0'), confirm: true })
  await openDestination(page, '/settings/storage/maintenance')
  await page.getByLabel('Older than (days)', { exact: true }).fill('30')
  await page.getByRole('checkbox', { name: 'Keep current revisions', exact: true }).uncheck()
  await page.getByRole('button', { name: 'Preview age cleanup', exact: true }).click()
  await expect(dialog).toContainText('This includes current revisions')
  expect(state.previews.at(-1)).toEqual({ older_than_days: 30, keep_latest: false })
  // The backend applies the reviewed plan, not the age filter a second time.
  state.rows.push({ ...state.rows[0], output_id: 'd'.repeat(32), title: 'Unreviewed revision' })
  await dialog.getByRole('button', { name: 'Permanently delete', exact: true }).click()
  await openDestination(page, '/settings/storage/outputs')
  await expect(page.getByRole('article')).toHaveCount(2)
  await expect(page.getByRole('article', { name: /Weekly report/ })).toBeVisible()
  await expect(page.getByRole('article', { name: /Unreviewed revision/ })).toBeVisible()
  expect(state.deletes[1]).toEqual({ plan_id: '3'.padStart(32, '0'), confirm: true })
  await openDestination(page, '/settings/storage/maintenance')
  await page.getByLabel('Older than (days)', { exact: true }).fill('365')
  await page.getByRole('button', { name: 'Preview age cleanup', exact: true }).click()
  await expect(dialog).toContainText('No revisions match this selection.')
  await expect(dialog.getByRole('button', { name: 'Permanently delete', exact: true })).toBeDisabled()
  expect(state.deletes).toHaveLength(2)
})

test('whole-output deletion, rejected confirmations and opt-in retention remain explicit', async ({ page, context }) => {
  const state = await mockStorage(context)
  await page.goto('/settings/storage#storage-outputs')
  await page.getByRole('article', { name: 'Drone body, revision 2' }).getByRole('button', { name: 'Actions for Drone body', exact: true }).click()
  await page.getByRole('menuitem', { name: 'Delete whole output', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('2 revisions from 1 output')
  state.deleteFailure = true
  await dialog.getByRole('button', { name: 'Permanently delete', exact: true }).click()
  await expect(dialog.getByRole('alert')).toContainText('Cleanup preview expired')
  expect(state.rows).toHaveLength(3)
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
  await openDestination(page, '/settings/storage/limits')
  await page.getByRole('checkbox', { name: 'Enable automatic permanent cleanup', exact: true }).check()
  await page.getByLabel('Remove revisions older than (days)', { exact: true }).fill('90')
  await page.getByRole('button', { name: 'Save changes', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Storage settings saved' })).toBeVisible()
  expect(state.writes.at(-1).retention_days).toBe(90)
  expect(state.writes.at(-1).retention_keep_latest).toBe(true)
})

test('status and maintenance failures are retryable; structured save errors retain drafts', async ({ page, context }) => {
  const state = await mockStorage(context)
  state.outage = true
  await page.goto('/settings/storage/overview')
  await expect(page.getByRole('alert').first()).toContainText('Storage status unavailable')
  state.outage = false
  await page.getByRole('button', { name: 'Retry loading', exact: true }).click()
  await openDestination(page, '/settings/storage/maintenance')
  const migration = page.getByRole('region', { name: 'Legacy migration' })
  await expect(migration).toContainText('Original bytes are retained')
  await page.getByRole('button', { name: 'Retry migration & cleanup', exact: true }).click()
  await expect(migration.getByRole('alert')).toHaveCount(0)
  state.saveFailure = true
  await openDestination(page, '/settings/storage/limits')
  await page.getByLabel('Maximum original file size (MiB)', { exact: true }).fill('48')
  await page.getByRole('button', { name: 'Save changes', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('File limit cannot exceed')
  await expect(page.getByLabel('Maximum original file size (MiB)', { exact: true })).toHaveValue('48')
  expect(state.policy.max_file_bytes).toBe(20 * MiB)
  await page.getByRole('button', { name: 'Discard', exact: true }).click()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(page.getByLabel('Maximum original file size (MiB)', { exact: true })).toHaveValue('20')
  await expect(page.getByRole('status').filter({ hasText: 'Draft discarded.' })).toBeVisible()
  expect(state.writes).toHaveLength(1)
})

test('inventory pagination keeps selected revisions across pages and previews their exact total', async ({ page, context }) => {
  const state = await mockStorage(context)
  const sample = state.rows[0]
  state.rows = Array.from({ length: 55 }, (_, index) => ({ ...sample, output_id: index.toString(16).padStart(32, '0'), title: `Output ${index + 1}` }))
  await page.goto('/settings/storage#storage-outputs')
  await expect(page.getByRole('article')).toHaveCount(50)
  await page.getByRole('checkbox', { name: 'Select this page', exact: true }).check()
  await page.getByRole('button', { name: 'Next page', exact: true }).click()
  await expect(page.getByRole('article')).toHaveCount(5)
  await expect(page.getByRole('button', { name: 'Delete selected revisions (50)', exact: true })).toBeEnabled()
  await page.getByRole('checkbox', { name: 'Select this page', exact: true }).check()
  await page.getByRole('button', { name: 'Delete selected revisions (55)', exact: true }).click()
  await expect(page.getByRole('dialog')).toContainText('55 revisions from 55 outputs')
  expect(state.previews.at(-1).revisions).toHaveLength(55)
  expect(state.deletes).toHaveLength(0)
})

test('settings search discovers Storage and its deep links before opening the page', async ({ page, context }) => {
  await mockStorage(context)
  await page.goto('/settings/general')
  await searchWorkspace(page, 'settings', 'storage')
  await workspaceSearch(page).getByRole('option', { name: 'Output storage usage', exact: true }).click()
  await expect(page).toHaveURL(/\/settings\/storage\/overview/)
  await expect(page.getByRole('heading', { name: 'Storage overview', exact: true })).toBeVisible()
})

for (const width of [1440, 320]) {
  test(`storage subviews retain sensitive drafts and guard category exits at ${width}px`, async ({ page, context }) => {
    const state = await mockStorage(context)
    await page.setViewportSize({ width, height: 1000 })
    await page.goto('/settings/storage#storage-retention')
    await expect(page).toHaveURL(url => url.pathname === '/settings/storage/limits')
    await page.getByLabel('Instance output quota (GiB)', { exact: true }).fill('22')
    await page.getByLabel('Enable automatic permanent cleanup', { exact: true }).check()
    await page.getByLabel('Remove revisions older than (days)', { exact: true }).fill('91')
    await openDestination(page, '/settings/storage/outputs')
    await page.getByLabel('Search outputs', { exact: true }).fill('draft search')
    await openDestination(page, '/settings/storage/maintenance')
    await openDestination(page, '/settings/storage/outputs')
    await expect(page.getByLabel('Search outputs', { exact: true })).toHaveValue('draft search')
    await openDestination(page, '/settings/storage/overview')
    await page.getByRole('button', { name: 'Refresh usage' }).click()
    await openDestination(page, '/settings/storage/limits')
    await expect(page.getByLabel('Instance output quota (GiB)', { exact: true })).toHaveValue('22')
    await expect(page.getByLabel('Remove revisions older than (days)', { exact: true })).toHaveValue('91')
    expect(state.writes).toHaveLength(0)
    // A hash-only deep link opens its view without discarding this form.
    await page.evaluate(() => { location.hash = 'storage-outputs' })
    await expect(page.getByLabel('Search outputs', { exact: true })).toBeVisible()
    // Leaving the storage category, not switching storage pages, prompts.
    if (width <= 900) {
      await page.getByRole('button', { name: 'Back to Storage', exact: true }).click()
      await page.getByRole('button', { name: 'Back to Settings', exact: true }).click()
    } else await page.getByRole('navigation', { name: 'Main navigation' }).getByRole('link', { name: 'Settings', exact: true }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toContainText('Discard unsaved changes?')
    await dialog.getByRole('button', { name: 'Keep editing' }).click()
    await expect(page).toHaveURL(/\/settings\/storage/)
    await openDestination(page, '/settings/storage/limits')
    await expect(page.getByLabel('Instance output quota (GiB)', { exact: true })).toHaveValue('22')
    await page.getByRole('button', { name: 'Save changes', exact: true }).click()
    await expect(page.getByRole('status').filter({ hasText: 'Storage settings saved' })).toBeVisible()
    await openDestination(page, '/settings/storage/overview')
    await expect(page.getByText('Automatic permanent cleanup is enabled:', { exact: false })).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  })
}

test('successful storage writes remain saved when the following usage refresh fails', async ({ page, context }) => {
  const state = await mockStorage(context)
  await page.goto('/settings/storage#storage-limits')
  await page.getByLabel('Instance output quota (GiB)', { exact: true }).fill('24')
  state.outage = true
  await page.getByRole('button', { name: 'Save changes', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Storage settings saved' })).toBeVisible()
  await expect(page.getByRole('alert')).toContainText('Storage status unavailable')
  expect(state.policy.global_limit_bytes).toBe(24 * GiB)
  await expect(page.getByLabel('Instance output quota (GiB)', { exact: true })).toHaveValue('24')
  await expect(page.getByRole('status').filter({ hasText: 'Unsaved changes' })).toHaveCount(0)
  await page.locator('a[href="/settings/projects"]:visible').first().click()
  await expect(page).toHaveURL(/\/settings\/projects/)
  await expect(page.getByRole('dialog')).toHaveCount(0)
})

async function expectStorageColumn (page) {
  const body = page.locator('.settings__body')
  const header = await body.getByRole('heading', { level: 1 }).boundingBox()
  const pane = await body.locator('.storage-page:visible').boundingBox()
  const shell = await body.locator('.settings__inner').boundingBox()
  expect(pane.x).toBeCloseTo(header.x, 0)
  expect(pane.x).toBeCloseTo(shell.x, 0)
  expect(pane.width).toBeCloseTo(shell.width, 0)
  expect(await body.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true)
}

async function openDestination (page, path) {
  const link = page.locator(`a[href="${path}"]:visible`).first()
  if ((page.viewportSize()?.width ?? 1024) <= 900 && !await link.isVisible()) {
    await page.getByRole('button', { name: 'Back to Storage', exact: true }).click()
  }
  await link.click()
  await expect(page).toHaveURL(url => url.pathname === path)
}
