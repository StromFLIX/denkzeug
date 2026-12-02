import { THEME_TOKENS } from './themes.js'
import { WORKSPACE_SETTINGS } from './preferences-schema.js'

const entry = (id, label, description, keywords = '') => ({ id, label, description, keywords })

/** A settings contribution supplies one pane and its search entries. No shell edits needed. */
export const SETTINGS_SECTIONS = [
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
      entry('new-chat-default-preference', 'Starting configuration on this device', 'Choose configured defaults or the last chat settings.', 'general remembered last reuse defaults device'),
      entry('default-model', 'Default model', 'Model inherited by agents and new chats.', 'provider AI LLM'),
      entry('default-agent', 'Default agent set', 'Container environment inherited by agents and new chats.', 'container image'),
      entry('default-reasoning', 'Default reasoning', 'Reasoning effort for the default model.', 'thinking high medium low provider'),
      entry('default-tools', 'Default tools', 'All, no, or selected MCP tools for new chats.', 'permissions capabilities access'),
      entry('default-projects', 'Default projects', 'Writable projects selected for new chats.', 'repositories git workspace'),
      entry('subagent-limits', 'Agent delegation limits', 'Instance-wide call tree depth, width and parallel calls.', 'subagents concurrency nested children recursion'),
      entry('history', 'Conversation memory', 'Native Pi sessions, persistent tools and automatic compaction.', 'context tokens history compact memory'),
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
    key: 'workspace', label: 'Workspace', icon: 'space_dashboard', group: 'Your experience', scope: 'This device',
    scopeNote: 'Layout and accessibility preferences apply only to this browser or app.',
    load: () => import('./components/settings/WorkspacePane.vue'),
    entries: WORKSPACE_SETTINGS.map(field => entry(field.key, field.label, field.description || field.group, field.group))
  },
  {
    key: 'agents', label: 'Agents & models', icon: 'memory', group: 'Build & connect', scope: 'Workspace-wide',
    load: () => import('./components/settings/AgentsPane.vue'),
    entries: [
      entry('agent-profiles', 'Saved agents', 'Reusable configurations with their own image, system prompt, model, tools and projects.', 'profile preset defaults inherit override duplicate avatar portrait persona instructions grouping'),
      entry('system-agent-settings', 'Show system agents', 'Show Denkzeug’s built-in system agents (such as Workflow Self-Healer) in Saved agents.', 'system agents self-healing healer hidden workflow'),
      entry('agent-profiles', 'Allowed subagents', 'Per-agent allowlist, empty by default. Enable delegation separately in the Agents tool group.', 'call wait permissions delegation'),
      entry('agent-profiles', 'Dreaming', 'Edit a saved agent to enable nightly reflection or review its private dream.', 'memory nightly reflection summaries learnings schedule'),
      entry('agent-sets', 'Agent sets', 'Available container environments and image readiness.', 'container docker runtime'),
      entry('model-integrations', 'Model integrations', 'Add, configure or test a model provider.', 'API key credentials OpenAI Anthropic OpenRouter gateway'),
      entry('available-models', 'Available models', 'Models discovered through your integrations.', 'catalog vendor provider refresh')
    ]
  },
  {
    key: 'model-tiers', label: 'Model tiers', icon: 'scatter_plot', group: 'Build & connect', scope: 'Instance',
    scopeNote: 'Shared intelligence minimums. Costs per 100 requests combine workspace usage with OpenRouter token telemetry; fallback stays on the selected provider.',
    load: () => import('./components/settings/ModelTiersPane.vue'),
    entries: [
      entry('model-tiers-overview', 'Intelligence levels', 'Cheapest qualifying model per 100 requests, with same-provider fallback.', 'basic general smart genius pareto frontier fallback openrouter intelligence'),
      entry('model-level-settings', 'Intelligence minimums and names', 'Rename the four levels and choose their minimum intelligence scores.', 'breakpoints thresholds minimum configure'),
      entry('model-failover-settings', 'Session failover', 'Resume from the working fallback model while the last agent reply is recent.', 'failover fallback sticky retry window hour minutes session'),
      entry('model-tiers-chart', 'Intelligence vs. cost per 100 requests scatter plot', 'Intelligence minimums, request costs and model verbosity for each provider.', 'scatter chart graph price composite 100 requests tokens'),
      entry('model-tiers-providers', 'Per-provider tier mapping & fallback order', 'Inspect how each provider maps to tiers and the exact Pareto fallback sequence.', 'provider fallback retry order chain')
    ]
  },
  {
    key: 'packages', label: 'Extension library', icon: 'inventory_2', group: 'Build & connect', scope: 'Workspace',
    scopeNote: 'Install once for the workspace; enable separately in each agent or chat.',
    load: () => import('./components/settings/PackagesPane.vue'),
    entries: [entry('pi-packages', 'Extension library', 'Install extensions, skills and prompts for the workspace. Select them separately in agents and chats.', 'npm git search resources secrets environment configuration install update rollback')]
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
      entry('system-workflow-settings', 'System workflows', 'Show built-in Temporal workflows such as agent dreaming in Workflows and All runs.', 'system dream temporal debug rerun hidden'),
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
      entry('storage-outputs', 'Stored outputs', 'List all output revisions. Find the largest or oldest files and preview permanent removal.', 'inventory cleanup remove delete CAD PDF downloads big')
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
export const SETTINGS_GROUPS = [...new Set(SETTINGS_SECTIONS.map(section => section.group))]

const normalize = value => String(value).toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim()
export function searchSettings (query, sections = SETTINGS_SECTIONS) {
  const words = normalize(query).split(/\s+/).filter(Boolean)
  if (!words.length) return []
  return sections.flatMap(section => section.entries.map(item => ({ ...item, section, scope: item.scope || section.scope })))
    .filter(item => {
      const text = normalize(`${item.section.label} ${item.section.aliases || ''} ${item.section.group} ${item.label} ${item.description} ${item.keywords} ${item.id}`)
      return words.every(word => text.includes(word))
    })
    .sort((a, b) => Number(normalize(b.label).includes(normalize(query))) - Number(normalize(a.label).includes(normalize(query))))
}
