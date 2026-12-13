import { test, expect, fixtureAccount } from './account-fixture.js'

const recipient = `age1${'q'.repeat(58)}`
const job = (destination, status) => ({ id: 'fixture-job', destination, status, message: '' })
const estimate = { datasets: [{ name: 'projects', bytes: 2097152 }], estimated_bytes: 2097152, fits: true, shared_filesystem: false, scratch: { required_bytes: 4194304, available_bytes: 16777216 }, target: { required_bytes: 4194304, available_bytes: 8388608 } }

async function mockBackups (page, overrides = {}, handlers = {}) {
  const state = { available: true, phase: 'open', job: null, mounted_destination: false, ...overrides }
  const starts = [], estimates = [], paths = []
  let reads = 0
  await page.context().route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path.startsWith('/api/settings/backups')) paths.push(path)
    if (path === '/api/events') return route.fulfill({ contentType: 'text/event-stream', body: ': connected\n\n' })
    if (path === '/api/catalog') return route.fulfill({ json: { models: [], tools: [], agent_sets: [] } })
    return route.fulfill({ json: { [path.split('/').pop()]: [] } })
  })
  await page.route('**/api/settings/backups', async route => {
    reads++
    if (handlers.read) return handlers.read(route, state, reads)
    await route.fulfill({ json: state })
  })
  await page.route('**/api/settings/backups/estimate?*', async route => {
    expect(route.request().method()).toBe('GET')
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
    state.job = job(body.destination, 'queued')
    await route.fulfill({ status: 202, json: state.job })
  })
  return { starts, estimates, paths, reads: () => reads }
}

const create = page => page.getByRole('button', { name: 'Create backup', exact: true })
const check = page => page.getByRole('button', { name: 'Check size' })
const publicKey = page => page.getByRole('textbox', { name: /age public key/i })

test('unavailable backups explain server setup; a failed read can be retried', async ({ page }) => {
  const mock = await mockBackups(page, { available: false }, {
    read: (route, state, reads) => reads === 1 ? route.fulfill({ status: 503, json: { detail: 'Unavailable' } }) : route.fulfill({ json: state })
  })
  await page.goto('/settings/backups')
  await expect(page.getByRole('heading', { name: 'Backups', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Retry status check' }).click()
  await expect(page.getByText('Backups unavailable', { exact: true })).toBeVisible()
  await expect(create(page)).toBeDisabled()
  await expect(check(page)).toBeDisabled()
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

test('checks space for the selected destination and makes the mount optional', async ({ page }, testInfo) => {
  let mountChecks = 0
  const mock = await mockBackups(page, { mounted_destination: true }, {
    estimate: (route, destination) => route.fulfill({ json: destination === 'download'
      ? { ...estimate, fits: false, target: { ...estimate.target, available_bytes: 1048576 } }
      : { ...estimate, fits: ++mountChecks > 1, scratch: { ...estimate.scratch, available_bytes: mountChecks === 1 ? 1048576 : 16777216 } }
    })
  })
  await page.setViewportSize({ width: 390, height: 780 })
  await page.goto('/settings/backups#backups-create')
  await expect(page.getByRole('radio', { name: /Encrypted download/ })).toBeChecked()
  await check(page).click()
  await expect(page.getByText('Projects and worktrees')).toBeVisible()
  await expect(page.getByText(/Not enough space/)).toBeVisible()
  await expect(create(page)).toBeDisabled()
  await page.getByRole('radio', { name: /Mounted storage/ }).check()
  await expect(page.getByText('8 MiB', { exact: true })).toHaveCount(0)
  await expect(create(page)).toBeDisabled()
  await check(page).click()
  await expect(page.getByText('8 MiB', { exact: true })).toBeVisible()
  await expect(page.getByText('Temporary space needed')).toBeVisible()
  await expect(page.getByText(/Not enough space/)).toBeVisible()
  await expect(create(page)).toBeDisabled()
  await check(page).click()
  await expect(page.getByText('16 MiB', { exact: true })).toBeVisible()
  await expect(create(page)).toBeDisabled()
  await publicKey(page).fill(recipient)
  await expect(create(page)).toBeEnabled()
  await page.screenshot({ path: testInfo.outputPath('backup-estimate-mobile.png'), animations: 'disabled' })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await create(page).click()
  await expect(page.getByText('Backup queued')).toBeVisible()
  expect(mock.starts).toEqual([{ destination: 'mount', recipient }])
  expect(mock.estimates).toEqual(['download', 'mount', 'mount'])
})

test('requires the public key, reauthenticates creation, polls phases, and downloads using the browser session', async ({ page }, testInfo) => {
  let authenticated = false, jobReads = 0
  await page.route('**/api/auth/reauth', async route => {
    expect(route.request().postDataJSON()).toEqual({ password: 'fixture-password' })
    authenticated = true
    await route.fulfill({ json: {} })
  })
  let downloadRequests = 0
  await page.context().addCookies([{ name: 'session-fixture', value: 'signed-in', url: 'http://127.0.0.1:9012' }])
  await page.route('**/api/settings/backups/jobs/fixture-job/download', route => {
    expect(route.request().method()).toBe('GET')
    expect(route.request().headers().cookie).toContain('session-fixture=signed-in')
    downloadRequests++
    return route.fulfill({ body: 'encrypted', contentType: 'application/octet-stream', headers: { 'content-disposition': 'attachment; filename="fixture.tar.age"' } })
  })
  const mock = await mockBackups(page, {}, {
    start: async (route, state, body) => {
      if (!authenticated) return route.fulfill({ status: 403, json: { detail: { code: 'reauthentication_required', message: 'Confirm password.' } } })
      state.job = job(body.destination, 'queued')
      return route.fulfill({ status: 202, json: state.job })
    },
    read: (route, state) => {
      if (state.job) {
        jobReads++
        if (jobReads === 1) {
          state.phase = 'read-only'
          state.job = job('download', 'capturing')
        } else if (jobReads === 2) {
          return route.fulfill({ status: 503, json: { detail: 'Capture in progress' } })
        } else {
          state.phase = 'open'
          state.job = { ...job('download', 'ready'), expires_at: (Date.now() + 60000) / 1000 }
        }
      }
      return route.fulfill({ json: state })
    }
  })
  await page.goto('/settings/backups')
  await expect(page.getByRole('radio', { name: /Mounted storage/ })).toHaveCount(0)
  await check(page).click()
  await expect(page.getByText('Estimated backup size', { exact: true })).toBeVisible()
  await expect(create(page)).toBeDisabled()
  await publicKey(page).fill('AGE-SECRET-KEY-not-a-recipient')
  await expect(create(page)).toBeDisabled()
  await publicKey(page).fill(recipient)
  await create(page).click()
  await expect(page.getByRole('heading', { name: 'Confirm it’s you' })).toBeVisible()
  await page.getByLabel('Password', { exact: true }).fill('fixture-password')
  await page.getByRole('button', { name: 'Continue', exact: true }).click()
  await expect(page.getByText('Capturing data')).toBeVisible()
  await expect(create(page)).toBeDisabled()
  await expect(page.getByRole('link', { name: 'Download encrypted backup' })).toHaveCount(0)
  await expect(page.getByText('Couldn’t check progress.', { exact: false })).toBeVisible()
  await page.getByRole('button', { name: 'Retry status check' }).click()
  await expect(page.getByText('Encrypted backup ready')).toBeVisible()
  await expect(page.getByText('Available until', { exact: false })).toBeVisible()
  await expect(publicKey(page)).toHaveValue('')
  const link = page.getByRole('link', { name: 'Download encrypted backup' })
  await expect(link).toHaveAttribute('href', '/api/settings/backups/jobs/fixture-job/download')
  await page.screenshot({ path: testInfo.outputPath('backup-download-desktop.png'), animations: 'disabled' })
  const downloaded = page.waitForEvent('download')
  await link.click()
  expect((await downloaded).suggestedFilename()).toBe('fixture.tar.age')
  expect(downloadRequests).toBe(1)
  expect(mock.starts).toEqual(Array(2).fill({ destination: 'download', recipient }))
  await expect(page.getByRole('heading', { name: 'Offline restore' })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Read the backup and restore runbook' })).toHaveAttribute('href', /docs\/backups\.md$/)
  await expect(page.getByText('Backup schedule and retention')).toHaveCount(0)
  await expect(page.getByRole('heading', { name: 'Saved backups' })).toHaveCount(0)
  expect(mock.paths).toEqual([])
})

test('the download link disappears at expiry without reloading or disabling new backups', async ({ page }) => {
  const now = new Date('2026-07-18T10:00:00Z')
  await page.clock.install({ time: now })
  await mockBackups(page, { job: { ...job('download', 'ready'), expires_at: (now.valueOf() + 60000) / 1000 } })
  await page.goto('/settings/backups')
  const link = page.getByRole('link', { name: 'Download encrypted backup' })
  await expect(link).toBeVisible()
  await page.clock.fastForward(61000)
  await expect(link).toHaveCount(0)
  await expect(page.getByText('Backup download expired')).toBeVisible()
  await expect(check(page)).toBeEnabled()
})
