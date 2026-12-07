import { activeExecution, failedExecution } from './run-timing'

export function recordedStatus (rows, incomplete) {
  if (!rows.length) return incomplete ? 'unknown' : 'not observed'
  if (rows.some(row => failedExecution(row.node.status))) return 'failed'
  if (rows.some(row => row.node.reported_outcome)) return 'report blocked'
  if (rows.some(row => activeExecution(row.node.status))) return 'running'
  if (rows.some(row => ['unknown', 'interrupted'].includes(row.node.status))) return 'unknown'
  return rows.length === 1 ? rows[0].node.status : 'completed'
}

export function branchStatus (step, observations) {
  if (!step.when) return null
  const decided = (observations.get(step.when.decision) || []).map(row => row.node.workspace_branch).filter(Boolean)
  if (decided.length !== 1) return null
  return decided[0] === step.when.equals ? 'Not reached' : 'Not taken'
}

export function workspaceCanvas (steps, observations, incomplete) {
  return {
    mode: 'definition',
    nodes: steps.map(step => ({
      id: step.id, label: step.title,
      kind: step.kind === 'group' ? 'loop' : step.kind === 'decision' ? 'condition' : step.kind,
      category: step.kind === 'group' ? 'Group' : step.kind === 'agent' ? 'Agent call' : undefined,
      parent_id: step.parent,
      description: step.branch,
      status: observations ? (observations.has(step.id) ? recordedStatus(observations.get(step.id), incomplete) : branchStatus(step, observations)?.toLowerCase() || recordedStatus([], incomplete)) : undefined
    })),
    edges: steps.flatMap(step => (step.after || []).map(source => ({ id: `${source}/${step.id}`, source, target: step.id, label: step.branch || '' })))
  }
}
