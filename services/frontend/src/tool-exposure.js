const isMode = value => value === 'direct' || value === 'searchable'
const modeMap = value => Object.fromEntries(Object.entries(value || {}).filter(([, mode]) => isMode(mode)))

export function copyToolExposure (policy) {
  return {
    default: policy?.default === 'searchable' ? 'searchable' : 'direct',
    groups: modeMap(policy?.groups),
    tools: modeMap(policy?.tools)
  }
}

export function sameToolExposure (left, right) {
  const a = copyToolExposure(left), b = copyToolExposure(right)
  return a.default === b.default && ['groups', 'tools'].every(key => {
    const names = Object.keys(a[key])
    return names.length === Object.keys(b[key]).length && names.every(name => a[key][name] === b[key][name])
  })
}

export const exposureLabel = mode => mode === 'searchable' ? 'Searchable' : 'Direct'
export const exposureOverride = (map, name) => Object.hasOwn(map, name) ? map[name] : ''

export function setToolExposure (current, level, name, mode) {
  const next = copyToolExposure(current)
  if (level === 'default') next.default = mode
  else if (mode) next[level] = { ...next[level], [name]: mode }
  else delete next[level][name]
  return sameToolExposure(next, null) ? null : next
}

export function exposureGroups (catalog, allowed, current) {
  const policy = copyToolExposure(current)
  const selected = allowed == null ? null : new Set(allowed)
  const byGroup = new Map()
  for (const tool of catalog) {
    if (selected && !selected.has(tool.name)) continue
    const name = tool.server || 'other'
    const override = exposureOverride(policy.groups, name)
    const mode = override || policy.default
    if (!byGroup.has(name)) byGroup.set(name, { name, override, mode, tools: [], overrides: 0 })
    const group = byGroup.get(name)
    const toolOverride = exposureOverride(policy.tools, tool.name)
    group.tools.push({ ...tool, override: toolOverride, mode: toolOverride || mode })
    if (toolOverride) group.overrides++
  }
  return [...byGroup.values()]
}
