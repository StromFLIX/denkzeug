/** Stable comparisons for settings drafts. Never persist secrets or form contents. */
export function settingsSnapshot (value) {
  if (Array.isArray(value)) return `[${value.map(settingsSnapshot).join(',')}]`
  if (value && typeof value === 'object') return `{${Object.keys(value).sort().map(key => `${JSON.stringify(key)}:${settingsSnapshot(value[key])}`).join(',')}}`
  return JSON.stringify(value)
}

export function leavingSettingsPane (to, from) {
  return to.name !== from.name || to.params?.tab !== from.params?.tab
}

export const AGENT_EDITOR_SECTIONS = [
  { key: 'identity', label: 'Identity & instructions' },
  { key: 'delegation', label: 'Delegation & memory' },
  { key: 'model', label: 'Model & reasoning' },
  { key: 'access', label: 'Tools & projects' },
  { key: 'advanced', label: 'Environment & extensions' },
  { key: 'dream', label: 'Dreaming' }
]

export function agentEditorSection (id) {
  if (/^agent-config-(model|reasoning)/.test(id)) return 'model'
  if (/^agent-config-(tools|projects|tool-exposure)/.test(id)) return 'access'
  if (/^agent-config-agent|^agent-extensions/.test(id)) return 'advanced'
  if (/^profile-subagents|^agent-dream/.test(id)) return 'delegation'
  return 'identity'
}

export function agentDraftChanges (before, after) {
  const changes = []
  for (const [key, label] of [['name', 'Name'], ['description', 'Description'], ['image', 'Image'], ['chat_list_name', 'Chat list short name']]) {
    if ((before[key] || '') !== (after[key] || '')) changes.push({ key, label, before: before[key], after: after[key] })
  }
  for (const [key, label] of [['system_prompt', 'Instructions'], ['model', 'Model'], ['reasoning_effort', 'Reasoning'], ['tools', 'Tools'], ['tool_exposure', 'Tool exposure'], ['project_ids', 'Projects'], ['agent_set', 'Environment'], ['packages', 'Extensions']]) {
    const a = before.config || {}, b = after.config || {}
    if (Object.hasOwn(a, key) !== Object.hasOwn(b, key) || settingsSnapshot(a[key]) !== settingsSnapshot(b[key])) changes.push({ key, label, before: a[key], after: b[key], inheritedBefore: !Object.hasOwn(a, key), inheritedAfter: !Object.hasOwn(b, key) })
  }
  if (settingsSnapshot([...(before.allowed_subagents || [])].sort()) !== settingsSnapshot([...(after.allowed_subagents || [])].sort())) changes.push({ key: 'allowed_subagents', label: 'Allowed subagents', before: before.allowed_subagents || [], after: after.allowed_subagents || [] })
  return changes
}
