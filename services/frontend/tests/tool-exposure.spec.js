import { test, expect } from './account-fixture.js'
import { mockAgents } from './agent-fixture.js'

const lookup = 'signoz_signoz_list_services'
const create = 'signoz_signoz_create_dashboard'
const update = 'signoz_signoz_update_dashboard'
const repo = 'github_get_commit'

for (const width of [1440, 390, 320]) {
  test(`agent tool exposure keeps access and inheritance separate at ${width}px`, async ({ page, context }) => {
    const state = await mockAgents(context)
    state.catalog.tools = [
      { name: lookup, server: 'signoz' }, { name: create, server: 'signoz' }, { name: update, server: 'signoz' },
      { name: repo, server: 'github' }, { name: 'github_delete_file', server: 'github' }
    ]
    const tools = [lookup, create, update, repo]
    const agent = state.addAgent('Infra', { tools })
    await page.setViewportSize({ width, height: 900 })
    await page.goto(`/settings/agents?edit=${agent.id}#agent-config-tool-exposure`)
    await expect(page.getByRole('tab', { name: 'Tool exposure' })).toHaveAttribute('aria-selected', 'true')
    const panel = page.locator('#agent-config-tool-exposure')
    const agentDefault = panel.getByLabel('Default for Infra', { exact: true })
    const groupDefault = panel.getByLabel('SigNoz group default', { exact: true })
    const toolOverride = panel.getByLabel('List services exposure', { exact: true })
    const search = panel.getByRole('searchbox', { name: 'Find a group or tool' })
    await expect(agentDefault).toHaveValue('direct')
    await panel.getByRole('button', { name: 'SigNoz tools', exact: true }).click()
    await groupDefault.selectOption('searchable')
    await toolOverride.selectOption('direct')
    await expect(panel.getByRole('status').filter({ hasText: '2 direct / 2 searchable' })).toBeVisible()
    await agentDefault.selectOption('searchable')
    const searchableCount = panel.getByRole('status').filter({ hasText: '1 direct / 3 searchable' })
    await expect(searchableCount).toBeVisible()
    await groupDefault.selectOption('')
    await expect(toolOverride).toHaveValue('direct')
    await expect(searchableCount).toBeVisible()
    await groupDefault.selectOption('searchable')
    await search.fill('delete file')
    await expect(panel.getByText('No groups or tools match this search.')).toBeVisible()
    await search.fill('update dashboard')
    await expect(panel.getByLabel('Update dashboard exposure')).toBeVisible()
    await expect(toolOverride).toHaveCount(0)
    await search.clear()
    await expect(toolOverride).toHaveValue('direct')
    expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true)
    if (process.env.TOOL_EXPOSURE_CAPTURE && width !== 320) {
      await search.blur()
      await panel.screenshot({ path: `${process.env.TOOL_EXPOSURE_CAPTURE}/tool-exposure-${width}.png`, animations: 'disabled' })
    }
    await page.getByRole('button', { name: 'Save agent', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Edit Infra', exact: true })).toBeVisible()
    expect(state.agentWrites.at(-1).config).toEqual({
      tools, tool_exposure: { default: 'searchable', groups: { signoz: 'searchable' }, tools: { [lookup]: 'direct' } }
    })
    await page.getByRole('button', { name: 'Edit Infra', exact: true }).click()
    await page.getByRole('tab', { name: 'Tool exposure' }).click()
    await panel.getByRole('button', { name: 'SigNoz tools', exact: true }).click()
    await expect(toolOverride).toHaveValue('direct')
    await expect(groupDefault).toHaveValue('searchable')
    await expect(agentDefault).toHaveValue('searchable')
  })
}
