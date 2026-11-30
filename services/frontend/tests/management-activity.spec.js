import { test, expect } from './account-fixture.js'
import { mockAgents } from './agent-fixture.js'

for (const width of [1440, 320]) {
  test(`activity has local loading, retry, readable summaries and raw details at ${width}px`, async ({ page, context }) => {
    const state = await mockAgents(context)
    let outage = true, release
    const gate = new Promise(resolve => { release = resolve })
    const at = 1780000000
    await context.route('**/api/events/recent', async route => {
      if (outage) { await gate; return route.fulfill({ status: 503, json: { detail: 'Recent events unavailable' } }) }
      await route.fulfill({ json: { events: [{ kind: 'run.finished', at, workflow: 'Weekly report', workflow_id: 'run-123', status: 'FAILED' }] } })
    })
    await page.setViewportSize({ width, height: 1000 })
    await page.goto('/settings/activity#activity-log')
    await expect(page.getByText('Loading activity…')).toBeVisible()
    await expect(page.getByText('No recent activity.', { exact: false })).toHaveCount(0)
    release()
    await expect(page.getByRole('alert')).toContainText('Recent events unavailable')
    outage = false
    await page.getByRole('button', { name: 'Retry activity' }).click()
    const event = page.getByRole('article').filter({ hasText: 'Workflow run finished' })
    await expect(event).toContainText('Failed')
    await expect(event.getByRole('link', { name: 'Weekly report' })).toHaveAttribute('href', '/runs/run-123')
    await expect(event.locator('time')).toHaveAttribute('datetime', new Date(at * 1000).toISOString())
    await expect(event.locator('pre')).toBeHidden()
    await event.getByText('Raw event JSON', { exact: true }).click()
    await expect(event.locator('pre')).toContainText('run-123')
    state.pendingEvents.push('settings.changed')
    await expect(page.getByRole('heading', { name: 'Instance settings updated' })).toBeVisible()
    await expect(event.locator('pre')).toBeVisible() // Live arrivals must not remount an open disclosure.
    await page.screenshot({ path: `test-results/management-activity-${width}.png` })
    await page.getByRole('searchbox', { name: 'Filter activity' }).fill('no-such-resource')
    await expect(page.getByText('No matching events. Try another filter.')).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  })
}

test('empty activity is not a loading or failure state', async ({ page, context }) => {
  await mockAgents(context)
  await context.route('**/api/events/recent', route => route.fulfill({ json: { events: [] } }))
  await page.goto('/settings/activity')
  await expect(page.getByText('No recent activity. New instance events will appear here automatically.')).toBeVisible()
  await expect(page.getByText('Loading activity…')).toHaveCount(0)
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('live arrivals survive a late recent-events response', async ({ page, context }) => {
  const state = await mockAgents(context)
  let release
  const gate = new Promise(resolve => { release = resolve })
  await context.route('**/api/events/recent', async route => {
    await gate
    return route.fulfill({ json: { events: [{ kind: 'system.start', at: 1780000000, version: 'test' }] } })
  })
  await page.goto('/settings/activity')
  await expect(page.getByText('Loading activity…')).toBeVisible()
  state.pendingEvents.push('settings.changed')
  await expect(page.getByRole('heading', { name: 'Instance settings updated' })).toBeVisible()
  release()
  await expect(page.getByText('Loading activity…')).toHaveCount(0)
  await expect(page.getByRole('heading', { name: 'Backend started' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Instance settings updated' })).toBeVisible()
})

