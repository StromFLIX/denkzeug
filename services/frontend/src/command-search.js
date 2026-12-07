import { SETTINGS_SECTIONS, searchSettings, settingsDestinationFor, settingsLocation, settingsScope } from './settings-registry.js'
import { fullTime } from './format.js'
import { runLocation } from './workflow-inputs.js'

const normalize = value => String(value ?? '').toLocaleLowerCase().trim()
const wordsIn = query => normalize(query).split(/\s+/).filter(Boolean)
const matchesWords = (text, words) => words.every(word => normalize(text).includes(word))
const resultGroup = (key, label, results, limit = 30) => ({ key, label, count: results.length, results: results.slice(0, limit) })

const PREFIXED_ID_RE = /^(?:usr|ws|ses|idn|tok|aud|eml|key|wf|wfr|sch|ch|msg|trn|img|out|ouf|upl|cln|agt|call|prj|pkg|pkgr|app|art|mwait|mcpo|ghm)_[A-Za-z0-9][A-Za-z0-9_.:-]{3,160}$/
const LEGACY_HEX_ID_RE = /^(?:[a-f0-9]{12}|[a-f0-9]{32})$/
const RESOLVED_ICONS = {
  chat: 'chat_bubble_outline',
  message: 'chat_bubble_outline',
  turn: 'chat_bubble_outline',
  image: 'attachment',
  output: 'inventory_2',
  output_file: 'description',
  workflow: 'account_tree',
  run: 'history',
  schedule: 'schedule',
  agent: 'smart_toy',
  agent_call: 'smart_toy',
  project: 'folder',
  api_key: 'vpn_key',
  user: 'person',
  session: 'devices',
  package: 'extension',
  package_revision: 'extension',
  app_instance: 'apps',
  audit_event: 'policy',
  mcp_auth_wait: 'lock_open'
}

export function looksLikeEntityId (query) {
  const trimmed = String(query ?? '').trim()
  return PREFIXED_ID_RE.test(trimmed) || LEGACY_HEX_ID_RE.test(trimmed)
}

function resolvedRoute (route) {
  const [path, hash] = String(route || '/').split('#', 2)
  return hash ? { path, hash: `#${hash}` } : { path }
}

// Search the full chat list, independently of sidebar grouping/activity filters.
export function searchChats (chats, query) {
  const words = wordsIn(query)
  const matches = text => matchesWords(text, words)
  return chats.filter(chat => matches(`${chat.title || ''} ${chat.last_message?.preview || ''}`))
    .sort((a, b) => Number(matches(b.title)) - Number(matches(a.title)))
}

export function commandSearchGroups (chats, query, scope = 'all', remoteResults = null,
  { workflows = [], drafts = [], runs = [], packages = [], settingSections = SETTINGS_SECTIONS, resolved = null } = {}) {
  const text = query.trim()
  // null means no server result yet (or offline): retain the local fallback.
  const chatResults = remoteResults === null ? searchChats(chats, text) : remoteResults.map(result => ({
    id: result.chat_id, title: result.title, messageId: result.message_id,
    last_message: { preview: `${result.match === 'semantic' ? 'Related · ' : ''}${result.excerpt}` }
  }))
  const browseSettings = !text || /^(settings|preferences|einstellungen)$/i.test(text)
  const settingResults = browseSettings
    ? settingSections.map(section => ({ id: '', label: section.label, description: `${section.group} · ${section.scope}`, section }))
    : searchSettings(text, settingSections)
  const words = wordsIn(text)
  // The list and the detail route both prefer a draft over a deployed revision.
  const workflowsByName = new Map([...workflows, ...drafts.map(item => ({ ...item, draft: true }))].map(item => [item.name, item]))
  const workflowResults = [...workflowsByName.values()].filter(item => matchesWords(`${item.name} ${item.title || ''} ${item.description || ''}`, words))
  const exactResults = resolved?.match && scope !== 'packages' ? [{
    key: `exact-${resolved.match.kind}-${resolved.match.id}`,
    label: resolved.match.title || resolved.match.id,
    description: [resolved.match.kind.replaceAll('_', ' '), resolved.match.subtitle].filter(Boolean).join(' · '),
    icon: RESOLVED_ICONS[resolved.match.kind] || 'tag',
    to: resolvedRoute(resolved.match.route)
  }] : []
  const groups = [
    resultGroup('exact', 'Direct match', exactResults, 1),
    resultGroup('chats', text ? 'Chats' : 'Recent chats', chatResults.map(chat => ({
      key: `chat-${chat.id}`, label: chat.title || 'Untitled chat',
      description: chat.last_message?.preview || 'Open conversation', icon: 'chat_bubble_outline',
      to: { path: `/chats/${encodeURIComponent(chat.id)}`, ...(chat.messageId ? { hash: `#message-${chat.messageId}` } : {}) }
    })), text ? 30 : 8),
    resultGroup('workflows', 'Workflows', workflowResults.map(item => ({
      key: `workflow-${item.name}`, label: item.title || item.name,
      description: [item.draft ? 'Draft' : '', item.description || item.name].filter(Boolean).join(' · '), icon: 'account_tree',
      to: { path: `/workflows/${encodeURIComponent(item.name)}` }
    })), text || scope === 'workflows' ? 30 : 6),
    resultGroup('runs', text ? 'Runs' : 'Recent runs', runs.map(item => ({
      key: `run-${item.workflow_id}`, label: workflowsByName.get(item.workflow)?.title || item.workflow || item.workflow_id,
      description: [item.status?.replaceAll('_', ' '), item.created_at && fullTime(item.created_at), item.workflow_id].filter(Boolean).join(' · '),
      icon: 'history', to: { path: item.workflow ? runLocation(item.workflow, item.workflow_id) : `/runs/${encodeURIComponent(item.workflow_id)}` }
    })), text || scope === 'runs' ? 30 : 6),
    resultGroup('settings', 'Settings', settingResults.map((item, index) => {
      const destination = settingsDestinationFor(item.section, item.id)
      const path = [item.section.label, destination?.label].filter(Boolean).join(' › ')
      return {
        key: `setting-${item.section.key}-${item.id}-${index}`, label: item.label,
        description: browseSettings ? `${item.section.group} · ${settingsScope(item.section.scope)}` : [path, settingsScope(item.scope), item.description].filter(Boolean).join(' · '),
        icon: destination?.icon || item.section.icon,
        to: settingsLocation(item.section, item.id)
      }
    })),
    resultGroup('packages', 'Pi packages on npm', packages.map(item => ({
      key: `package-${item.name}`, label: item.name,
      description: [item.version, item.description].filter(Boolean).join(' · '),
      icon: 'extension', to: { path: '/settings/packages', query: { source: `npm:${item.name}@${item.version}` } }
    })), 100)
  ].filter(group => (group.key === 'exact' || scope === group.key || (scope === 'all' && group.key !== 'packages')) && group.results.length)
  // Leave room for secondary matches. The Chats filter shows the deeper list.
  return scope === 'all' && text && groups.length > 1 ? groups.map(group => group.key === 'chats'
    ? { ...group, results: group.results.slice(0, 5) } : group) : groups
}
