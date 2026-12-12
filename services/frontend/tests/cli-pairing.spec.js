import { test, expect } from '@playwright/test'

const tools = [
  { name: 'github_list_pull_requests', server: 'github', description: 'View pull requests in repositories.' },
  { name: 'github_list_issues', server: 'github', description: 'View issues in repositories.' },
  { name: 'github_create_pull_request', title: 'Create pull requests', server: 'github', description: 'Open new pull requests in repositories.' },
  { name: 'workflows_list_workflows', server: 'workflows', description: 'List available workflows.' },
  { name: 'workflows_read_workflow', server: 'workflows', description: 'Read an existing workflow.' },
  { name: 'publish_output', server: 'Workspace', description: 'Publish an output to the chat.' },
  { name: 'update_output', server: 'Workspace', description: 'Publish a new revision.' },
  { name: 'read_output', server: 'Workspace', description: 'Read outputs from the chat.' },
  { name: 'list_subagents', server: 'Agents', description: 'List available hosted subagents.' },
  { name: 'call_subagent', server: 'Agents', description: 'Start a hosted subagent.' },
  { name: 'wait_for_subagent', server: 'Agents', description: 'Wait for a hosted subagent.' }
]
const reviewDetails = { name: 'build-server-01', credential_days: 90, tools }

async function mockPairing (page, { signIn = false, reviews = [reviewDetails], conflict = false } = {}) {
  const user = { id: 'alice', username: 'alice', display_name: 'Alice', role: 'member', status: 'active', must_change_password: false }
  let signedIn = !signIn
  let reviewCount = 0
  const decisions = []
  await page.route('**/api/**', route => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    const json = (value, status = 200) => route.fulfill({ json: value, status })
    if (path === '/api/auth/meta') return json({ setup_required: false, registration_mode: 'invite_only', providers: [], native_min_version: 1 })
    if (path === '/api/auth/login') signedIn = true
    if (['/api/auth/me', '/api/auth/login'].includes(path)) {
      return signedIn ? json({ user, csrf_token: 'fixture-csrf', session_id: 'fixture-session' }) : json({}, 401)
    }
    if (path === '/api/cli/v1/device/review') {
      expect(request.headers()['x-csrf-token']).toBe('fixture-csrf')
      if (request.postDataJSON().user_code !== 'ABCD-EFGH') return json({ detail: 'That code is invalid or expired.' }, 404)
      return json(reviews[Math.min(reviewCount++, reviews.length - 1)])
    }
    if (path === '/api/cli/v1/device/decide') {
      expect(request.headers()['x-csrf-token']).toBe('fixture-csrf')
      const decision = request.postDataJSON()
      decisions.push(decision)
      if (conflict && decisions.length === 1) {
        return json({ detail: { code: 'device_tools_changed', message: 'Some selected tools are no longer available. Review your selection again.' } }, 409)
      }
      return json({ approved: decision.approve })
    }
    if (path === '/api/events') return route.fulfill({ contentType: 'text/event-stream', body: 'data: {"kind":"connected"}\n\n' })
    return json({ chats: [], agents: [], models: [], tools: [], workflows: [], runs: [], projects: [] })
  })
  await page.goto('/cli/connect')
  return decisions
}

const codeField = page => page.getByLabel('Device code')
const authorize = page => page.getByRole('button', { name: 'Authorize device' })
const selectAll = page => page.getByRole('checkbox', { name: 'Select all tools' })
const groupCheck = (page, name) => page.getByRole('checkbox', { name, exact: true })
const groupExpand = (page, name) => page.getByRole('button', { name: new RegExp(`^${name} tools,`) })
const search = page => page.getByRole('searchbox', { name: 'Find an available tool' })

async function enterCode (page) {
  await codeField(page).fill('abcd-efgh')
  await codeField(page).press('Enter')
  await expect(page.getByRole('heading', { name: 'Authorize Denkzeug CLI' })).toBeVisible()
}

for (const width of [1440, 390]) {
  test(`pair a local CLI through browser sign-in at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 900 })
    const decisions = await mockPairing(page, { signIn: true })
    await expect(page.getByRole('heading', { name: 'Activate your device' })).toHaveCount(0)
    await page.getByLabel('Username', { exact: true }).fill('alice')
    await page.getByLabel('Password', { exact: true }).fill('long-password-123')
    await page.getByRole('button', { name: 'Sign in', exact: true }).click()
    await expect(page).toHaveURL(/\/cli\/connect$/)
    await expect(codeField(page)).toBeFocused()
    await codeField(page).fill('WWWW-AAAA')
    await page.getByRole('button', { name: 'Continue' }).click()
    await expect(page.getByRole('alert')).toHaveText('That code is invalid or expired.')
    await codeField(page).fill('abcd-efgh')
    await expect(codeField(page)).toHaveValue('ABCDEFGH')
    await page.screenshot({ path: testInfo.outputPath('cli-activate.png'), scale: 'css' })
    await codeField(page).press('Enter')
    await expect(page.getByRole('heading', { name: 'Authorize Denkzeug CLI' })).toBeFocused()
    await expect(page.getByRole('heading', { name: 'Requested permissions' })).toBeVisible()
    await expect(page.getByText('Signed in as @alice')).toBeVisible()
    await expect(page.getByText('build-server-01')).toBeVisible()
    await expect(page.getByText('11 of 11 selected', { exact: true })).toBeVisible()
    await expect(selectAll(page)).toBeChecked()
    for (const group of ['GitHub', 'Denkzeug workflows', 'Workspace', 'Hosted subagents']) {
      await expect(groupCheck(page, group)).toBeChecked()
      await expect(groupExpand(page, group)).toHaveAttribute('aria-expanded', 'false')
    }
    await expect(page.getByRole('checkbox', { name: 'Create pull requests' })).toHaveCount(0)
    expect(await page.locator('.cli-pairing').evaluate(panel => panel.scrollWidth <= panel.clientWidth)).toBe(true)
    await page.screenshot({ path: testInfo.outputPath('cli-consent.png'), scale: 'css' })
    if (width === 390) {
      // Connecting with the defaults sends every reviewed name, not a wildcard.
      await authorize(page).click()
      expect(decisions).toEqual([{ user_code: 'ABCD-EFGH', approve: true, tool_names: tools.map(tool => tool.name).sort() }])
    } else {
      await groupExpand(page, 'GitHub').press('Enter')
      await expect(groupExpand(page, 'GitHub')).toHaveAttribute('aria-expanded', 'true')
      await page.getByRole('checkbox', { name: 'Create pull requests' }).uncheck()
      await expect(groupCheck(page, 'GitHub')).toHaveJSProperty('indeterminate', true)
      await expect(selectAll(page)).toHaveJSProperty('indeterminate', true)
      await search(page).fill('publish a new revision')
      await expect(page.getByRole('checkbox', { name: 'Update output' })).toBeChecked()
      await expect(page.getByRole('checkbox', { name: 'Publish output' })).toHaveCount(0)
      await groupCheck(page, 'Workspace').uncheck() // Deselects the whole group, not just the visible match.
      await search(page).clear()
      await expect(groupExpand(page, 'Workspace')).toHaveAttribute('aria-expanded', 'false')
      await expect(groupCheck(page, 'Workspace')).not.toBeChecked()
      await expect(page.getByText('7 of 11 selected', { exact: true })).toBeVisible()
      await authorize(page).click()
      expect(decisions).toEqual([{ user_code: 'ABCD-EFGH', approve: true, tool_names: tools.filter(tool => tool.server !== 'Workspace' && tool.name !== 'github_create_pull_request').map(tool => tool.name).sort() }])
    }
    await expect(page.getByText(/Device approved. Return to your terminal/)).toBeVisible()
  })
}

test('bulk selection ignores the search filter and can grant no tools', async ({ page }) => {
  const decisions = await mockPairing(page)
  await enterCode(page)
  await search(page).fill('no matches possible')
  await expect(page.getByText('No tools match your search.')).toBeVisible()
  await page.getByRole('button', { name: 'Clear selection' }).click()
  await expect(selectAll(page)).not.toBeChecked()
  await expect(page.getByText('0 of 11 selected')).toBeVisible()
  await selectAll(page).check()
  await expect(page.getByText('11 of 11 selected')).toBeVisible()
  await search(page).clear()
  await expect(groupCheck(page, 'GitHub')).toBeChecked()
  await page.getByRole('button', { name: 'Clear selection' }).click()
  await authorize(page).click()
  await expect(page.getByRole('heading', { name: 'Device authorized' })).toBeVisible()
  expect(decisions).toEqual([{ user_code: 'ABCD-EFGH', approve: true, tool_names: [] }])
})

test('stale selections require review and newly available tools stay unselected', async ({ page }) => {
  const old = tools.slice(0, 2)
  const decisions = await mockPairing(page, { conflict: true, reviews: [
    { ...reviewDetails, tools: old }, { ...reviewDetails, tools: tools.slice(1, 3) }
  ] })
  await enterCode(page)
  await authorize(page).click()
  await expect(page.getByRole('alert')).toContainText('Some selected tools are no longer available')
  await expect(authorize(page)).toHaveCount(0)
  await page.getByRole('button', { name: 'Review tools again' }).click()
  await expect(page.getByText('1 of 2 selected', { exact: true })).toBeVisible()
  await expect(groupExpand(page, 'GitHub')).toHaveAttribute('aria-expanded', 'false')
  await authorize(page).click()
  await expect(page.getByRole('heading', { name: 'Device authorized' })).toBeVisible()
  expect(decisions.map(decision => decision.tool_names)).toEqual([old.map(tool => tool.name).sort(), [tools[1].name]])
})

test('cancel declines the device regardless of tool selection', async ({ page }) => {
  const decisions = await mockPairing(page)
  await enterCode(page)
  await page.getByRole('button', { name: 'Cancel' }).click()
  await expect(page.getByText('Device declined. No credential was issued.')).toBeVisible()
  expect(decisions).toEqual([{ user_code: 'ABCD-EFGH', approve: false, tool_names: [] }])
})
