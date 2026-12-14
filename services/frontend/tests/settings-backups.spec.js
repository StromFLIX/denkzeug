import { test, expect, fixtureAccount } from './account-fixture.js'

const recipient = `age1${'q'.repeat(58)}`
const secretKey = `AGE-SECRET-KEY-1${'Q'.repeat(58)}`
const backupId = 'a'.repeat(32)
const job = (status, extra = {}) => ({
  id: backupId,
  destination: 'download',
  status,
  created_at: Date.now() / 1000,
  message: '',
  ...extra
})
const estimate = {
  datasets: [{ name: 'projects', bytes: 2097152, entries: 12 }],
  estimated_bytes: 2097152,
  fits: true,
  shared_filesystem: false,
  scratch: { required_bytes: 4194304, available_bytes: 16777216 },
  target: { required_bytes: 4194304, available_bytes: 8388608 }
}

const defaultConfig = (overrides = {}) => ({
  recipient: '',
  schedule_enabled: false,
  schedule_frequency: 'daily',
  schedule_hour: 3,
  schedule_minute: 0,
  schedule_weekday: 0,
  schedule_timezone: 'Europe/Zurich',
  retention_count: 7,
  last_scheduled_at: null,
  ...overrides
})

async function mockBackups (page, overrides = {}, handlers = {}) {
  const state = {
    available: true,
    phase: 'open',
    job: null,
    mounted_destination: false,
    config: defaultConfig(),
    backups: [],
    storage: { used_bytes: 0, free_bytes: 48 * 1024 ** 3, backup_count: 0 },
    next_scheduled_at: null,
    restore: { status: 'idle' },
    ...overrides
  }
  const starts = []
  const configSaves = []
  const estimates = []
  const verifyCalls = []
  const applyCalls = []
  const deletes = []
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
  await page.route('**/api/settings/backups/config', async route => {
    expect(route.request().method()).toBe('PUT')
    expect(route.request().headers()['x-csrf-token']).toBe('fixture-csrf')
    const body = route.request().postDataJSON()
    configSaves.push(body)
    if (handlers.saveConfig) return handlers.saveConfig(route, state, body)
    state.config = { ...state.config, ...body }
    await route.fulfill({ json: state.config })
  })
  await page.route('**/api/settings/backups/estimate?*', async route => {
    const destination = new URL(route.request().url()).searchParams.get('destination')
    estimates.push(destination)
    if (handlers.estimate) return handlers.estimate(route, destination)
    await route.fulfill({ json: estimate })
  })
  await page.route('**/api/settings/backups/jobs', async route => {
    expect(route.request().method()).toBe('POST')
    expect(route.request().headers()['x-csrf-token']).toBe('fixture-csrf')
    const body = route.request().postDataJSON()
    starts.push(body)
    if (handlers.start) return handlers.start(route, state, body)
    state.job = job('queued')
    await route.fulfill({ status: 202, json: state.job })
  })
  await page.route('**/api/settings/backups/archives/*', async route => {
    expect(route.request().method()).toBe('DELETE')
    const id = route.request().url().split('/').pop()
    deletes.push(id)
    state.backups = state.backups.filter(b => b.id !== id)
    await route.fulfill({ status: 204 })
  })
  await page.route('**/api/settings/backups/restore/verify', async route => {
    const body = route.request().postDataJSON()
    verifyCalls.push(body)
    if (handlers.verifyRestore) return handlers.verifyRestore(route, body)
    await route.fulfill({
      json: {
        id: body.backup_id,
        created_at: new Date().toISOString(),
        release: 'v1.34.1',
        environment: 'production',
        bytes: 412 * 1024 * 1024,
        datasets: ['backend-data', 'postgres-data', 'maxio-data', 'workflows', 'artifacts', 'projects', 'chat-sessions', 'agentgateway-data'],
        postgres_major: '17',
        same_environment: true,
        same_release: true
      }
    })
  })
  await page.route('**/api/settings/backups/restore/apply', async route => {
    const body = route.request().postDataJSON()
    applyCalls.push(body)
    if (handlers.applyRestore) return handlers.applyRestore(route, body)
    await route.fulfill({ status: 202, json: { id: 'r'.repeat(32), backup_id: body.backup_id, status: 'applying' } })
  })

  return { state, starts, configSaves, estimates, verifyCalls, applyCalls, deletes, reads: () => reads }
}

test('unavailable backups explain server setup; a failed read can be retried', async ({ page }) => {
  const mock = await mockBackups(page, { available: false }, {
    read: (route, state, reads) => reads === 1 ? route.fulfill({ status: 503, json: { detail: 'Unavailable' } }) : route.fulfill({ json: state })
  })
  await page.goto('/settings/backups')
  await expect(page.getByRole('heading', { name: 'Backups', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Retry status check' }).click()
  await expect(page.getByText('Backups unavailable', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: /Back up now/ })).toBeDisabled()
  expect(mock.starts).toEqual([])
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

test('first-run zero-friction key generation saves public key, enables daily schedule, and starts backup', async ({ page }) => {
  const mock = await mockBackups(page)
  await page.goto('/settings/backups')
  await expect(page.getByRole('heading', { name: 'Protect this Denkzeug instance' })).toBeVisible()
  await page.getByRole('button', { name: 'Set up backups' }).first().click()
  await expect(page.getByRole('heading', { name: 'Set up recovery key' })).toBeVisible()
  await expect(page.getByText('Browser-only')).toBeVisible()

  const saveBtn = page.getByRole('button', { name: 'Save & back up' })
  await expect(saveBtn).toBeDisabled()

  await page.getByLabel('I saved this recovery key somewhere off this server.').check()
  await expect(saveBtn).toBeEnabled()
  await saveBtn.click()
  await expect(page.getByText('Creating encrypted backup…')).toBeVisible()

  expect(mock.configSaves.length).toBe(1)
  expect(mock.configSaves[0].recipient).toMatch(/^age1[qpzry9x8gf2tvdw0s3jn54khce6mua7l]{58}$/)
  expect(mock.configSaves[0].schedule_enabled).toBe(true)
  expect(mock.configSaves[0].retention_count).toBe(7)
  expect(mock.starts.length).toBe(1)
})

test('protected view renders saved backups, checks size, downloads archive, and fits 390px mobile without horizontal scroll', async ({ page }) => {
  let downloadRequests = 0
  await page.context().addCookies([{ name: 'session-fixture', value: 'signed-in', url: 'http://127.0.0.1:9012' }])
  await page.route(`**/api/settings/backups/jobs/${backupId}/download`, route => {
    downloadRequests++
    return route.fulfill({
      body: 'encrypted',
      contentType: 'application/octet-stream',
      headers: { 'content-disposition': `attachment; filename="denkzeug-${backupId}.tar.gz.age"` }
    })
  })

  const mock = await mockBackups(page, {
    config: defaultConfig({ recipient, schedule_enabled: true }),
    next_scheduled_at: Date.now() / 1000 + 36000,
    backups: [
      {
        id: backupId,
        created_at: Date.now() / 1000 - 1800,
        bytes: 412 * 1024 * 1024,
        sha256: 'f'.repeat(64),
        recipient,
        release: 'v1.34.1',
        trigger: 'scheduled'
      }
    ],
    storage: { used_bytes: 412 * 1024 * 1024, free_bytes: 48 * 1024 ** 3, backup_count: 1 }
  })

  await page.goto('/settings/backups')
  await expect(page.getByText(/Protected · Last backup/)).toBeVisible()
  await expect(page.getByText('Latest', { exact: true })).toBeVisible()

  await page.getByRole('button', { name: 'Check size' }).click()
  await expect(page.getByText('Fits on backup volume')).toBeVisible()
  expect(mock.estimates).toEqual(['download'])

  const downloaded = page.waitForEvent('download')
  await page.getByRole('link', { name: 'Download', exact: true }).click()
  expect((await downloaded).suggestedFilename()).toBe(`denkzeug-${backupId}.tar.gz.age`)
  expect(downloadRequests).toBe(1)

  // Verify responsive 390px mobile layout has zero horizontal overflow
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

test('in-UI restore verifies archive online, requires RESTORE confirmation, and starts restore', async ({ page }) => {
  await page.route('**/healthz', route => route.fulfill({ json: { status: 'ok' } }))
  const mock = await mockBackups(page, {
    config: defaultConfig({ recipient }),
    backups: [
      {
        id: backupId,
        created_at: Date.now() / 1000 - 600,
        bytes: 2048,
        sha256: 'c'.repeat(64),
        recipient,
        release: 'v1.34.1',
        trigger: 'manual'
      }
    ],
    storage: { used_bytes: 2048, free_bytes: 1024 ** 3, backup_count: 1 }
  })

  await page.goto('/settings/backups')
  await page.getByRole('button', { name: `Actions for backup ${backupId.slice(0, 8)}` }).click()
  await page.getByRole('menuitem', { name: 'Restore this backup…' }).click()
  await expect(page.getByRole('heading', { name: 'Restore from backup' })).toBeVisible()

  await page.getByLabel('Recovery key', { exact: true }).fill(secretKey)
  await page.getByRole('button', { name: 'Verify backup' }).click()
  await expect(page.getByText('Archive verified — ready to restore')).toBeVisible()
  expect(mock.verifyCalls).toEqual([{ backup_id: backupId, secret_key: secretKey }])

  const applyBtn = page.getByRole('button', { name: 'Restore instance' })
  await expect(applyBtn).toBeDisabled()
  await page.getByLabel(/Type RESTORE/).fill('RESTORE')
  await expect(applyBtn).toBeEnabled()
  await applyBtn.click()

  expect(mock.applyCalls).toEqual([
    { backup_id: backupId, secret_key: secretKey, confirmation: 'RESTORE', pause_schedules: true }
  ])
  await expect(page.getByText(/Restoring instance/)).toBeVisible()
})
