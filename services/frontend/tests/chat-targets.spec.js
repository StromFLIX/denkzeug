import { test, expect } from './account-fixture.js'
import { mockAgents } from './agent-fixture.js'

for (const width of [1280, 390, 320]) {
  test.describe(`${width}px`, () => {
    test.use({ hasTouch: width <= 900 })
    test('pick a named CLI and send only after its session is ready', async ({ page, context }) => {
      await page.setViewportSize({ width, height: width <= 900 ? 844 : 880 })
      const state = await mockAgents(context)
      const agent = state.addAgent('Marvin – Denkzeug')
      state.settings.default_agent_id = agent.id
      const last_seen_at = Date.now() / 1000
      await context.route('**/api/cli/v1/targets', route => route.fulfill({ json: { origin: 'https://app.denkzeug.ai', devices: [
        { id: 'home', name: 'home-server-1', connected: true, can_start: true, last_seen_at },
        { id: 'dev', name: 'dev-workstation', connected: true, can_start: false, last_seen_at },
        { id: 'lap', name: 'studio-laptop', connected: false, can_start: false, last_seen_at: last_seen_at - 3 * 86400 }
      ] } }))
      let polls = 0
      let launchBody
      const { promise: ready, resolve: finishLaunch } = Promise.withResolvers()
      await context.route('**/api/cli/v1/launches/home', route => {
        launchBody = route.request().postDataJSON()
        return route.fulfill({ status: 202, json: { id: 'launch-1', state: 'queued' } })
      })
      await context.route('**/api/cli/v1/launches/launch-1', async route => {
        expect(state.sent).toHaveLength(0)
        if (++polls === 1) return route.fulfill({ json: { id: 'launch-1', state: 'claimed' } })
        await ready
        state.chats['cli-chat'] = { ...state.data, messages: [], active_turn: null, outputs: [], chat: {
          ...state.data.chat, id: 'cli-chat', title: 'New chat', agent_id: agent.id, agent_name: agent.name,
          cli: { connected: true, browser_enabled: true, device_name: 'home-server-1' }
        } }
        return route.fulfill({ json: { id: 'launch-1', state: 'ready', chat_id: 'cli-chat' } })
      })
      if (process.env.TARGET_PREVIEWS) await page.addInitScript(() => {
        localStorage.setItem('nautionette.preferences.v1', JSON.stringify({ theme: 'nebula' }))
      })
      await page.goto('/chats')
      await page.getByRole('button', { name: 'New chat', exact: true }).click()
      await expect(page).toHaveURL('/chats?welcome=1')
      await expect(page.getByRole('textbox', { name: 'Message', exact: true })).toBeFocused()
      const trigger = page.getByRole('button', { name: 'Run on: Denkzeug - app.denkzeug.ai' })
      const agentPicker = page.getByRole('button', { name: 'Select agent', exact: true })
      const agentLabel = agentPicker.locator('.composer__quick-agent-label')
      const targetLabel = trigger.locator('.target-label')
      const send = page.getByRole('button', { name: 'Send message', exact: true })
      await expect(agentPicker).toHaveAccessibleDescription('Current agent: Marvin – Denkzeug')
      if (width <= 900) {
        await expect(agentLabel).toBeHidden()
        await expect(targetLabel).toBeHidden()
        await expect(agentPicker.locator('.agent-avatar')).toBeVisible()
        await expect(trigger.locator('.material-icons').first()).toHaveText('cloud_queue')
        const [agentBox, targetBox, sendBox] = await Promise.all([agentPicker.boundingBox(), trigger.boundingBox(), send.boundingBox()])
        for (const box of [agentBox, targetBox]) {
          expect(box.width).toBeGreaterThanOrEqual(44)
          expect(box.height).toBeGreaterThanOrEqual(44)
          expect(Math.abs(box.y + box.height / 2 - sendBox.y - sendBox.height / 2)).toBeLessThan(3)
        }
        expect(agentBox.x + agentBox.width).toBeLessThanOrEqual(targetBox.x)
        expect(targetBox.x + targetBox.width).toBeLessThanOrEqual(sendBox.x)
        if (process.env.TARGET_PREVIEWS) await page.screenshot({ path: `/workspace/target-closed-${width}.png`, animations: 'disabled' })
      } else {
        await expect(agentLabel).toBeVisible()
        await expect(targetLabel).toBeVisible()
      }
      await trigger.click()
      const menu = page.getByRole('dialog', { name: 'Where this chat runs' })
      await expect(menu.getByRole('button', { name: /home-server-1/ })).toBeEnabled()
      await expect(menu.getByRole('button', { name: /dev-workstation.*Existing chats only/ })).toBeDisabled()
      await expect(menu.getByRole('button', { name: /studio-laptop/ })).toHaveCount(0)
      await expect(menu.getByRole('button', { name: 'Browse CLI devices…' })).toBeVisible()
      const bounds = await menu.boundingBox()
      expect(bounds.x).toBeGreaterThanOrEqual(0)
      expect(bounds.x + bounds.width).toBeLessThanOrEqual(width)
      if (process.env.TARGET_PREVIEWS) {
        await page.screenshot({ path: `/workspace/target-${width}.png`, animations: 'disabled' })
      }
      await menu.getByRole('button', { name: /home-server-1/ }).click()
      const cliTrigger = page.getByRole('button', { name: 'Run on: CLI · home-server-1' })
      await expect(cliTrigger.locator('.material-icons').first()).toHaveText('terminal')
      await expect(page.getByRole('button', { name: 'Select agent', exact: true })).toBeVisible()
      await expect(page.getByRole('button', { name: 'Attach files' })).toHaveCount(0)
      const draft = page.getByPlaceholder('Ask, build, or automate…')
      await draft.fill('Where are you running?')
      expect(launchBody).toBeUndefined()
      expect(state.created).toEqual([])
      const composer = page.locator('.composer--welcome')
      try {
        const before = await composer.boundingBox()
        await send.click()
        const progress = page.getByRole('list', { name: 'Chat progress' }).getByText('Starting on home-server-1…')
        await expect(progress).toBeVisible()
        await expect(draft).toHaveValue('Where are you running?')
        await expect(send).toBeVisible()
        await expect(send).toBeDisabled()
        await expect(cliTrigger).toBeDisabled()
        await expect(composer.getByRole('list', { name: 'Chat progress' })).toHaveCount(0)
        const [after, statusBox] = await Promise.all([composer.boundingBox(), progress.boundingBox()])
        expect(after.height).toBeCloseTo(before.height, 0)
        expect(statusBox.y + statusBox.height).toBeLessThan(after.y)
        if (process.env.TARGET_PREVIEWS) await page.screenshot({ path: `/workspace/target-starting-${width}.png`, animations: 'disabled' })
      } finally {
        finishLaunch()
      }
      await expect(page).toHaveURL('/chats/cli-chat')
      await page.locator('.chat-heading__trigger').click()
      const details = page.getByRole('dialog', { name: 'Chat details' })
      await expect(details.getByText('CLI device', { exact: true })).toBeVisible()
      await expect(details.getByText('home-server-1', { exact: true })).toBeVisible()
      await expect(details.getByText('Connected · Browser prompts enabled', { exact: true })).toBeVisible()
      await page.getByRole('button', { name: 'Close chat details' }).click()
      await expect.poll(() => state.sent.map(message => message.text)).toEqual(['Where are you running?'])
      const cli = state.chats['cli-chat']
      cli.active_turn = { id: 'cli-turn', user_id: cli.messages[0].id, steps: [], chat_activity: true }
      const progress = page.getByRole('list', { name: 'Chat progress' })
      await expect(progress.getByRole('listitem')).toHaveText(['Chat started on home-server-1 (complete)', 'Starting…'])
      cli.active_turn = null
      await expect(progress).toHaveCount(0)
      expect(launchBody).toEqual({ agent_id: agent.id })
      expect(state.created).toEqual([])
      await expect(page.getByRole('button', { name: /^Run on:/ })).toHaveCount(0)
      await page.reload()
      await page.locator('.chat-heading__trigger').click()
      await expect(details.getByText('home-server-1', { exact: true })).toBeVisible()
    })
  })
}

for (const width of [1280, 390]) {
  test(`browse CLI devices beyond the three shortcuts at ${width}px`, async ({ page, context }) => {
    await page.setViewportSize({ width, height: 844 })
    await mockAgents(context)
    const now = Date.now() / 1000
    const devices = [
      ...Array.from({ length: 28 }, (_, index) => ({ id: `ready-${index}`, name: `ready-machine-${index}`, connected: true, can_start: true, last_seen_at: now - index })),
      { id: 'dev', name: 'dev-workstation', connected: true, can_start: false, last_seen_at: now },
      { id: 'lap', name: 'studio-laptop', connected: false, can_start: false, last_seen_at: now - 3 * 86400 }
    ]
    await context.route('**/api/cli/v1/targets', route => route.fulfill({ json: { origin: '', devices } }))
    const launchRequests = []
    page.on('request', request => { if (request.url().includes('/api/cli/v1/launches/')) launchRequests.push(request.url()) })
    if (process.env.TARGET_PREVIEWS) await page.addInitScript(() => {
      localStorage.setItem('nautionette.preferences.v1', JSON.stringify({ theme: 'nebula' }))
    })
    await page.goto('/')
    const trigger = page.getByRole('button', { name: /^Run on: Denkzeug/ })
    const menu = page.getByRole('dialog', { name: 'Where this chat runs' })
    const browse = menu.getByRole('button', { name: 'Browse CLI devices…' })
    const dialog = page.getByRole('dialog', { name: 'CLI devices', exact: true })
    const search = dialog.getByRole('searchbox', { name: 'Search CLI devices' })
    const filter = name => dialog.getByRole('button', { name, exact: true })
    await page.getByPlaceholder('Ask, build, or automate…').fill('Keep this draft')
    await trigger.click()
    await expect(menu.locator('.target-row')).toHaveCount(4) // Hosted plus three ready CLI shortcuts.
    await expect(menu.getByRole('button', { name: /ready-machine-2 / })).toBeVisible()
    await expect(menu.getByRole('button', { name: /ready-machine-3 / })).toHaveCount(0)
    await browse.click()
    await expect(menu).toBeHidden()
    await expect(dialog).toBeVisible()
    await expect(dialog.getByRole('status')).toHaveText('30 devices')
    if (width === 390) {
      const sheet = dialog.locator('.target-browser')
      await expect.poll(async () => Math.round((await sheet.boundingBox()).width)).toBe(width)
      await expect.poll(async () => (await sheet.boundingBox()).height).toBeGreaterThanOrEqual(840)
      await expect(dialog.getByRole('button', { name: 'Close CLI devices' })).toBeFocused()
    } else await expect(search).toBeFocused()
    if (process.env.TARGET_PREVIEWS) await page.screenshot({ path: `/workspace/cli-browser-${width}.png`, animations: 'disabled' })
    await filter('Connected').click()
    await expect(dialog.getByRole('status')).toHaveText('29 devices')
    await filter('Ready to start').click()
    await expect(dialog.getByRole('status')).toHaveText('28 devices')
    await filter('Offline').click()
    await expect(dialog.getByRole('button', { name: /studio-laptop.*Offline.*3 days ago/ })).toBeDisabled()
    await search.fill('ready-machine-27')
    await expect(dialog.getByRole('status')).toHaveText('No devices match your search and filters.')
    await filter('All').click()
    await search.fill(' READY-MACHINE-27 ')
    await expect(dialog.getByRole('status')).toHaveText('1 device')
    await dialog.getByRole('button', { name: /ready-machine-27/ }).click()
    await expect(dialog).toBeHidden()
    const selected = page.getByRole('button', { name: 'Run on: CLI · ready-machine-27' })
    await expect(selected).toBeFocused()
    await expect(page.getByPlaceholder('Ask, build, or automate…')).toHaveValue('Keep this draft')
    expect(launchRequests).toEqual([])

    // The chosen device stays visible even after it disconnects.
    devices[27].connected = false
    devices[27].can_start = false
    await selected.click()
    await expect(menu.locator('.target-row')).toHaveCount(4)
    await expect(menu.getByRole('button', { name: /ready-machine-27.*Offline/ })).toBeDisabled()
    await expect(menu.getByRole('button', { name: /ready-machine-27/ })).toHaveAttribute('aria-pressed', 'true')
  })
}

for (const width of [1280, 390]) {
  test(`CLI chats reuse the composer and preferences at ${width}px`, async ({ page, context }) => {
    await page.setViewportSize({ width, height: 844 })
    const state = await mockAgents(context)
    const cli = {
      connected: true, browser_enabled: true, device_name: 'Lab', session_id: '6a2571a7-99b2-49cf-a8ea-a40cec4cb108',
      runtime_current: true, selection_pending: false,
      runtime: { model: 'test/plain', reasoning: 'off', models: [
        { id: 'test/plain', name: 'Plain', efforts: ['off'], images: false },
        { id: 'test/vision', name: 'Vision', efforts: ['off', 'low'], images: true }
      ], tools: ['read'], tool_previews: false, device_host: 'lab-01', server_host: 'app.denkzeug.ai' }
    }
    state.data.chat = { ...state.data.chat, agent_name: 'Marvin', cli }
    if (process.env.TARGET_PREVIEWS) await page.addInitScript(() => {
      localStorage.setItem('nautionette.preferences.v1', JSON.stringify({ theme: 'nebula' }))
    })
    const selections = []
    await context.route('**/api/chats/alpha', async route => {
      if (route.request().method() !== 'PATCH') return route.fallback()
      const payload = route.request().postDataJSON()
      expect(Object.keys(payload)).toEqual(['cli_selection'])
      selections.push(payload.cli_selection)
      cli.selection_pending = true
      cli.selection_error = false
      return route.fulfill({ json: state.data.chat })
    })
    await context.route('**/api/chats/alpha/attachments?*', route => route.fulfill({ json: {
      id: 'img_test', mime_type: 'image/png', name: 'test.png', size: 1
    } }))
    await page.goto('/chats/alpha')
    const toolbar = page.locator('.composer .composer__bar')
    const settings = toolbar.getByRole('button', { name: 'Chat configuration' })
    const agent = toolbar.getByRole('button', { name: 'Select agent' })
    await expect(agent).toContainText('Marvin')
    await expect(agent).toBeDisabled()
    await expect(toolbar.getByRole('button', { name: 'Attach images' })).toBeDisabled()
    if (process.env.TARGET_PREVIEWS) await page.locator('.composer').screenshot({ path: `/workspace/cli-composer-${width}.png` })
    await settings.click()
    const panel = page.getByRole('region', { name: 'Chat preferences' })
    const model = panel.getByRole('button', { name: 'Select model' })
    const reasoning = panel.getByRole('button', { name: 'Reasoning effort' })
    await expect(panel).toContainText('Lab · Connected')
    await expect(model).toContainText('Plain')
    for (const name of ['Select agent', 'Select agent set', 'Select tools', 'Select projects', 'Select extensions']) {
      await expect(panel.getByRole('button', { name, exact: true })).toBeDisabled()
    }
    await expect(reasoning).toContainText('Off')
    await expect(reasoning).toBeDisabled()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    if (process.env.TARGET_PREVIEWS) await page.locator('.composer').screenshot({ path: `/workspace/cli-preferences-${width}.png` })
    await model.click()
    const search = page.getByPlaceholder('Search models')
    await expect(search).toBeFocused()
    await search.fill(state.catalog.models[0].id)
    await expect(page.getByText('No model matches that.')).toBeVisible()
    await search.fill('Vision')
    await search.press('Enter')
    await expect(panel.getByRole('status')).toHaveText('Waiting for the CLI to apply changes…')
    await expect(model).toBeDisabled()
    await expect(reasoning).toBeDisabled()
    expect(selections).toEqual([{ model: 'test/vision', reasoning: 'off' }])
    Object.assign(cli.runtime, selections[0])
    cli.selection_pending = false
    await expect(model).toContainText('Vision')
    await reasoning.click()
    await expect(page.getByRole('menuitemradio', { name: 'Provider default' })).toHaveCount(0)
    await page.getByRole('menuitemradio', { name: 'Low' }).click()
    await expect(panel.getByRole('status')).toHaveText('Waiting for the CLI to apply changes…')
    expect(selections[1]).toEqual({ model: 'test/vision', reasoning: 'low' })
    cli.selection_pending = false
    cli.selection_error = true
    await expect(panel.getByRole('status')).toContainText('could not apply those settings')
    await expect(reasoning).toContainText('Off')
    await reasoning.click()
    await page.getByRole('menuitemradio', { name: 'Low' }).click()
    await expect(panel.getByRole('status')).toHaveText('Waiting for the CLI to apply changes…')
    expect(selections[2]).toEqual({ model: 'test/vision', reasoning: 'low' })
    Object.assign(cli.runtime, selections[2])
    cli.selection_pending = false
    await expect(reasoning).toContainText('Low')

    // The CLI requires an explicit level; changing to Plain cannot carry over Low.
    await model.click()
    await search.fill('Plain')
    await search.press('Enter')
    await expect(panel.getByRole('status')).toHaveText('Waiting for the CLI to apply changes…')
    expect(selections[3]).toEqual({ model: 'test/plain', reasoning: 'off' })
    cli.selection_pending = false
    cli.runtime.models = cli.runtime.models.filter(item => item.id === cli.runtime.model)
    await expect(model).toContainText('Vision')
    await expect(model).toBeDisabled()
    await expect(reasoning).toBeEnabled()
    await panel.getByRole('button', { name: 'Close chat preferences' }).click()
    await expect(settings).toBeFocused()
    await expect(page.getByRole('button', { name: 'Attach images' })).toBeVisible()
    await page.locator('.composer input[type=file]').setInputFiles({ name: 'test.png', mimeType: 'image/png', buffer: Buffer.from([1]) })
    await page.getByRole('button', { name: 'Send message', exact: true }).click()
    await expect.poll(() => state.sent.map(message => [message.text, message.attachment_ids])).toEqual([['', ['img_test']]])
    cli.connected = false
    await expect(page.getByRole('textbox', { name: 'Message' })).not.toBeEditable()
    await expect(page.getByRole('button', { name: 'Continue in hosted branch' })).toBeVisible()
    await expect(toolbar.getByRole('button', { name: 'Send message' })).toBeDisabled()
    await settings.click()
    await expect(panel).toContainText('Lab · Offline')
    await expect(model).toContainText('Vision')
    await expect(model).toBeDisabled()
    await expect(reasoning).toBeDisabled()
    await page.getByRole('button', { name: /— chat details/ }).click()
    const details = page.getByRole('dialog', { name: 'Chat details' })
    await expect(details.getByText('Lab (lab-01)')).toBeVisible()
    await expect(details.getByText('app.denkzeug.ai', { exact: true })).toBeVisible()
    await expect(details.getByText('read', { exact: true })).toBeVisible()
    await expect(details.getByText('Not shared')).toBeVisible()
    await expect(details.getByText(`denkzeug --resume ${cli.session_id} --no-share-tool-details`)).toBeVisible()
  })
}

test('a failed launch keeps the draft and does not silently start a hosted chat', async ({ page, context }) => {
  const state = await mockAgents(context)
  await context.route('**/api/cli/v1/targets', route => route.fulfill({ json: { origin: '', devices: [
    { id: 'home', name: 'home-server-1', connected: true, can_start: true, last_seen_at: Date.now() / 1000 }
  ] } }))
  await context.route('**/api/cli/v1/launches/home', route => route.fulfill({ status: 409, json: { detail: 'This CLI cannot start a new chat right now' } }))
  await page.goto('/')
  await page.getByRole('button', { name: /^Run on: Denkzeug/ }).click()
  await page.getByRole('button', { name: /home-server-1.*Can start/ }).click()
  await page.getByPlaceholder('Ask, build, or automate…').fill('Keep this draft')
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect(page.getByText('This CLI cannot start a new chat right now')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Send message', exact: true })).toBeEnabled()
  await expect(page.getByPlaceholder('Ask, build, or automate…')).toHaveValue('Keep this draft')
  expect(state.created).toHaveLength(0)
})
