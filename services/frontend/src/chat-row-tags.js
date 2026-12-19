// The chat title remains the accessible name; the row describes these tags separately.
export function chatRowTags (chat, preferences, agents, workflows) {
  if (preferences.chatRowLayout !== 'details') return []
  const tags = []
  if (preferences.chatTagAgent) {
    const agent = agents.find(item => item.id === chat.agent_id) || (chat.agent_name
      ? { id: chat.agent_id, name: chat.agent_name } : null)
    if (agent) tags.push({ key: 'agent', label: agent.chat_list_name || agent.name, title: agent.name, agent })
  }
  const files = chat.workspace_file_count
  if (preferences.chatTagWorkspace && files > 0) {
    const count = `${files} ${files === 1 ? 'file' : 'files'}`
    tags.push({ key: 'workspace', icon: 'folder_open', prefix: 'Workspace · ', label: count })
  }
  if (preferences.chatTagCli && chat.cli_origin) {
    const { device_host: device, server_host: server } = chat.cli_origin
    const host = device || server
    const prefix = host ? 'CLI · ' : ''
    const label = host || 'CLI'
    const title = device && server && device !== server ? `${prefix}${label} · Denkzeug host: ${server}` : undefined
    tags.push({ key: 'cli', icon: 'terminal', prefix, label, title })
  }
  if (preferences.chatTagWorkflow && chat.source_workflow) {
    const workflow = workflows.find(item => item.name === chat.source_workflow)
    const name = workflow?.title || chat.source_workflow
    const label = workflow?.settings?.chat_list_name || name
    tags.push({ key: 'workflow', icon: 'account_tree', prefix: 'Workflow · ', label, title: `Workflow · ${name}` })
  }
  return tags
}
