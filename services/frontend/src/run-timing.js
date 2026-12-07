export const activeExecution = status => ['running', 'started', 'scheduled', 'waiting', 'retrying'].includes(status)
export const failedExecution = status => ['failed', 'timed_out', 'terminated', 'interrupted', 'canceled', 'cancelled'].includes(status)

const timestamp = value => value ? Date.parse(value) : NaN

export function elapsed (ms) {
  if (!Number.isFinite(ms) || ms < 0) return '—'
  if (ms < 1000) return `${ms} ms`
  if (ms < 60000) return `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1).replace(/\.?0+$/, '')} s`
  const seconds = Math.floor(ms / 1000), minutes = Math.floor(seconds / 60)
  return minutes < 60 ? `${minutes}m ${seconds % 60}s` : `${Math.floor(minutes / 60)}h ${minutes % 60}m`
}

export function stepTiming (node, observation) {
  const scheduled = timestamp(node.scheduled_at)
  // Describe may retain the previous attempt's start while the next attempt waits.
  const started = node.status === 'retrying' || node.status === 'scheduled' ? NaN : timestamp(node.started_at)
  const earliest = Number.isFinite(scheduled) ? scheduled : started
  const finished = timestamp(node.finished_at)
  const end = Number.isFinite(finished) ? finished : activeExecution(node.status) ? observation : NaN
  const difference = (a, b) => Number.isFinite(b - a) && b >= a ? b - a : null
  const point = ['signal', 'return'].includes(node.kind)
  const first = node.kind === 'activity' && node.attempt === 1
  return { earliest, scheduled, started, finished, end, point,
    elapsed: point ? null : difference(earliest, end),
    execution: node.kind === 'timer' ? null : difference(started, end),
    before: difference(scheduled, Number.isFinite(started) ? started : end),
    beforeKind: node.kind === 'child' || first || (node.kind === 'activity' && node.status === 'scheduled' && !node.attempt) ? 'queue' : 'unclassified' }
}

export function waterfall (graph, fallbackNow) {
  const observation = Number.isFinite(timestamp(graph.observed_at)) ? timestamp(graph.observed_at) : fallbackNow
  const root = graph.nodes.find(node => node.kind === 'workflow')
  const rows = graph.nodes.map(node => ({ node, timing: stepTiming(node, observation) }))
  const stamps = rows.flatMap(({ timing: t }) => [t.earliest, t.started, t.finished, t.end]).filter(Number.isFinite)
  const start = timestamp(root?.started_at)
  const origin = Number.isFinite(start) ? start : Math.min(...stamps)
  const end = Math.max(origin + 1, ...stamps)
  return { rows, origin, end, observation, fromStart: Number.isFinite(start) }
}

export function timingMarks (node, timing) {
  const { earliest, started, finished, end, point, beforeKind } = timing
  if (point) return [{ from: Number.isFinite(finished) ? finished : earliest, kind: failedExecution(node.status) ? 'failure' : 'point' }]
  if (!Number.isFinite(earliest)) return []
  if (!Number.isFinite(end)) return [{ from: earliest, kind: 'point' }]
  if (node.kind === 'timer') return [{ from: earliest, to: end, kind: 'wait' }]
  if (!Number.isFinite(started)) return [{ from: earliest, to: end, kind: beforeKind }]
  return [
    ...(started > earliest ? [{ from: earliest, to: started, kind: beforeKind }] : []),
    { from: started, to: end, kind: failedExecution(node.status) ? 'failure' : 'work' }
  ]
}
