import { THEMES, sanitizeOverrides } from './themes.js'
import { sanitizeSkins } from './skins.js'
import { CHAT_GROUP_OPTIONS } from './chat-groups.js'
import { brand } from './brand.js'

export const PREFERENCES_KEY = 'nautionette.preferences.v1'
export const WORKSPACE_SETTINGS = [
  { key: 'interfaceSize', group: 'Layout', label: 'Interface size', description: 'Scale text and controls on this device, including phones, without browser zoom.', type: 'select', value: 125, options: [[100, '100%'], [110, '110%'], [125, '125% (default)'], [150, '150%']] },
  { key: 'density', group: 'Layout', label: 'Density', description: 'Spacing in navigation and lists.', type: 'select', value: 'comfortable', options: [['comfortable', 'Comfortable'], ['compact', 'Compact']] },
  { key: 'sideWidth', group: 'Layout', label: 'Sidebar width', description: 'You can also drag the sidebar edge.', type: 'number', value: 320, min: 260, max: 560, step: 10, unit: 'px' },
  { key: 'sideCollapsed', group: 'Layout', label: 'Collapse sidebar', description: 'Give the conversation more space on desktop. Click Chats or Workflows in the navigation to reopen its list.', type: 'boolean', value: false },
  { key: 'motion', group: 'Animations', label: 'Motion', description: 'Reduce all motion, or choose individual animations below. System accessibility preferences are always respected.', type: 'select', value: 'system', options: [['system', 'Follow system'], ['reduced', 'Reduce motion']] },
  { key: 'chatListAnimation', group: 'Animations', label: 'Chat list animation', description: 'Gently pulse the activity tile beside working chats. Off keeps a static filled tile.', type: 'boolean', value: true },
  { key: 'messageWindowAnimation', group: 'Animations', label: 'Message window animation', description: 'Animate the running light around the message composer. Off keeps the highlighted border.', type: 'boolean', value: true },
  { key: 'toolIndicatorAnimation', group: 'Animations', label: 'Tool-call indicator animation', description: 'Animate the summary tile and running-tool indicator. Off keeps static progress indicators.', type: 'boolean', value: true },
  { key: 'sendShortcut', group: 'Chat', label: 'Send shortcut', description: 'Shift + Enter always adds a new line.', type: 'select', value: 'enter', options: [['enter', 'Enter'], ['modifier-enter', '⌘ / Ctrl + Enter']] },
  { key: 'dictationLanguage', group: 'Chat', label: 'Dictation language', description: 'Choose from the languages installed on your server. Audio and transcripts stay on your server.', type: 'select', value: '', options: [['', 'Follow device language']] },
  { key: 'newChatSettings', group: 'Chat', label: 'New chat settings', description: 'Reuse the last model, agent, environment, reasoning, tools, projects and extensions used on this device, or start from your configured defaults. Defaults apply until you have used a chat. Configuration controls always start closed.', type: 'select', value: 'last', options: [['last', 'Always use last settings'], ['defaults', 'Always use defaults']] },
  { key: 'outputDisplay', group: 'Chat', label: 'Output display', description: 'Show file outputs in messages as compact inline rows or small thumbnail rows. Full previews and downloads are available in the chat’s Workspace.', type: 'select', value: 'inline', options: [['inline', 'Inline file rows'], ['thumbnails', 'Small thumbnail rows']] },
  { key: 'showTimestamps', group: 'Chat', label: 'Message timestamps', description: 'Delivery errors and queued messages stay visible.', type: 'boolean', value: true },
  { key: 'chatStatusPosition', group: 'Chat list', label: 'Status tile position', description: 'Move the square beside the chat title or the time.', type: 'segments', value: 'right', options: [['left', 'Left'], ['right', 'Right']] },
  { key: 'chatRowLayout', group: 'Chat list', label: 'Chat row layout', description: 'Add a second line for chat tags.', type: 'segments', value: 'compact', options: [['compact', 'One line'], ['details', 'Two lines']] },
  { key: 'chatTagAgent', group: 'Chat list', label: 'Agent image and short name', description: 'Show the agent on the second line.', type: 'boolean', chatTag: true, value: true },
  { key: 'chatTagWorkspace', group: 'Chat list', label: 'Workspace and file count', description: 'Show the number of files in the chat’s Workspace.', type: 'boolean', chatTag: true, value: true },
  { key: 'chatTagCli', group: 'Chat list', label: 'CLI and server name', description: 'Show CLI origin and its server, if known.', type: 'boolean', chatTag: true, value: true },
  { key: 'chatTagWorkflow', group: 'Chat list', label: 'Source workflow name', description: 'Show the workflow that created the chat.', type: 'boolean', chatTag: true, value: true },
  { key: 'agentOrder', group: 'Chat list', label: 'Sort sidebar agents by', description: 'Recent usage counts the messages you sent to each agent over the past seven days.', type: 'select', value: 'usage', options: [['usage', 'Most used (last 7 days)'], ['name', 'Name (A–Z)']] },
  { key: 'chatGroupBy', group: 'Chat list', label: 'Group chats by', description: 'Group by start date, activity state or project. Chats always sort by conversation start, newest first, so new messages do not move them.', type: 'select', value: 'date', options: CHAT_GROUP_OPTIONS },
  { key: 'chatActiveMinutes', group: 'Chat list', label: 'Activity window', description: 'Unread replies and running chats are never hidden by this window.', type: 'select', value: 0, options: [[60, 'Last hour'], [1440, 'Last 24 hours'], [10080, 'Last 7 days'], [43200, 'Last 30 days'], [0, 'All time']] },
  { key: 'chatKeepSelectedVisible', group: 'Chat list', label: 'Keep selected chat visible', description: 'Keep the open chat in the list even when it is read and outside the activity window. Search still applies.', type: 'boolean', value: true },
  { key: 'chatSelectionGraceSeconds', group: 'Chat list', label: 'Chat visibility grace period', description: 'With Keep selected chat visible enabled, retain each chat after leaving it so you can return easily. Use 0 for no grace period.', type: 'number', value: 60, min: 0, max: 3600, step: 1, unit: 'seconds' },
  { key: 'flowDirection', group: 'Code & workflows', label: 'Flow direction', description: 'Default orientation for workflow graphs.', type: 'select', value: 'TB', options: [['TB', 'Top to bottom'], ['LR', 'Left to right']] },
  { key: 'codeWrap', group: 'Code & workflows', label: 'Wrap source code', description: 'Wrap long lines in the code viewer.', type: 'boolean', value: false }
]
export const WORKSPACE_GROUPS = [...new Set(WORKSPACE_SETTINGS.map(setting => setting.group))]
export const workspaceDefaults = () => Object.fromEntries(WORKSPACE_SETTINGS.map(setting => [setting.key, setting.value]))
export const preferenceDefaults = () => ({ theme: brand.defaultTheme, skin: '', skins: [], overrides: {}, ...workspaceDefaults() })

export function validPreference (key, value) {
  const field = WORKSPACE_SETTINGS.find(setting => setting.key === key)
  if (!field) return false
  if (key === 'dictationLanguage') return typeof value === 'string' && /^(?:[a-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2})?$/.test(value)
  if (field.type === 'boolean') return typeof value === 'boolean'
  if (field.type === 'number') return typeof value === 'number' && Number.isFinite(value) && value >= field.min && value <= field.max
  return field.options.some(([option]) => option === value)
}

export function sanitizePreferences (data) {
  const result = preferenceDefaults()
  if (!data || typeof data !== 'object' || Array.isArray(data)) return result
  if (THEMES.some(theme => theme.id === data.theme)) result.theme = data.theme
  result.skins = sanitizeSkins(data.skins)
  const active = result.skins.find(skin => skin.id === data.skin)
  if (active) { result.skin = active.id; result.theme = active.base }
  for (const key of [...THEMES.map(theme => theme.id), ...result.skins.map(skin => `skin:${skin.id}`)]) {
    const overrides = sanitizeOverrides(data.overrides?.[key])
    if (Object.keys(overrides).length) result.overrides[key] = overrides
  }
  for (const field of WORKSPACE_SETTINGS) {
    if (validPreference(field.key, data[field.key])) result[field.key] = data[field.key]
  }
  return result
}
