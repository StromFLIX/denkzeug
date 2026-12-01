/** Token analytics presentation helpers; no estimates or provider calls. */
export const TOKEN_CATEGORIES = [
  { key: 'input', label: 'Uncached input', color: 'var(--accent)' },
  { key: 'output', label: 'Output', color: 'var(--text)' },
  { key: 'cacheRead', label: 'Cache read', color: 'var(--flow-signal)' },
  { key: 'cacheWrite', label: 'Cache write', color: 'color-mix(in srgb, var(--flow-signal) 45%, var(--surface-panel))' }
]
export const BREAKDOWNS = [
  ['models', 'Models'], ['agents', 'Agents'], ['workflows', 'Workflows'], ['users', 'Users'], ['executions', 'Executions']
]
export const CHART_GROUPS = [
  ['models', 'Model'], ['users', 'Owner'], ['workload', 'Workload'], ['agents', 'Agent'], ['workflows', 'Workflow']
]
export const CHART_METRICS = [
  ['tokens', 'Tokens'], ['cost', 'Dollars']
]
export function compactTokens (value) {
  if (value == null) return '—'
  if (value >= 1e9) return `${(value / 1e9).toFixed(2)}B`
  if (value >= 1e6) return `${(value / 1e6).toFixed(2)}M`
  if (value >= 1e3) return `${(value / 1e3).toFixed(1)}K`
  return value.toLocaleString()
}
export function compactUsd (value) {
  if (value == null || !Number.isFinite(value)) return '—'
  if (value === 0) return '$0.00'
  if (value >= 1e6) return `$${(value / 1e6).toFixed(2)}M`
  if (value >= 1e3) return `$${(value / 1e3).toFixed(2)}K`
  if (value >= 1) return `$${value.toFixed(2)}`
  if (value >= 0.01) return `$${value.toFixed(3)}`
  return `$${value.toFixed(4)}`
}
export function exactUsd (value) {
  if (value == null || !Number.isFinite(value)) return '—'
  if (value === 0) return '$0.00'
  if (value >= 1) return `$${value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
  if (value >= 0.01) return `$${value.toFixed(4)}`
  return `$${value.toFixed(6)}`
}
export function axisUsd (value, ceiling = value) {
  if (value == null || !Number.isFinite(value)) return '—'
  if (value === 0) return '$0'
  if (value >= 1e6) return `$${(value / 1e6).toFixed(1)}M`
  if (value >= 1e3) return `$${(value / 1e3).toFixed(1)}K`
  if (ceiling >= 100) return `$${Math.round(value)}`
  if (ceiling >= 10) return `$${Number(value.toFixed(1))}`
  if (ceiling >= 0.1) return `$${value.toFixed(2)}`
  if (ceiling >= 0.01) return `$${value.toFixed(3)}`
  return `$${value.toFixed(4)}`
}
export function costCeiling (values = []) {
  const rawMax = Math.max(0, ...values.filter(v => Number.isFinite(v) && v > 0))
  if (rawMax <= 0) return 1
  const mag = 10 ** Math.floor(Math.log10(rawMax))
  const norm = rawMax / mag
  const step = [1, 2, 4, 5, 8, 10].find(candidate => candidate >= norm) || 10
  return step * mag
}
export function addDays (day, count) {
  const date = new Date(`${day}T12:00:00Z`)
  date.setUTCDate(date.getUTCDate() + count)
  return date.toISOString().slice(0, 10)
}
export function dateRange (days = 30, timezone = 'UTC', now = new Date()) {
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone: timezone, year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(now)
  const part = key => parts.find(item => item.type === key).value
  const end = `${part('year')}-${part('month')}-${part('day')}`
  return { start: addDays(end, 1 - days), end }
}
const dates = [false, true].map(withYear => new Intl.DateTimeFormat(undefined, {
  day: 'numeric', month: 'short', timeZone: 'UTC', ...(withYear ? { year: 'numeric' } : {})
}))
export function dateLabel (day, withYear = false) {
  const date = new Date(`${day}T12:00:00Z`)
  return Number.isFinite(date.getTime()) ? dates[Number(withYear)].format(date) : ''
}
export function share (tokens, total) {
  return tokens == null || !total ? '—' : `${(tokens / total * 100).toFixed(1)}%`
}
