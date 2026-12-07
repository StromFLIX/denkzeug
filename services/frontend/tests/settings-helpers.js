const agentSections = { identity: 'Identity & instructions', model: 'Model & reasoning', access: 'Tools & projects', delegation: 'Delegation & memory', advanced: 'Environment & extensions', dream: 'Dreaming' }

export async function openAgentSection (page, section) {
  await page.getByRole('button', { name: 'Jump to section', exact: true }).click()
  const list = page.getByRole('list', { name: 'Agent sections' })
  await list.getByRole('button', { name: agentSections[section], exact: true }).click()
  await list.waitFor({ state: 'detached' })
}

export const agentRow = (page, name) => page.locator('.profile-card').filter({ has: page.getByRole('button', { name: `Edit ${name}`, exact: true }) })

export async function settingsAction (page, row, name, options = {}) {
  await row.getByRole('button', { name: /^Actions for/ }).click()
  const action = page.getByRole('menu').getByRole('menuitem', { name, exact: true })
  if (!options.inspect) await action.click()
  return action
}

export async function openSettingsDestination (page, label, parent) {
  const rail = page.getByRole('navigation', { name: 'Settings categories' })
  if (await rail.isVisible()) {
    const direct = rail.getByRole('link', { name: label, exact: true })
    if (!parent || await direct.isVisible()) return direct.click()
    await rail.getByRole('link', { name: parent, exact: true }).click()
  }
  if (parent) {
    const back = page.getByRole('button', { name: `Back to ${parent}`, exact: true })
    if (await back.isVisible()) await back.click()
  }
  const pages = page.getByRole('navigation', { name: `${parent} pages` })
  return pages.getByRole('link').filter({ has: page.getByText(label, { exact: true }) }).click()
}
