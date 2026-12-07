/** Pure helpers for Model Tiers scatter plot, formatting, and Pareto visualization. */

export const TIER_ORDER = ['cheap', 'general', 'smart', 'genius']

export const TIER_META = {
  cheap: { label: 'Basic', color: 'var(--text-muted)' },
  general: { label: 'General', color: 'var(--success)' },
  smart: { label: 'Smart', color: 'var(--accent)' },
  genius: { label: 'Genius', color: 'var(--session-color)' }
}

export function formatUsd (value) {
  if (value == null || !Number.isFinite(value)) return '—'
  if (value === 0) return 'Free'
  if (value < 0.01) return `$${value.toFixed(4)}`
  if (value < 1) return `$${value.toFixed(3)}`
  return `$${value.toFixed(2)}`
}

export const formatUsdPerMillion = formatUsd

export function modelCostPer100 (model) {
  if (!model) return null
  if (model.usd_per_100_requests != null && Number.isFinite(model.usd_per_100_requests)) {
    return model.usd_per_100_requests
  }
  return model.composite_usd_per_million
}

export function modelOutputTokensPerRequest (model) {
  const out100 = model?.tokens_per_100_requests?.output ?? model?.openrouter_tokens_per_100_requests?.output
  if (out100 == null || !Number.isFinite(out100)) return null
  return Math.round(out100 / 100)
}

export function formatPercent (fraction) {
  if (fraction == null || !Number.isFinite(fraction)) return '0%'
  return `${(fraction * 100).toFixed(1)}%`
}

export function formatScore (score) {
  if (score == null || !Number.isFinite(score)) return '—'
  return Number(score).toFixed(1)
}

export function tierLabelForId (id, tiers = []) {
  if (!id || !id.startsWith('tier:')) return null
  const found = (tiers || []).find(item => item.id === id)
  if (found) return found.name
  const parts = id.slice(5).split(':')
  if (parts.length !== 2) return id
  const [integration, tier] = parts
  const label = TIER_META[tier]?.label || tier
  return `${label} (${integration})`
}

/** Provider is the serving integration, not the model's upstream vendor. */
export function groupTierOptions (options = [], query = '') {
  const needle = query.trim().toLowerCase()
  const groups = new Map()
  for (const option of options) {
    if (option.available === false || option.disabled_reason) continue
    if (needle && !`${option.id} ${option.name} ${option.gateway} ${option.primary_name}`.toLowerCase().includes(needle)) continue
    const key = option.integration
    if (!groups.has(key)) groups.set(key, { integration: key, label: option.gateway || key, options: [] })
    groups.get(key).options.push(option)
  }
  return [...groups.values()].sort((a, b) => a.label.localeCompare(b.label)).map(group => ({
    ...group, options: group.options.sort((a, b) => TIER_ORDER.indexOf(a.tier) - TIER_ORDER.indexOf(b.tier))
  }))
}

/** Monotone chain convex hull for observed cluster envelopes on screen coordinates. */
export function convexHull (points) {
  if (!points || points.length < 3) return points || []
  const sorted = [...points].sort((a, b) => a[0] - b[0] || a[1] - b[1])
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
  const lower = []
  for (const p of sorted) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) lower.pop()
    lower.push(p)
  }
  const upper = []
  for (let i = sorted.length - 1; i >= 0; i--) {
    const p = sorted[i]
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) upper.pop()
    upper.push(p)
  }
  return lower.slice(0, -1).concat(upper.slice(0, -1))
}

/** Map a positive price to a logarithmic x position, reserving a separate Free lane on the left. */
export function scatterLayout (models, { width = 760, height = 400, reserveZeroLane = true } = {}) {
  const pad = { top: 24, right: 28, bottom: 44, left: 52 }
  const freeX = pad.left + 16
  const dividerX = pad.left + 44
  const logLeft = pad.left + (reserveZeroLane ? 64 : 0)
  const plotRight = width - pad.right
  const plotBottom = height - pad.bottom

  const positives = models.map(modelCostPer100).filter(v => v > 0)
  const rawMin = positives.length ? Math.min(...positives) : 0.05
  const rawMax = positives.length ? Math.max(...positives) : 15
  const minPos = Math.min(rawMin, rawMax / 10)
  const maxPos = Math.max(rawMax, rawMin * 10)
  const logMin = Math.log10(minPos * 0.85)
  const logMax = Math.log10(maxPos * 1.18)
  const maxScore = Math.max(70, Math.ceil((Math.max(0, ...models.map(m => m.intelligence_index || 0)) + 5) / 10) * 10)

  const px = (price) => {
    if (!price || price <= 0) return freeX
    const ratio = (Math.log10(price) - logMin) / Math.max(1e-6, logMax - logMin)
    return logLeft + Math.max(0, Math.min(1, ratio)) * (plotRight - logLeft)
  }
  const py = (score) => {
    const ratio = Math.max(0, Math.min(1, (score || 0) / maxScore))
    return plotBottom - ratio * (plotBottom - pad.top)
  }

  const xTicks = []
  const step = Math.max(1, Math.ceil((logMax - logMin) / 8))
  for (let power = Math.floor(logMin); power <= Math.ceil(logMax); power += step) {
    for (const factor of step === 1 ? [1, 3] : [1]) {
      const value = Number((factor * 10 ** power).toPrecision(2))
      if (Math.log10(value) >= logMin && Math.log10(value) <= logMax) xTicks.push({ value, x: px(value), label: `$${value}` })
    }
  }

  const yTicks = []
  for (let s = 0; s <= maxScore; s += 10) yTicks.push({ value: s, y: py(s) })

  return { width, height, pad, freeX, dividerX, logLeft, plotRight, plotBottom, maxScore, px, py, xTicks, yTicks }
}
