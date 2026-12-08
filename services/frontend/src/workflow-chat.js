import { messageOrigin } from './message-origin.js'

const relations = new Set(['start', 'activity', 'progress', 'result'])
const active = new Set(['started', 'running', 'healing', 'finishing', 'retrying'])

// Group only by server-recorded execution lineage, never by proximity or workflow
// name: independent schedules can overlap in a shared chat.
export function workflowChatEntries (messages, currentRun) {
  const entries = []
  const runs = new Map()
  for (const message of messages) {
    const origin = messageOrigin(message.meta, message.role)
    const info = message.meta?.workflow_attempt
    if (message.role !== 'assistant' || origin?.kind !== 'workflow' || !origin.workflow_id || !relations.has(origin.relation) ||
      (!info && currentRun?.workflow_id !== origin.workflow_id) ||
      (origin.relation === 'activity' && !message.meta?.workflow_call)) {
      entries.push({ key: message.id, message })
      continue
    }
    const rootId = info?.root_id || origin.workflow_id
    let run = runs.get(rootId)
    if (!run) {
      run = { key: `run:${rootId}`, workflow: origin.workflow, attempts: new Map() }
      runs.set(rootId, run)
      entries.push(run)
    }
    let attempt = run.attempts.get(origin.workflow_id)
    if (!attempt) {
      attempt = { id: origin.workflow_id, number: info?.attempt || origin.attempt || 1, startedAt: info?.started_at, endedAt: info?.ended_at, status: info?.status, healing: info?.healing, finishing: info?.finishing, calls: [], timeline: [] }
      run.attempts.set(attempt.id, attempt)
    }
    if (origin.trigger && origin.trigger !== 'unknown') attempt.trigger = origin.trigger
    if (origin.relation === 'start') {
      attempt.startMessage = message
      attempt.startedAt ??= message.created_at
    } else if (origin.relation === 'result') {
      attempt.result = message
      attempt.status = origin.status || attempt.status || (currentRun?.workflow_id === attempt.id ? currentRun.status : null) || 'completed'
      attempt.endedAt ??= message.created_at
      if (attempt.status !== 'completed') attempt.timeline.push({ kind: 'error', message })
    } else if (origin.relation === 'progress') {
      attempt.draft = message
    } else {
      attempt.calls.push(message)
      attempt.timeline.push({ kind: 'call', message })
    }
  }
  return entries.map(entry => {
    if (!entry.attempts) return entry
    const attempts = [...entry.attempts.values()].sort((a, b) => a.number - b.number)
    const first = attempts[0], latest = attempts.at(-1)
    const currentStatus = currentRun?.workflow_id === latest.id ? currentRun.status : null
    const status = latest.healing || currentStatus === 'healing' ? 'healing'
      : (latest.finishing || currentStatus === 'finishing') && !latest.result ? 'finishing'
        : (latest.status || currentStatus || (latest.startMessage ? 'running' : 'unknown'))
    const live = active.has(status)
    return {
      key: entry.key, workflow: entry.workflow, attempts, latest, live, status,
      trigger: first.trigger || latest.trigger,
      startedAt: first.startedAt, endedAt: live ? null : latest.endedAt,
      result: !live && status === 'completed' ? latest.result : null
    }
  })
}

// The full message (including original Markdown and diagnostic IDs) is kept
// behind disclosure. Don't repeat its generated status heading or cause line.
export function failureSummary (message) {
  const paragraph = (message?.content || '').split(/\n\s*\n/).map(part => part.trim())
    .find(part => part && !/^\*\*Run [\w ]+\*\*$/i.test(part) && !/^Run ID:/i.test(part)) || ''
  const firstLine = paragraph.split(/\nCaused by:/i)[0].replace(/\s+/g, ' ')
  return firstLine.length > 260 ? `${firstLine.slice(0, 257).trimEnd()}…` : firstLine
}