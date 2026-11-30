const humanize = value => String(value || 'Event').replaceAll(/[._-]/g, ' ').replace(/^./, letter => letter.toUpperCase())
const titles = {
  'chat.created': 'Chat created', 'chat.updated': 'Chat updated', 'chat.deleted': 'Chat removed',
  'chat.message': 'Message received', 'chat.answered': 'Agent reply finished', 'chat.read': 'Chat marked read',
  'chat.queue.changed': 'Chat queue updated', 'chat.output.published': 'Output published', 'chat.output.deleted': 'Output removed',
  'run.started': 'Workflow run started', 'run.finished': 'Workflow run finished', 'run.terminated': 'Workflow run stopped',
  'workflow.published': 'Workflow published', 'workflow.settings': 'Workflow settings updated', 'workflow.deleted': 'Workflow removed',
  'workflow.scheduled': 'Workflow scheduled', 'workflow.unscheduled': 'Workflow schedule removed',
  'settings.changed': 'Instance settings updated', 'system.start': 'Backend started',
  'mcp.oauth.requested': 'Tool sign-in required', 'mcp.oauth.resolved': 'Tool sign-in request resolved',
  'github.mention_submitted': 'GitHub mention sent to an agent', 'github.mention_failed': 'GitHub mention failed',
  'projects.github_event': 'GitHub event received', 'worker.restarted': 'Worker restarted', 'worker.restart_failed': 'Worker restart failed'
}
export function activitySummary (event) {
  const title = titles[event.kind] || humanize(event.kind)
  const status = typeof event.status === 'string' ? humanize(event.status.toLowerCase()) : null
  const outcome = event.error || event.ok === false || /failed|error/.test(event.kind || '') || (typeof event.status === 'number' && event.status >= 400) ? 'Failed' : event.ok === true || (typeof event.status === 'number' && event.status >= 200 && event.status < 300) ? 'Succeeded' : event.configured === true ? 'Connected' : event.configured === false ? 'Disconnected' : status
  const output = event.output_id ? `Output ${event.output_id}${event.revision ? `, revision ${event.revision}` : ''}` : null
  const resource = event.title || event.full_name || event.workflow || event.server || event.integration || event.app || output || event.agent_set || event.agent_id || event.chat_id || event.project_id || event.connection_id || event.run_id || event.workflow_id || (event.mention_id ? `Mention ${event.mention_id}` : null) || 'Instance'
  const runId = event.run_id || (event.kind?.startsWith('run.') ? event.workflow_id : null)
  const link = event.kind === 'chat.deleted' || event.kind === 'workflow.deleted' ? null
    : runId ? `/runs/${encodeURIComponent(runId)}`
      : event.chat_id ? `/chats/${encodeURIComponent(event.chat_id)}`
        : event.workflow ? `/workflows/${encodeURIComponent(event.workflow)}`
          : event.connection_id || event.kind?.startsWith('projects.') ? '/settings/projects#github-app'
            : event.project_id ? '/settings/projects#repositories'
              : event.agent_id ? '/settings/agents#agent-profiles' : null
  return { title, outcome, resource: String(resource), link }
}
