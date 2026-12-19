import { THEME_TOKENS } from './themes.js'
import { WORKSPACE_SETTINGS } from './preferences-schema.js'

const entry = (id, label, description, keywords = '') => ({ id, label, description, keywords })

/** A settings contribution supplies one pane and its search entries. No shell edits needed. */
const sections = [
  {
    key: 'account', label: 'Profile & security', icon: 'account_circle', group: 'Account & workspace', scope: 'Your account',
    scopeNote: 'Your profile, password and signed-in devices. Changes apply to your account only.',
    load: () => import('./components/settings/AccountPane.vue'),
    entries: [entry('account-profile', 'Profile', 'Your display name and optional recovery email.', 'account username identity email optional recovery'), entry('account-password', 'Password', 'Change your password.', 'security'), entry('account-sessions', 'Devices & sessions', 'End sessions and sign out.', 'logout security')]
  },
  {
    key: 'api-keys', label: 'API keys', icon: 'key', group: 'Account & workspace', scope: 'Your account',
    scopeNote: 'Keys act as you, within the permissions and resources you choose. They never grant more access than your account.',
    load: () => import('./components/settings/ApiKeysPane.vue'),
    entries: [
      entry('api-keys', 'API keys', 'Create scoped keys for scripts and integrations. Choose resources and an expiry.', 'access token bearer credentials permissions grants secret'),
      entry('api-key-activity', 'Key activity', 'Review daily requests, failures and recent usage. Rotate or revoke a key.', 'audit history retention security'),
      entry('api-keys', 'Webhook tokens', 'Manage expiring workflow trigger links created from a workflow.', 'automation revoke expiry URL')
    ]
  },
  {
    key: 'cli', label: 'CLI access', icon: 'terminal', group: 'Account & workspace', scope: 'Your account',
    load: () => import('./components/settings/CliAccessPane.vue'),
    entries: [
      entry('cli-access', 'CLI access', 'Allow or pause terminal access and choose session defaults.', 'disable enable agent browser prompts tool previews'),
      entry('cli-devices', 'CLI devices', 'Review connections and revoke device keys.', 'connected offline terminal history revoke'),
      entry('cli-setup', 'Set up the CLI', 'Install on your operating system and pair a device.', 'macOS Linux Windows powershell terminal command listener login')
    ]
  },
  ...[
    ['users', 'Users', 'group', 'account-users', 'Manage accounts and issue one-time password reset codes.'],
    ['invitations', 'Invitations', 'vpn_key', 'account-invitations', 'Create copy/paste invitation codes. No email required.'],
    ['access', 'Access policies', 'admin_panel_settings', 'account-policy', 'Pause registrations or allow invited people to join.']
  ].map(([key, label, icon, id, description]) => ({ key, label, icon, group: 'Account & workspace', scope: 'Workspace administrators', load: () => import('./components/settings/AccountPane.vue'), entries: [entry(id, label, description, 'account security access admin copy paste code optional email'), ...(key === 'access' ? [entry('account-sharing', 'Shared resources', 'Share saved agents, projects, tools and workflows explicitly.', 'grants permissions members resources')] : [])] })),
  {
    key: 'general', label: 'Chat defaults', aliases: ['General'], icon: 'tune', group: 'Your experience', scope: 'Workspace-wide',
    scopeNote: 'Chat defaults are shared across this instance.',
    load: () => import('./components/settings/GeneralPane.vue'),
    entries: [
      entry('default-chat-agent', 'Default agent', 'Start new chats with global defaults or a saved agent.', 'general profile configuration preset'),
      { ...entry('new-chat-default-preference', 'Starting configuration on this device', 'Choose configured defaults or the last chat settings.', 'general remembered last reuse defaults device'), scope: 'This device' },
      entry('default-model', 'Default model', 'Model inherited by agents and new chats.', 'provider AI LLM'),
      entry('default-agent', 'Default agent set', 'Container environment inherited by agents and new chats.', 'container image'),
      entry('default-reasoning', 'Default reasoning', 'Reasoning effort for the default model.', 'thinking high medium low provider'),
      entry('default-tools', 'Default tools', 'All, no, or selected MCP tools for new chats.', 'permissions capabilities access'),
      entry('default-projects', 'Default projects', 'Writable projects selected for new chats.', 'repositories git workspace'),
      entry('subagent-limits', 'Agent delegation limits', 'Instance-wide call tree depth, width and parallel calls.', 'subagents concurrency nested children recursion'),
      entry('history', 'Context compaction', 'Configure automatic compaction and Pi’s token budgets.', 'conversation tokens history compact memory'),
    ]
  },
  {
    key: 'appearance', label: 'Appearance', icon: 'palette', group: 'Your experience', scope: 'This device',
    scopeNote: 'Design choices are saved in this browser or app, not for everyone on the instance.',
    load: () => import('./components/settings/AppearancePane.vue'),
    entries: [
      entry('themes', 'Color theme', 'Choose a light or dark palette, then make it yours.', 'dark light mode palette preset'),
      entry('skin-library', 'Skin packs', 'Complete custom designs, including Winamp Classic and Windows XP examples.', 'library CSS layout textures typography import export download upload'),
      entry('theme-transfer', 'Import & export designs', 'Share complete skin packs or legacy themes as JSON, without account data.', 'backup restore download upload'),
      entry('skin-recovery', 'Recover appearance', 'Restore the default appearance with Ctrl / Cmd + Alt + 0, or open ?safe-appearance=1.', 'reset broken skin safe mode'),
      ...THEME_TOKENS.map(token => entry(`token-${token.key}`, token.label, `Customize ${token.group.toLowerCase()}.`, `theme color style ${token.key} ${token.group}`))
    ]
  },
  {
    key: 'workspace', label: 'Device preferences', aliases: ['Workspace', 'Workspace preferences'], icon: 'space_dashboard', group: 'Your experience', scope: 'This device',
    scopeNote: 'Layout and accessibility preferences apply only to this browser or app.',
    load: () => import('./components/settings/WorkspacePane.vue'),
    entries: WORKSPACE_SETTINGS.map(field => entry(field.key, field.label, field.description || field.group, field.group))
  },
  {
    key: 'agents', label: 'Agents & models', icon: 'memory', group: 'Build & connect', scope: 'Workspace-wide',
    load: () => import('./components/settings/AgentsPane.vue'),
    entries: [
      entry('agent-profiles', 'Saved agents', 'Reusable configurations with their own image, system prompt, model, tools and projects.', 'profile preset defaults inherit override duplicate avatar portrait persona instructions grouping tool exposure searchable codemode'),
      { ...entry('agent-profiles', 'Agent visibility', 'Hide or show saved agents in your own chat lists.', 'hide show eye picker sidebar'), scope: 'Your account' },
      entry('system-agent-settings', 'Show system agents', 'View and edit the built-in agents for chat titles, dream reflection, workflow authoring and repair.', 'system agents title writer dreaming self-healing healer hidden workflow'),
      entry('agent-profiles', 'Allowed subagents', 'Per-agent allowlist, empty by default. Enable delegation separately in the Agents tool group.', 'call wait permissions delegation'),
      entry('agent-profiles', 'Dreaming', 'Edit a saved agent to enable nightly reflection or review its private dream.', 'memory nightly reflection summaries learnings schedule'),
      entry('agent-sets', 'Runtime environments', 'Available container environments and image readiness.', 'agent sets container docker runtime'),
      entry('model-integrations', 'Model providers', 'Add, configure or test a model provider.', 'model integrations API key credentials OpenAI Anthropic OpenRouter gateway'),
      entry('available-models', 'Model catalog', 'Models discovered through your integrations.', 'catalog vendor provider refresh')
    ]
  },
  {
    key: 'model-tiers', label: 'Model tiers', icon: 'scatter_plot', group: 'Build & connect', scope: 'Instance',
    scopeNote: 'Shared intelligence minimums. Fallback stays on the selected provider.',
    load: () => import('./components/settings/ModelTiersPane.vue'),
    entries: [
      entry('model-tiers-overview', 'Model tiers overview', 'Lowest-cost qualifying models, with same-provider fallback.', 'basic general smart genius fallback openrouter intelligence'),
      entry('model-tiers-benchmark', 'Benchmark routing', 'Connect an Artificial Analysis API key to choose model and reasoning effort automatically.', 'artificial analysis benchmark api key reasoning effort'),
      entry('model-level-settings', 'Intelligence levels', 'Rename the four levels and choose their minimum intelligence scores.', 'breakpoints thresholds minimum configure'),
      entry('model-failover-settings', 'Session failover', 'Resume from the working fallback model while the last agent reply is recent.', 'failover fallback sticky retry window hour minutes session'),
      entry('model-tiers-chart', 'Intelligence vs. cost', 'Compare scores and costs, and see which model a tier picks.', 'scatter chart graph price 100 requests tasks tokens'),
      entry('model-tiers-providers', 'Per-provider tier mapping & fallback order', 'Inspect how each provider maps to tiers and the exact Pareto fallback sequence.', 'provider fallback retry order chain')
    ]
  },
  {
    key: 'packages', label: 'Extension library', icon: 'inventory_2', group: 'Build & connect', scope: 'Workspace',
    scopeNote: 'Install once for the workspace; enable separately in each agent or chat.',
    load: () => import('./components/settings/PackagesPane.vue'),
    entries: [
      entry('pi-packages', 'Installed extensions', 'Manage installed extensions, skills and prompts.', 'extension library resources secrets environment configuration update rollback'),
      entry('package-source', 'Discover packages', 'Search for a package or install from a trusted source.', 'extension library npm git install')
    ]
  },
  {
    key: 'apps', label: 'Apps', icon: 'web', group: 'Build & connect', scope: 'Your account',
    scopeNote: 'Your private app library. Published revisions are immutable; previews use sample data only.',
    load: () => import('./components/settings/AppsPane.vue'),
    entries: [
      entry('apps-library', 'App library', 'Create or import self-contained interactive HTML apps.', 'package JSON import export source slug'),
      entry('apps-editor', 'App source & revisions', 'Inspect source, edit drafts, preview sample data and publish immutable revisions.', 'HTML schema history restore archive unarchive'),
      entry('apps-permissions', 'App permissions', 'Sandboxed previews without network or tool access.', 'security isolation workflows')
    ]
  },
  {
    key: 'creative-apps', label: 'Creative apps', icon: 'draw', group: 'Build & connect', scope: 'Instance',
    load: () => import('./components/settings/CreativeAppsPane.vue'),
    entries: [
      entry('creative-apps', 'ArtCraft applications', 'Native creative tools. See outdated apps, update all, enable automatic updates or choose exact versions.', 'PhotoCraft VectorCraft FilmCraft LightCraft PdfCraft EffectCraft DesignCraft FigCraft WordCraft SoundCraft DeckCraft CADCraft GridCraft images PDF CAD spreadsheets slides audio video Rust headless latest automatic updates outdated releases')
    ]
  },
  {
    key: 'mcp', label: 'Tool connections', aliases: ['MCP servers'], icon: 'extension', group: 'Build & connect', scope: 'Workspace-wide',
    load: () => import('./components/settings/McpPane.vue'),
    entries: [
      entry('mcp-servers', 'MCP servers', 'Connect hosted HTTPS OAuth servers or run trusted stdio tools with CLI OAuth in agentgateway.', 'URL endpoint credentials authentication tools stdio command arguments environment npx uvx brave oauth workiq loopback desktop callback login'),
      entry('tool-catalog', 'Tool catalog', 'Browse or search tools by server.', 'capabilities integration actions')
    ]
  },
  {
    key: 'projects', label: 'Projects', icon: 'folder_open', group: 'Build & connect', scope: 'Instance',
    load: () => import('./components/settings/ProjectsPane.vue'),
    entries: [
      entry('github-app', 'GitHub connection', 'Connect an account and manage repository access.', 'app installation permissions organization'),
      entry('repositories', 'Repositories', 'Manage local projects and retry downloads.', 'git clone source code files'),
      entry('worktree-retention', 'Worktree retention', 'Configure automatic cleanup of clean pushed and changed worktrees after inactivity.', 'disk storage cleanup days retention project workspace unpushed delete'),
      entry('available-repositories', 'Available repositories', 'Add a repository from your GitHub installation.', 'search GitHub download')
    ]
  },
  {
    key: 'git', label: 'Git authorship', icon: 'attribution', group: 'Build & connect', scope: 'Instance',
    load: () => import('./components/settings/GitPane.vue'),
    entries: [
      entry('git-mode', 'Commit attribution', 'Choose authors, committers and co-authors.', 'mode GitHub credits'),
      entry('git-human-name', 'Your name', 'Human author identity for new commits.', 'git author'),
      entry('git-human-email', 'Your Git email', 'Use your GitHub email or noreply address.', 'privacy author'),
      entry('git-bot-name', 'Automation name', 'Name used by the automation identity.', 'bot committer'),
      entry('git-bot-email', 'Automation Git email', 'Email used by the automation identity.', 'bot committer'),
      entry('commit-preview', 'Commit preview', 'Preview the resulting attribution.', 'author trailer coauthored')
    ]
  },
  {
    key: 'automation', label: 'Automation', icon: 'account_tree', group: 'Run & manage', scope: 'Per workflow',
    scopeNote: 'Schedules, inputs and delivery are saved with each workflow, not on this device.',
    load: () => import('./components/settings/AutomationPane.vue'),
    entries: [
      { ...entry('system-workflow-settings', 'System workflows', 'Show built-in Temporal workflows such as agent dreaming in Workflows and All runs.', 'system dream temporal debug rerun hidden'), scope: 'Workspace-wide' },
      entry('workflow-settings', 'Schedules & triggers', 'Configure recurrence, timezone and inputs for each workflow.', 'hourly daily weekly monthly webhook API'),
      entry('workflow-settings', 'Workflow delivery', 'Choose one chat or a new chat for every run.', 'output results notifications disable pause enable')
    ]
  },
  {
    key: 'usage', label: 'Usage', icon: 'bar_chart', group: 'Run & manage', scope: 'Account & workspace',
    scopeNote: 'Your account usage. Administrators can also view workspace totals.',
    load: () => import('./components/settings/UsagePane.vue'),
    entries: [
      entry('usage-overview', 'Token consumption', 'Reported tokens, model responses and agent executions over time.', 'usage consumption input output cache tokens analytics'),
      entry('usage-breakdown', 'Usage breakdown', 'Explore consumption by model, agent, workflow or account, and export CSV.', 'users overall statistics daily trends export')
    ]
  },
  {
    key: 'storage', label: 'Storage', icon: 'storage', group: 'Run & manage', scope: 'Instance',
    load: () => import('./components/settings/StoragePane.vue'),
    entries: [
      entry('storage-overview', 'Output storage usage', 'Private MaxIO S3 bucket, originals, previews, revisions and migration health.', 'disk capacity available free filesystem database bytes requirements'),
      entry('storage-limits', 'Storage limits', 'Increase instance, chat, file and publication quotas. Reserve physical free disk space.', 'quota full upload size MCP error'),
      entry('storage-retention', 'Automatic retention', 'Opt-in cleanup after a configured age; optionally keep current revisions.', 'older days X expire delete'),
      entry('storage-outputs', 'Stored outputs', 'List all output revisions. Find the largest or oldest files and preview permanent removal.', 'inventory cleanup remove delete CAD PDF downloads big'),
      entry('storage-maintenance', 'Storage maintenance', 'Inspect migrations and review manual cleanup.', 'disk database compact preview')
    ]
  },
  {
    key: 'backups', label: 'Backups', icon: 'backup', group: 'Run & manage', scope: 'Instance',
    load: () => import('./components/settings/BackupsPane.vue'),
    entries: [
      entry('backups-saved', 'Saved backups', 'View, download, delete, or restore encrypted full-instance snapshots.', 'recovery snapshot archive encryption age download'),
      entry('backups-schedule', 'Schedule & encryption', 'Configure automatic daily or weekly backups, retention count, and your recovery key.', 'automatic retention keygen age1 schedule'),
      entry('backups-restore', 'Restore from a backup', 'Verify and restore a saved backup or uploaded archive right from Settings, or offline via CLI.', 'host operator decrypt recovery restore upload')
    ]
  },
  {
    key: 'system', label: 'System', icon: 'monitor_heart', group: 'Run & manage', scope: 'Instance',
    load: () => import('./components/settings/SystemPane.vue'),
    entries: [
      entry('system-title', 'System health', 'Service status, diagnostics and runtime configuration.', 'worker temporal docker gateway version authentication'),
      entry('system-agents', 'Agent images', 'Image readiness for each agent set.', 'build containers docker'),
      entry('system-raw', 'Raw system response', 'Inspect the complete health response.', 'JSON debug diagnostics')
    ]
  },
  {
    key: 'activity', label: 'Activity', icon: 'bolt', group: 'Run & manage', scope: 'Instance',
    load: () => import('./components/settings/ActivityPane.vue'),
    entries: [entry('activity-log', 'Activity log', 'Recent system events.', 'history notifications audit events runs errors')]
  }
]
/** A destination is a navigable place, not a local toggle or a filter.
 * `anchor` identifies the old page heading; `targets` are in-page search jumps.
 * `prefixes` map generated field IDs without enumerating every token/control.
 */
const page = (key, label, description, icon, anchor, targets = [], prefixes = []) => ({ key, label, description, icon, anchor, targets, prefixes })
const navigation = {
  account: {
    description: 'Manage your identity, password and signed-in devices.', hubContent: true,
    destinations: [
      page('profile', 'Profile', 'Display name and recovery email.', 'account_circle', 'account-profile'),
      page('password', 'Password', 'Change the password you use to sign in.', 'lock', 'account-password'),
      page('devices', 'Devices & sessions', 'Review and sign out your devices.', 'devices', 'account-sessions')
    ]
  },
  appearance: {
    description: 'Choose a theme or skin, customize it, and take your design with you.',
    destinations: [
      page('themes', 'Themes & skins', 'Built-in themes and your skin library.', 'palette', 'themes', ['skin-library']),
      page('customize', 'Customize appearance', 'Colors, typography, spacing and other design tokens.', 'tune', 'theme-editor', ['quick-theme-accent'], ['token-', 'theme-']),
      page('transfer', 'Import, export & recovery', 'Share a design or recover the default appearance.', 'import_export', 'theme-transfer', ['skin-recovery'])
    ]
  },
  agents: {
    description: 'Set up reusable agents and the models and environments they can use.', queryDestinations: { edit: 'saved-agents' },
    destinations: [
      page('saved-agents', 'Saved agents', 'Instructions, tools and delegation.', 'smart_toy', 'agent-profiles', ['system-agent-settings'], ['profile-', 'agent-config-', 'agent-dream', 'agent-extensions', 'agent-editor-panel-']),
      page('providers', 'Model providers', 'Connections, sign-in and discovered models.', 'dns', 'model-integrations', ['available-models']),
      page('runtime', 'Runtime environments', 'Container images and readiness.', 'memory', 'agent-sets')
    ]
  },
  'model-tiers': {
    description: 'Choose intelligence levels and how requests fall back to another model on the same provider.',
    destinations: [
      page('overview', 'Overview', 'Compare model costs, intelligence and provider mappings.', 'scatter_plot', 'model-tiers-overview', ['model-tiers-benchmark', 'model-tiers-chart', 'model-tiers-providers']),
      page('levels', 'Intelligence levels', 'Names and minimum intelligence scores.', 'leaderboard', 'model-level-settings', [], ['level-name-', 'level-score-']),
      page('failover', 'Session failover', 'Decide when a session keeps using its working fallback.', 'swap_horiz', 'model-failover-settings', [], ['failover-'])
    ]
  },
  packages: {
    description: 'Install workspace extensions, skills and prompts, then enable them in agents or chats.', queryDestinations: { source: 'discover' },
    destinations: [
      page('installed', 'Installed extensions', 'See installed packages and manage their configuration.', 'inventory_2', 'pi-packages'),
      page('discover', 'Discover packages', 'Search npm or install from a trusted source.', 'search', '', ['package-source'])
    ]
  },
  mcp: {
    description: 'Connect external services and see the tools they make available.',
    destinations: [
      page('servers', 'Servers', 'Set up, test and sign in to tool connections.', 'dns', 'mcp-servers'),
      page('catalog', 'Tool catalog', 'Browse tools and check which server supplies them.', 'list_alt', 'tool-catalog')
    ]
  },
  projects: {
    description: 'Connect repositories for agents and manage how their worktrees are kept.', queryDestinations: { github: 'connections' },
    destinations: [
      page('repositories', 'Repositories', 'Manage projects and add repositories from GitHub.', 'folder_open', 'repositories', ['available-repositories']),
      page('connections', 'GitHub connections', 'Connect accounts and manage mention access.', 'link', 'github-app'),
      page('retention', 'Worktree retention', 'Set when inactive worktrees are removed.', 'history', '', ['worktree-retention'], ['worktree-'])
    ]
  },
  storage: {
    description: 'Review output usage, control quotas and manage stored revisions.',
    destinations: [
      page('overview', 'Overview', 'Output usage, quota and physical disk capacity.', 'bar_chart', 'storage-overview'),
      page('limits', 'Limits & retention', 'Upload quotas and automatic revision cleanup.', 'tune', 'storage-limits', ['storage-retention', 'storage-retention-days'], ['storage-global_', 'storage-chat_', 'storage-max_', 'storage-minimum_']),
      page('outputs', 'Stored outputs', 'Find outputs and review their current and historical revisions.', 'inventory_2', 'storage-outputs', ['storage-search', 'storage-sort']),
      page('maintenance', 'Maintenance', 'Inspect migrations and review manual cleanup.', 'build', 'storage-maintenance', [], ['storage-cleanup-'])
    ]
  }
}

const memberKeys = new Set(['account', 'api-keys', 'cli', 'appearance', 'workspace', 'usage', 'apps', 'agents'])
export const SETTINGS_SECTIONS = sections.map(section => ({
  ...section,
  ...navigation[section.key],
  group: { 'Account & workspace': 'Account & access', 'Your experience': 'Preferences' }[section.group] || section.group,
  member: memberKeys.has(section.key)
}))
export const SETTINGS_GROUPS = [...new Set(SETTINGS_SECTIONS.map(section => section.group))]
export const memberSettingKeys = new Set(SETTINGS_SECTIONS.filter(section => section.member).map(section => section.key))
const byKey = new Map(SETTINGS_SECTIONS.map(section => [section.key, section]))
export const findSettingsSection = key => byKey.get(key)
const agentsSection = findSettingsSection('agents')
const memberAgents = {
  ...agentsSection,
  label: 'Agents', group: 'Preferences', scope: 'Your account',
  description: 'Choose which shared agents appear in your chat lists.',
  entries: agentsSection.entries.filter(item => item.label === 'Agent visibility'),
  destinations: [page('saved-agents', 'Saved agents', 'Hide or show shared agents for yourself.', 'smart_toy', 'agent-profiles')]
}
export const settingsSectionsFor = isAdmin => isAdmin ? SETTINGS_SECTIONS : SETTINGS_SECTIONS.filter(section => section.member)
  .map(section => section.key === 'agents' ? memberAgents : section)
export const settingsPath = (category, destination) => ['/settings', category, destination].filter(Boolean).join('/')

export function settingsTargetId (hash = '') {
  if (!hash.startsWith('#')) return ''
  try { return decodeURIComponent(hash.slice(1)) } catch { return '' }
}

export function settingsDestinationFor (section, id) {
  if (!id) return undefined
  const destinations = section?.destinations || []
  return destinations.find(destination => destination.anchor === id || destination.targets.includes(id))
    || destinations.find(destination => destination.prefixes.some(prefix => id.startsWith(prefix)))
}

export function settingsLocation (section, id = '', query = {}) {
  const destination = settingsDestinationFor(section, id)
  const path = settingsPath(section?.key, destination?.key)
  return {
    path, query,
    // These are actual controls/sections on their new pages, not an old view selector.
    ...(id && destination?.anchor !== id ? { hash: `#${id}` } : {})
  }
}

/** Resolve old bookmarks before the pane mounts. Preserve unrelated query state. */
export function canonicalSettingsLocation (route) {
  const section = findSettingsSection(route.params.tab)
  if (!section) return route.params.tab ? { path: '/settings', replace: true } : undefined
  const requested = route.params.destination
  const id = settingsTargetId(route.hash)
  const destination = settingsDestinationFor(section, id)
  if (destination && destination.key !== requested) return { ...settingsLocation(section, id, route.query), replace: true, state: { settingsRedirectedAnchor: true } }
  if (requested) return section.destinations?.some(item => item.key === requested) ? undefined : { path: settingsPath(section.key), replace: true }
  const fromQuery = Object.entries(section.queryDestinations || {}).find(([key]) => typeof route.query[key] === 'string')?.[1]
  if (fromQuery) return { path: settingsPath(section.key, fromQuery), query: route.query, hash: route.hash, replace: true }
}

export const settingsScope = scope => ({ 'Workspace-wide': 'Shared workspace', Instance: 'Shared workspace', Workspace: 'Shared workspace', 'Workspace administrators': 'Shared workspace', 'Account & workspace': 'Your account' }[scope] || scope)

const normalize = value => String(value).toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim()
export function searchSettings (query, sections = SETTINGS_SECTIONS) {
  const words = normalize(query).split(/\s+/).filter(Boolean)
  if (!words.length) return []
  return sections.flatMap(section => section.entries.map(item => ({ ...item, section, scope: item.scope || section.scope })))
    .filter(item => {
      const destination = settingsDestinationFor(item.section, item.id)
      const text = normalize(`${item.section.label} ${item.section.aliases || ''} ${item.section.group} ${destination?.label || ''} ${item.label} ${item.description} ${item.keywords} ${item.id}`)
      return words.every(word => text.includes(word))
    })
    .sort((a, b) => Number(normalize(b.label).includes(normalize(query))) - Number(normalize(a.label).includes(normalize(query))))
}
