/** Small formatting helpers shared by the list and the detail panes. */

const AVATAR_COLORS = ['agent-color', 'session-color', 'workflow-color']
const graphemes = globalThis.Intl?.Segmenter ? new Intl.Segmenter(undefined, { granularity: 'grapheme' }) : null
const letters = value => graphemes ? [...graphemes.segment(value)].map(item => item.segment) : [...value]

export function avatarStyle (seed = '') {
  let hash = 0
  for (let i = 0; i < seed.length; i += 1) hash = (hash * 31 + seed.charCodeAt(i)) >>> 0
  const color = `var(--${AVATAR_COLORS[hash % AVATAR_COLORS.length]})`
  return { background: `color-mix(in srgb, ${color} 13%, var(--surface-panel))`, color }
}

export function initials (text = '?') {
  const words = String(text ?? '').trim().split(/[\s_-]+/).filter(Boolean)
  if (!words.length) return '?'
  if (words.length === 1) return letters(words[0]).slice(0, 2).join('').toUpperCase()
  return (letters(words[0])[0] + letters(words.at(-1))[0]).toUpperCase()
}

export function shortTime (seconds) {
  if (!seconds) return ''
  const date = new Date(seconds * 1000)
  const now = new Date()
  const sameDay = date.toDateString() === now.toDateString()
  if (sameDay) return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  const days = Math.round((now - date) / 86400000)
  if (days < 7) return date.toLocaleDateString([], { weekday: 'short' })
  return date.toLocaleDateString([], { day: '2-digit', month: 'short' })
}

export function fullTime (value) {
  if (typeof value !== 'number' && (typeof value !== 'string' || !value.trim())) return ''
  const seconds = Number(value)
  const date = new Date(Number.isFinite(seconds) ? seconds * 1000 : value)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString()
}

export function scheduleTime (value, timezone) {
  if (!value) return ''
  try {
    return new Intl.DateTimeFormat([], {
      weekday: 'short',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      timeZone: timezone,
      timeZoneName: 'short'
    }).format(new Date(value))
  } catch {
    return new Date(value).toLocaleString()
  }
}

export function compactChars (chars) {
  if (!chars) return '0'
  if (chars >= 1_000_000) return `${+(chars / 1_000_000).toFixed(1)}M`
  return `${Math.round(chars / 1000)}k`
}

export function duration (from, to) {
  if (!from || !to) return ''
  const total = Math.max(0, Math.round(to - from))
  if (total < 60) return `${total}s`
  if (total < 3600) return `${Math.floor(total / 60)}m ${total % 60}s`
  return `${Math.floor(total / 3600)}h ${Math.floor((total % 3600) / 60)}m`
}

export const RUN_TONE = {
  completed: 'success',
  running: 'accent',
  started: 'accent',
  failed: 'danger',
  terminated: 'danger',
  timed_out: 'danger',
  canceled: 'warning'
}

export function runStatusLabel (value) {
  const label = (value || 'unknown').toLowerCase().replaceAll('_', ' ')
  return label[0].toUpperCase() + label.slice(1)
}

export function runTriggerLabel (value) {
  const trigger = value?.toLowerCase()
  if (trigger === 'schedule') return 'Scheduled'
  if (trigger === 'self_heal') return 'Self-heal'
  if (!trigger) return '—'
  const label = trigger.replaceAll('_', ' ')
  return label[0].toUpperCase() + label.slice(1)
}

/** Turns a unified diff into lines the template can colour without a parser. */
export function diffLines (diff) {
  return (diff || '(new file)').split('\n').map((text) => ({
    text,
    cls: text.startsWith('+') ? 'diff-add' : text.startsWith('-') ? 'diff-del'
      : text.startsWith('@@') ? 'diff-meta' : ''
  }))
}
