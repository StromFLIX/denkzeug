import { test, expect, fixtureAccount } from './account-fixture.js'
import { mockAgents } from './agent-fixture.js'

const settings = '/settings/agents/saved-agents'
const visibility = (page, verb, name) => page.getByRole('button', { name: `${verb} ${name} for me`, exact: true })
const quickAgent = (page, name) => page.getByRole('group', { name: 'Quick switch agent' }).getByRole('button', { name, exact: true })

test('eye hides an agent and its chats without changing its settings', async ({ page, context }) => {
  const state = await mockAgents(context)
  const ada = state.addAgent('Ada')
  state.addAgent('Bert')
  state.settings.default_agent_id = ada.id
  Object.assign(state.data.chat, { agent_id: ada.id, agent_name: ada.name })
  await page.goto(settings)
  const hide = visibility(page, 'Hide', 'Ada')
  await expect(hide.locator('.material-icons')).toHaveText('visibility')
  await expect(hide).toBeEnabled()
  await hide.focus()
  await page.keyboard.press('Space')
  const show = visibility(page, 'Show', 'Ada')
  await expect(show).toBeFocused()
  await expect(show.locator('.material-icons')).toHaveText('visibility_off')
  await page.reload()
  await expect(show).toBeEnabled()
  await expect(page.getByRole('button', { name: 'Edit Ada' })).toBeVisible()
  await page.getByRole('link', { name: 'Chats', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Chats with Bert' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Chats with Ada' })).toHaveCount(0)
  const hiddenChatsLink = page.getByRole('link', { name: /^Hidden chats/ })
  await expect(hiddenChatsLink).toBeVisible()
  await expect(page.getByRole('link', { name: state.data.chat.title, exact: true })).toHaveCount(0)
  await hiddenChatsLink.click()
  await expect(page.getByRole('link', { name: state.data.chat.title, exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Hidden chats', level: 1 })).toBeFocused()
  await expect(page.getByRole('heading', { name: 'Hidden chats', level: 2 })).toBeVisible()
  await page.goto('/chats?welcome=1')
  await expect(quickAgent(page, 'Bert')).toBeVisible()
  await expect(quickAgent(page, 'Ada')).toHaveCount(0)
  const picker = page.getByRole('button', { name: 'Select agent', exact: true })
  await expect(picker).toContainText('Global defaults')
  await picker.click()
  await expect(page.getByRole('menuitemradio', { name: 'Bert' })).toBeVisible()
  await expect(page.getByRole('menuitemradio', { name: 'Ada' })).toHaveCount(0)
  await page.goto(settings)
  await expect(show).toBeEnabled()
  await show.click()
  await expect(hide).toBeEnabled()
  await page.getByRole('link', { name: 'Chats', exact: true }).click()
  await expect(page.getByRole('link', { name: state.data.chat.title, exact: true })).toBeVisible()
  await expect(hiddenChatsLink).toHaveCount(0)
  await page.goto('/chats?welcome=1')
  await expect(quickAgent(page, 'Ada')).toBeVisible()
})

test('Hidden chats keeps older conversations and their published outputs reachable on mobile', async ({ page, context }) => {
  const state = await mockAgents(context)
  const ada = state.addAgent('Ada')
  state.hiddenAgentIds.add(ada.id)
  const time = Date.now() / 1000
  const saved = (id, title, agentId, extra = {}) => ({
    chat: { ...state.data.chat, id, title, agent_id: agentId, created_at: time - 90 * 86400, updated_at: time - 90 * 86400, ...extra },
    messages: [], active_turn: null
  })
  const old = saved('older-chat', 'Older published work', ada.id)
  old.outputs = [{ id: 'a'.repeat(32), revision: 1, title: 'Saved drawing', files: [], created_at: time }]
  state.chats = {
    visible: saved('visible', 'Visible parent', null, { updated_at: time }),
    ...Object.fromEntries(Array.from({ length: 50 }, (_, i) => [`archived-${i}`, saved(`archived-${i}`, `Hidden child ${i}`, ada.id, { delegated_parent_chat_id: 'visible' })])),
    'older-chat': old
  }

  await page.setViewportSize({ width: 390, height: 760 })
  await page.goto('/chats')
  const hiddenChatsLink = page.getByRole('link', { name: /^Hidden chats/ })
  await expect(hiddenChatsLink).toContainText('51')
  await expect(page.getByRole('link', { name: 'Visible parent', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: /Expand agent chats for Visible parent/ })).toHaveCount(0)
  await expect(page.getByRole('link', { name: /Hidden child/ })).toHaveCount(0)
  await hiddenChatsLink.click()
  await expect(page.getByRole('link', { name: 'Visible parent', exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: 'Older', exact: true }).click()
  await page.getByRole('link', { name: 'Older published work', exact: true }).click()
  await expect(page).toHaveURL(/\/chats\/older-chat\?archive=1$/)
  await page.getByRole('button', { name: 'Open Workspace', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Open Saved drawing' })).toBeVisible()
  await page.getByRole('button', { name: 'Back to hidden chats' }).click()
  await expect(page.getByRole('link', { name: 'Older published work', exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'Back to chats' }).click()
  await expect(page).toHaveURL(/\/chats$/)
  await expect(hiddenChatsLink).toBeVisible()
})

test('members can change visibility but cannot edit shared agents; hiding all has an undo path', async ({ page, context }) => {
  const state = await mockAgents(context)
  const ada = state.addAgent('Ada')
  state.settings.default_agent_id = ada.id
  await page.route('**/api/auth/me', route => route.fulfill({ json: { ...fixtureAccount, user: { ...fixtureAccount.user, role: 'member' } } }))
  await page.setViewportSize({ width: 390, height: 760 })
  await page.goto(`${settings}?edit=${ada.id}`)
  const hide = visibility(page, 'Hide', 'Ada')
  await expect(hide).toBeEnabled()
  await expect(page.getByRole('button', { name: 'Edit Ada' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'New agent' })).toHaveCount(0)
  state.visibilityFailure = true
  await hide.click()
  await expect(page.getByText('Could not save visibility', { exact: true })).toBeVisible()
  await expect(hide).toBeEnabled()
  state.visibilityFailure = false
  await hide.click()
  await expect(visibility(page, 'Show', 'Ada')).toBeEnabled()
  await page.goto('/chats?welcome=1')
  await expect(page.getByText('You’ve hidden all your agents.', { exact: false })).toBeVisible()
  await page.getByRole('link', { name: 'Show an agent' }).click()
  const show = visibility(page, 'Show', 'Ada')
  await expect(show).toBeEnabled()
  await show.click()
  await expect(hide).toBeEnabled()
  await page.goto('/chats?welcome=1')
  await expect(quickAgent(page, 'Ada')).toBeVisible()
  await page.locator('textarea').fill('Hello Ada')
  await page.getByRole('button', { name: 'Send message', exact: true }).click()
  await expect.poll(() => state.created).toEqual([{ agent_id: ada.id }])
  await page.goto('/settings/agents/providers')
  await expect(page).toHaveURL(/\/chats/)
})
