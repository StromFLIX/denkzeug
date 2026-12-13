import { test, expect, fixtureAccount } from './account-fixture.js'
import { settingsAction } from './settings-helpers.js'

const snapshot = { id: 'backup-2026-07-18', created_at: '2026-07-18T10:00:00Z', bytes: 2097152, release: 'v1.2.3' }
const job = (action, status, extra = {}) => ({ id: `job-${action}`, action, status, backup_id: action === 'create' ? null : snapshot.id, message: '', ...extra })

async function mockBackups (page, overrides = {}, handlers = {}) {
  const state = { available: true, destination: '/srv/private/backups', policy: { interval_hours: 24, keep: 7 }, backups: [snapshot], job: null, ...overrides }
  const actions = [], policies = []
  let reads = 0
  await page.context().route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path === '/api/events') return route.fulfill({ contentType: 'text/event-stream', body: ': connected\n\n' })
    if (path === '/api/catalog') return route.fulfill({ json: { models: [], tools: [], agent_sets: [] } })
    return route.fulfill({ json: { [path.split('/').pop()]: [] } })
  })
  await page.route('**/api/settings/backups', async route => {
    reads++
    if (handlers.read) return handlers.read(route, state, reads)
    await route.fulfill({ json: state })
  })
  await page.route('**/api/settings/backups/policy', async route => {
    expect(route.request().method()).toBe('PUT')
    const body = route.request().postDataJSON()
    policies.push(body)
    if (handlers.policy) return handlers.policy(route, state, body)
    state.policy = body
    await route.fulfill({ status: 204 })
  })
  await page.route('**/api/settings/backups/jobs', async route => {
    expect(route.request().method()).toBe('POST')
    const body = route.request().postDataJSON()
    actions.push(body)
    if (handlers.start) return handlers.start(route, state, body)
    state.job = job(body.action, 'queued')
    await route.fulfill({ status: 202, json: state.job })
  })
  return { actions, policies, reads: () => reads }
}

const savedRow = page => page.getByRole('listitem').filter({ hasText: snapshot.id })

test('unavailable backups explain server setup; a failed read can be retried', async ({ page }) => {
  const mock = await mockBackups(page, { available: false, destination: null, backups: [] }, {
    read: (route, state, reads) => reads === 1 ? route.fulfill({ status: 503, json: { detail: 'Unavailable' } }) : route.fulfill({ json: state })
  })
  await page.goto('/settings/backups')
  await expect(page.getByRole('heading', { name: 'Backups', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Retry loading backups' }).click()
  await expect(page.getByText('A host operator must configure', { exact: false })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Create backup' })).toHaveCount(0)
  await expect(page.getByRole('spinbutton')).toHaveCount(0)
  expect(mock.actions).toEqual([])
})

test('members cannot navigate to Backups or fetch its status', async ({ page }) => {
  const mock = await mockBackups(page)
  await page.route('**/api/auth/me', route => route.fulfill({ json: { ...fixtureAccount, user: { ...fixtureAccount.user, role: 'member' } } }))
  await page.goto('/settings/backups')
  await expect(page).toHaveURL('/chats')
  await page.getByRole('link', { name: 'Settings', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Settings', exact: true })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Backups', exact: true })).toHaveCount(0)
  expect(mock.reads()).toBe(0)
})

test('valid policy limits and recent authentication are enforced by the existing flow', async ({ page }) => {
  let authenticated = false
  await page.route('**/api/auth/reauth', async route => {
    expect(route.request().postDataJSON()).toEqual({ password: 'fixture-password' })
    authenticated = true
    await route.fulfill({ json: {} })
  })
  const mock = await mockBackups(page, { backups: [] }, {
    policy: async (route, state, body) => {
      if (!authenticated) return route.fulfill({ status: 403, json: { detail: { code: 'reauthentication_required', message: 'Confirm password.' } } })
      state.policy = body
      return route.fulfill({ status: 204 })
    }
  })
  await page.goto('/settings/backups#backups-policy')
  const interval = page.getByRole('spinbutton', { name: 'Backup interval', exact: false })
  const keep = page.getByRole('spinbutton', { name: 'Number of backups to keep' })
  const save = page.getByRole('button', { name: 'Save backup policy' })
  await interval.fill('721')
  await expect(save).toBeDisabled()
  await interval.fill('0')
  await keep.fill('0')
  await expect(save).toBeDisabled()
  await keep.fill('2.5')
  await expect(save).toBeDisabled()
  await keep.fill('90')
  await save.click()
  await expect(page.getByRole('heading', { name: 'Confirm it’s you' })).toBeVisible()
  await page.getByLabel('Password', { exact: true }).fill('fixture-password')
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await expect(page.getByText('Backup policy saved.')).toBeVisible()
  expect(mock.policies).toEqual(Array(2).fill({ interval_hours: 0, keep: 90 }))
})

test('a size check shows what is included and blocks capture when the backup will not fit', async ({ page }, testInfo) => {
  const mock = await mockBackups(page, { supports_estimates: true })
  const capacity = {
    datasets: [{ name: 'projects', bytes: 2097152 }],
    estimated_bytes: 2097152,
    required_bytes: 4194304,
    available_bytes: 1048576
  }
  let checks = 0
  await page.route('**/api/settings/backups/estimate', route => {
    if (route.request().method() === 'POST') {
      checks++
      return route.fulfill({ status: 202, json: { status: 'running' } })
    }
    return route.fulfill({ json: { status: 'ready', capacity: { ...capacity, available_bytes: checks === 1 ? 1048576 : 8388608 } } })
  })
  await page.setViewportSize({ width: 390, height: 780 })
  await page.goto('/settings/backups')
  await page.getByRole('button', { name: 'Create backup', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: 'Create backup' })
  const confirm = dialog.getByRole('button', { name: 'Create backup', exact: true })
  await expect(dialog).toContainText('Projects and worktrees')
  await expect(dialog).toContainText('Not enough space.')
  await expect(confirm).toBeDisabled()
  expect(mock.actions).toEqual([])
  await dialog.getByRole('button', { name: 'Check again' }).click()
  await expect(confirm).toBeEnabled()
  await expect(dialog).toContainText('8 MiB')
  await page.screenshot({ path: testInfo.outputPath('backup-estimate-mobile.png'), animations: 'disabled' })
  await confirm.click()
  await expect(dialog).toBeHidden()
  expect(mock.actions).toEqual([{ action: 'create' }])
})

test('create and verify jobs update status and re-enable actions without losing a policy draft', async ({ page }, testInfo) => {
  let jobReads = 0
  const mock = await mockBackups(page, { backups: [] }, {
    start: async (route, state, body) => {
      jobReads = 0
      state.job = job(body.action, 'queued')
      await route.fulfill({ status: 202, json: state.job })
    },
    read: async (route, state) => {
      if (state.job) {
        jobReads++
        if (jobReads === 1) state.job.status = 'running'
        if (jobReads === 2) {
          state.job.status = 'succeeded'
          if (state.job.action === 'create') state.backups = [snapshot]
          if (state.job.action === 'verify') state.last_verified_at = '2026-07-18T10:05:00Z'
        }
      }
      await route.fulfill({ json: state })
    }
  })
  await page.goto('/settings/backups')
  await expect(page.getByText('No saved backups.', { exact: false })).toBeVisible()
  const create = page.getByRole('button', { name: 'Create backup', exact: true })
  const interval = page.getByRole('spinbutton', { name: 'Backup interval', exact: false })
  await interval.fill('48')
  await create.click()
  await expect(page.getByText('Backup creation: Running')).toBeVisible()
  await expect(create).toBeDisabled()
  await expect(page.getByText('Backup creation: Succeeded')).toBeVisible()
  await expect(savedRow(page)).toContainText('2 MiB · Release v1.2.3')
  await settingsAction(page, savedRow(page), 'Verify')
  await expect(page.getByText('Checksum verification: Succeeded')).toBeVisible()
  await expect(page.getByText('Last checksum verification:', { exact: false })).toBeVisible()
  await expect(interval).toHaveValue('48')
  await page.screenshot({ path: testInfo.outputPath('backups-desktop.png'), animations: 'disabled' })
  expect(mock.actions).toEqual([{ action: 'create' }, { action: 'verify', backup_id: snapshot.id }])
})

test('restore on mobile requires literal confirmation, shows retryable rejection, and leaves resume to the host', async ({ page }, testInfo) => {
  let attempts = 0
  const mock = await mockBackups(page, {}, {
    start: async (route, state) => {
      if (++attempts === 1) return route.fulfill({ status: 409, json: { detail: 'Restore could not start.' } })
      state.job = job('restore', 'awaiting_resume', { message: 'Restore completed.' })
      await route.fulfill({ status: 202, json: state.job })
    }
  })
  await page.setViewportSize({ width: 390, height: 780 })
  await page.goto('/settings/backups')
  await settingsAction(page, savedRow(page), 'Restore')
  const dialog = page.getByRole('dialog', { name: 'Restore this backup?' })
  await expect(dialog).toContainText('requires the same release and storage configuration')
  const input = dialog.getByRole('textbox', { name: 'Type RESTORE to confirm' })
  const restore = dialog.getByRole('button', { name: 'Restore backup', exact: true })
  await input.fill('restore')
  await expect(restore).toBeDisabled()
  await input.fill('RESTORE ')
  await expect(restore).toBeDisabled()
  await input.fill('RESTORE')
  await page.screenshot({ path: testInfo.outputPath('backups-restore-mobile.png'), animations: 'disabled' })
  await restore.click()
  await expect(dialog.getByText('Restore could not start.')).toBeVisible()
  await restore.click()
  await expect(dialog).toBeHidden()
  await expect(page.getByText('Restore: Awaiting host resume')).toBeVisible()
  await expect(page.getByText('A host operator must reconcile external activity', { exact: false })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Create backup', exact: true })).toBeDisabled()
  await expect(page.getByRole('button', { name: `Actions for backup ${snapshot.id}` })).toBeDisabled()
  expect(mock.actions).toEqual(Array(2).fill({ action: 'restore', backup_id: snapshot.id, confirmation: 'RESTORE' }))
})

test('a lost restore status is not reported as success or safe to retry', async ({ page }) => {
  await mockBackups(page, { job: job('restore', 'running') }, {
    read: (route, state, reads) => {
      if (reads === 1) return route.fulfill({ json: state })
      if (reads === 2) return route.abort('connectionrefused')
      state.job = job('restore', 'failed', { message: 'Restore stopped before replacing data.' })
      return route.fulfill({ json: state })
    }
  })
  await page.goto('/settings/backups')
  await expect(page.getByText('Restore: Running', { exact: true })).toBeVisible()
  await expect(page.getByRole('alert').filter({ hasText: 'The instance may be offline.' })).toBeVisible()
  const create = page.getByRole('button', { name: 'Create backup', exact: true })
  await expect(create).toBeDisabled()
  await page.getByRole('button', { name: 'Retry loading backups' }).click()
  await expect(page.getByText('Restore: Failed', { exact: true })).toBeVisible()
  await expect(page.getByText('Restore stopped before replacing data.')).toBeVisible()
  await expect(create).toBeEnabled()
})
