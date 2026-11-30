export async function openAgentSection (page, section) {
  const editor = page.locator('.profile-editor')
  await editor.waitFor({ state: 'visible' })
  const select = editor.getByRole('combobox', { name: 'Agent editor section', exact: true })
  if (await select.isVisible()) await select.selectOption(section)
  else await editor.getByRole('tab', { name: { identity: 'Identity & instructions', model: 'Model & reasoning', access: 'Tools & projects', delegation: 'Delegation & memory', advanced: 'Environment & extensions' }[section], exact: true }).click()
}
