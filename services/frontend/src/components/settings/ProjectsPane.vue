<template>
  <SettingsPageHeader :title="titles[destination]" :description="descriptions[destination]" />
  <p v-if="error && destination === 'repositories'" class="projects-error" role="alert">{{ error }}</p>
  <section v-show="destination === 'connections'" id="github-app" class="setting connections">
    <div v-if="app.connections?.length || appLoading || appError" class="settings-section-heading">
      <h2 class="project-section-title">Accounts</h2>
      <button type="button" class="btn btn--icon" aria-label="Refresh GitHub connections" :disabled="appLoading" @click="loadApp">
        <span class="material-icons" aria-hidden="true">refresh</span><q-tooltip>Refresh connections</q-tooltip>
      </button>
    </div>
    <p v-if="appLoading" class="caption dim" role="status">Loading GitHub connections…</p>
    <p v-if="appError" class="projects-error" role="alert">{{ appError }} <button class="btn btn--sm" :disabled="appLoading" @click="loadApp">Retry connections</button></p>
    <article v-for="connection in app.connections" :key="connection.id" class="project-connection">
      <div class="connection-row">
        <span class="connection-icon material-icons" aria-hidden="true">account_circle</span>
        <div class="connection-identity">
          <h3>{{ connection.account || connection.slug || 'GitHub' }}</h3>
          <span v-if="connection.slug" class="caption dim">@{{ connection.slug }}</span>
        </div>
        <span class="chip" :class="connection.configured ? 'chip--success' : 'chip--warning'">{{ connectionState(connection) }}</span>
        <button v-if="connection.automatic" class="btn btn--outline connection-access" :aria-label="`Repository access for ${connection.account || connection.slug}`" :disabled="Boolean(busy) || appLoading" @click="connectApp(connection)">
          {{ busy === `access-${connection.id}` ? 'Opening GitHub…' : 'Repository access' }} <span class="material-icons" aria-hidden="true">open_in_new</span>
        </button>
        <a v-else-if="connection.install_url" class="btn btn--outline connection-access" :href="connection.install_url" target="_blank" rel="noopener noreferrer" :aria-label="`Repository access for ${connection.account || connection.slug}`">
          Repository access <span class="material-icons" aria-hidden="true">open_in_new</span>
        </a>
      </div>
      <p v-if="connectErrors[connection.id]" class="projects-error" role="alert">{{ connectErrors[connection.id] }}</p>
      <p v-if="connection.mention_inbox?.pending" class="caption connection-notice" role="status">{{ connection.mention_inbox.pending }} pending {{ connection.mention_inbox.pending === 1 ? 'mention' : 'mentions' }}<template v-if="connection.mention_inbox.retrying">, {{ connection.mention_inbox.retrying }} retrying after a failure. Check permissions and system events</template>.</p>
      <SettingsDisclosure v-if="connection.automatic" title="Mention access" :meta="mentionMeta(connection)" class="connection-disclosure">
        <form class="connection-editor" @submit.prevent="saveMentions(connection)">
          <label class="connection-field">Authorized GitHub user IDs
            <input v-model="mentionForms[connection.id].ids" :disabled="Boolean(busy)" class="field" placeholder="123456, 789012" :aria-label="`Authorized GitHub user IDs for ${connection.slug}`" :aria-describedby="`mention-access-${connection.id}`" @input="clearMentionError(connection.id)" />
          </label>
          <p :id="`mention-access-${connection.id}`" class="caption dim">Use numeric IDs, not usernames. Leave empty to disable mentions. Authorized users can run the default agent with its tools and write access to the repository.</p>
          <label class="mention-checkbox"><input v-model="mentionForms[connection.id].acknowledge" :disabled="Boolean(busy)" type="checkbox" :aria-describedby="`mention-reply-${connection.id}`" @change="clearMentionError(connection.id)" /> Reply on GitHub with the chat link</label>
          <p :id="`mention-reply-${connection.id}`" class="caption dim">The link reveals your instance URL and requires sign-in.</p>
          <SettingsSaveBar :dirty="mentionDirty(connection.id)" :saving="busy === `mentions-${connection.id}`" :error="mentionErrors[connection.id]">
            <template #actions>
              <button type="button" class="btn btn--outline" :disabled="Boolean(busy)" @click="discardMentions(connection.id)">Discard</button>
              <button class="btn btn--primary" :disabled="Boolean(busy)">Save mention access</button>
            </template>
          </SettingsSaveBar>
        </form>
      </SettingsDisclosure>
      <SettingsDisclosure title="Installation details" class="connection-disclosure">
        <div class="connection-details caption dim">
          <p>Installation {{ connection.installation_id }}</p>
          <template v-if="connection.automatic">
            <p>{{ connection.webhook?.last_received_at ? `Last webhook: ${new Date(connection.webhook.last_received_at * 1000).toLocaleString()}` : 'Awaiting first webhook' }}</p>
            <p>Mention <strong>@{{ connection.slug }}</strong> in a new issue comment on an added, ready repository. The [bot] suffix is optional. Follow-up mentions continue the same chat.</p>
            <p>Existing Apps need Issues: read and write, the Issue comment event, and approval of the installation update.</p>
          </template>
        </div>
      </SettingsDisclosure>
    </article>
    <div v-if="app.configured || (setupOptional && !appError)" class="settings-section-heading connections-footer">
      <RouterLink v-if="app.configured" class="btn btn--sm connections-next" to="/settings/projects/repositories">Browse repositories <span class="material-icons" aria-hidden="true">chevron_right</span></RouterLink>
      <button v-if="setupOptional && !appError" class="btn btn--outline" type="button" aria-controls="github-connection-setup" :aria-expanded="setupOpen" :disabled="Boolean(busy)" @click="setupOpen = !setupOpen">{{ setupOpen ? 'Hide setup' : 'Add GitHub connection' }}</button>
    </div>
    <div v-if="!appError && (!appLoading || app.connections?.length)" v-show="!setupOptional || setupOpen" class="connection-setup" :class="{ 'connection-setup--additional': app.connections?.length }">
      <form id="github-connection-setup" class="project-form" @submit.prevent="connectApp()">
        <div class="project-form__wide">
          <h2 class="project-section-title">{{ resuming ? 'Finish setup' : app.connections?.length ? 'Connect another account' : 'Connect your first account' }}</h2>
          <p v-if="resuming && route.query.github === 'pending'" class="caption connection-notice" role="status">Waiting for organization approval.</p>
          <p class="caption dim">{{ resuming ? 'Return to GitHub to finish the installation.' : 'Create the App on GitHub, then choose the repositories it can write to. Connect each account separately.' }}</p>
        </div>
        <label v-if="!resuming">App owner
          <select v-model="owner" class="field" :disabled="appLoading || Boolean(busy)"><option value="personal">Personal account</option><option value="organization">Organization</option></select>
        </label>
        <label v-if="!resuming && owner === 'organization'">Organization
          <input v-model="form.organization" class="field" placeholder="your-organization" pattern="[A-Za-z0-9\-]+" maxlength="39" :disabled="appLoading || Boolean(busy)" required />
        </label>
        <label class="project-form__wide">Public instance URL
          <input v-model="form.public_url" class="field" type="url" placeholder="https://denkzeug.example.com" :aria-describedby="resuming ? undefined : 'github-setup-url-hint'" :readonly="resuming" :disabled="appLoading || Boolean(busy)" required />
        </label>
        <p v-if="!resuming" id="github-setup-url-hint" class="caption dim project-form__wide">Use the public HTTPS address GitHub can reach.</p>
        <p v-if="connectErrors.setup" class="projects-error project-form__wide" role="alert">{{ connectErrors.setup }}</p>
        <div class="project-form__wide row project-actions">
          <button class="btn btn--primary" :disabled="Boolean(busy) || appLoading">
            {{ busy === 'app' ? 'Connecting…' : resuming ? 'Complete installation' : app.connections?.length ? 'Continue to GitHub' : 'Connect GitHub' }} <span class="material-icons" aria-hidden="true">open_in_new</span>
          </button>
          <button v-if="resuming" type="button" class="btn" :disabled="Boolean(busy) || appLoading" @click="setNewApp(true)">Connect another account</button>
          <button v-else-if="app.registered" type="button" class="btn" :disabled="Boolean(busy) || appLoading" @click="setNewApp(false)">Resume pending installation</button>
        </div>
      </form>
    </div>
  </section>

  <section v-show="destination === 'repositories'" id="repositories" class="setting">
    <div class="row project-heading">
      <div class="setting__label grow">Repositories</div>
      <span class="caption mono dim">/projects</span>
      <button class="btn btn--icon btn--sm" aria-label="Refresh projects" :disabled="loading" @click="refresh">
        <span class="material-icons">refresh</span><q-tooltip>Refresh projects</q-tooltip>
      </button>
    </div>
    <p v-if="projectError" class="projects-error" role="alert">{{ projectError }} <button class="btn btn--sm" :disabled="loading" @click="refresh">Retry projects</button></p>
    <p v-if="loading" class="caption dim" role="status">Loading projects...</p>
    <p v-else-if="!projects.length && !projectError" class="caption dim">No projects added. Add an available repository below, or open GitHub connections to grant access.</p>
    <div v-for="project in projects" :key="project.id" class="project-row">
      <span class="material-icons project-row__icon">folder_open</span>
      <div class="grow">
        <strong class="project-name">{{ project.full_name }}</strong>
        <span class="caption dim">{{ connectionLabel(project.connection_id) }}</span>
        <span v-if="project.status === 'ready'" class="caption dim">Ready for chats to select as a writable project.</span>
        <span class="caption dim mono project-path">{{ project.path }}</span>
        <p v-if="project.error" class="projects-error caption">{{ project.error }}</p>
      </div>
      <span class="chip" :class="project.status === 'ready' ? 'chip--success' : 'chip--warning'">{{ project.status === 'cloning' ? 'Downloading' : project.status }}</span>
      <button v-if="project.status === 'failed'" class="btn btn--icon btn--sm" :aria-label="`Retry ${project.full_name}`" :disabled="Boolean(busy)" @click="add(project.full_name, project.connection_id)">
        <span class="material-icons">refresh</span><q-tooltip>Retry download</q-tooltip>
      </button>
      <SettingsActionsMenu :label="`Actions for ${project.full_name}`"><q-item v-close-popup clickable :disable="Boolean(busy) || project.status === 'cloning'" @click="remove(project)"><q-item-section>Remove project</q-item-section></q-item></SettingsActionsMenu>
    </div>
  </section>

  <section v-show="destination === 'repositories'" id="available-repositories" class="setting">
    <div class="row project-heading">
      <div class="setting__label grow">Available repositories</div>
      <button v-if="app.configured" class="btn btn--icon btn--sm" aria-label="Refresh GitHub repositories" :disabled="repositoryLoading" @click="loadRepositories(1)">
        <span class="material-icons">refresh</span><q-tooltip>Refresh repositories</q-tooltip>
      </button>
    </div>
    <div v-if="app.configured" class="project-selector">
      <label for="github-project-connection">GitHub connection</label>
      <select id="github-project-connection" v-model="selectedConnection" class="field" :disabled="appLoading" @change="loadRepositories(1)">
        <option v-for="connection in availableConnections" :key="connection.id" :value="connection.id">{{ connectionLabel(connection.id) }}</option>
      </select>
    </div>
    <input v-if="app.configured" v-model="query" class="field project-search" aria-label="Search GitHub repositories" placeholder="Search repositories" />
    <p v-if="repositoryError" class="projects-error" role="alert">{{ repositoryError }} <button class="btn btn--sm" :disabled="repositoryLoading" @click="loadRepositories(page)">Retry repositories</button></p>
    <p v-if="appLoading" class="caption dim" role="status">Loading repository access…</p>
    <p v-else-if="appError" class="projects-error" role="alert">Repository access could not be loaded. {{ appError }} <button class="btn btn--sm" @click="loadApp">Retry repository access</button></p>
    <p v-else-if="!app.configured" class="caption dim">Connect GitHub to browse available repositories. <RouterLink class="btn btn--sm" to="/settings/projects/connections">Open GitHub connections</RouterLink></p>
    <p v-else-if="repositoryLoading" class="caption dim" role="status">Loading repositories...</p>
    <p v-else-if="!filtered.length && !repositoryError" class="caption dim">No matching repositories on this page.</p>
    <div v-for="repository in filtered" :key="repository.id" class="project-row">
      <span class="material-icons project-row__icon">{{ repository.private ? 'lock' : 'code' }}</span>
      <div class="grow project-name">{{ repository.full_name }}</div>
      <button class="btn btn--sm btn--outline" :disabled="Boolean(busy) || added.has(repository.id)" @click="add(repository.full_name, selectedConnection)">
        <span class="material-icons">{{ added.has(repository.id) ? 'check' : 'download' }}</span>{{ added.has(repository.id) ? 'Added' : 'Add' }}
      </button>
    </div>
    <div v-if="total > 50" class="row project-pagination">
      <button class="btn btn--icon btn--sm" aria-label="Previous repositories" :disabled="page === 1 || repositoryLoading" @click="loadRepositories(page - 1)"><span class="material-icons">chevron_left</span></button>
      <span class="caption dim">{{ page }} / {{ Math.ceil(total / 50) }}</span>
      <button class="btn btn--icon btn--sm" aria-label="Next repositories" :disabled="page * 50 >= total || repositoryLoading" @click="loadRepositories(page + 1)"><span class="material-icons">chevron_right</span></button>
    </div>
  </section>
  <WorktreeRetention v-show="destination === 'retention'" ref="retention" />
</template>

<script setup>
import SettingsActionsMenu from './SettingsActionsMenu.vue'
import { useSettingsDestination } from '../../settings-destination.js'
import SettingsPageHeader from './SettingsPageHeader.vue'
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { useQuasar } from 'quasar'
import { useRoute } from 'vue-router'
import { api, server } from '../../api'
import WorktreeRetention from './WorktreeRetention.vue'
import SettingsDisclosure from './SettingsDisclosure.vue'
import SettingsSaveBar from './SettingsSaveBar.vue'
import { guardManagementDrafts } from './destination-pane-drafts.js'

const destination = useSettingsDestination()
const titles = { repositories: 'Repositories', connections: 'GitHub connections', retention: 'Worktree retention' }
const descriptions = { repositories: 'Add repositories that agents can use as writable projects.', connections: 'Choose which GitHub accounts and repositories Denkzeug can access.', retention: 'Delete inactive worktrees without deleting chats, attachments or outputs.' }

const $q = useQuasar()
const route = useRoute()
const retention = ref(null)
const app = ref({ configured: false, connections: [] })
const selectedConnection = ref('')
const mentionForms = reactive({})
const mentionSaved = reactive({})
const mentionErrors = reactive({})
const connectErrors = reactive({})
const connectionSaved = ref('')
const connectionDraft = () => JSON.stringify({ ...form, owner: owner.value, newApp: newApp.value })
const dirty = computed(() => Boolean(retention.value?.dirty) || Object.keys(mentionSaved).some(mentionDirty) || (connectionSaved.value && connectionDraft() !== connectionSaved.value))
guardManagementDrafts(dirty, '/settings/projects', computed(() => Boolean(busy.value || retention.value?.saving)))

function mentionDirty (id) {
  return JSON.stringify(mentionForms[id]) !== mentionSaved[id]
}
function mentionMeta (connection) {
  if (mentionDirty(connection.id)) return 'Unsaved changes'
  const count = (mentionForms[connection.id]?.ids || '').split(',').filter(Boolean).length
  return count ? `${count} authorized` : 'Off'
}
function clearMentionError (id) {
  delete mentionErrors[id]
}
function discardMentions (id) {
  Object.assign(mentionForms[id], JSON.parse(mentionSaved[id]))
  clearMentionError(id)
}

async function saveMentions (connection) {
  if (busy.value || !mentionDirty(connection.id)) return
  busy.value = `mentions-${connection.id}`
  delete mentionErrors[connection.id]
  try {
    const form = mentionForms[connection.id]
    const parts = form.ids.trim() ? form.ids.trim().split(/[\s,]+/) : []
    if (parts.some((value) => !/^[1-9][0-9]*$/.test(value) || !Number.isSafeInteger(Number(value)))) throw new Error('Enter positive numeric GitHub user IDs, separated by commas.')
    await api.configureMentions(connection.id, { user_ids: parts.map(Number), acknowledge: form.acknowledge })
    form.ids = parts.join(', ')
    mentionSaved[connection.id] = JSON.stringify(form)
    $q.notify({ type: 'positive', message: 'GitHub mention access saved.' })
  } catch (failure) { mentionErrors[connection.id] = failure.message }
  finally { busy.value = '' }
}
const availableConnections = computed(() => (app.value.connections || []).filter((connection) => connection.configured))
function connectionLabel (id) {
  const connection = (app.value.connections || []).find((item) => item.id === id)
  return connection ? `${connection.account || connection.slug} · ${connection.slug || connection.app_id} (${connection.installation_id})` : 'GitHub connection unavailable'
}
const setupOpen = ref(false)
const newApp = ref(false)
const resuming = computed(() => app.value.registered && !newApp.value)
const setupOptional = computed(() => Boolean(app.value.connections?.length && !app.value.registered))
function setNewApp (value) {
  newApp.value = value
  delete connectErrors.setup
}
const form = reactive({ public_url: server.url || location.origin, organization: '' })
const owner = ref('personal')
const appLoading = ref(true)
const connectionState = (connection) => connection.configured ? 'Connected' : ({ suspended: 'Suspended', removed: 'Installation removed', permissions_required: 'Permissions required' }[connection.installation_status] || 'Installation pending')
const projects = ref([])
const repositories = ref([])
const page = ref(1)
const total = ref(0)
const query = ref('')
const loading = ref(false)
const repositoryLoading = ref(false)
const busy = ref('')
const error = ref('')
const projectError = ref(''), appError = ref(''), repositoryError = ref('')
let timer
let disposed = false
let repositoryRequest = 0
const added = computed(() => new Set(projects.value.map((project) => project.repository_id)))
const filtered = computed(() => repositories.value.filter((repository) => repository.full_name.toLowerCase().includes(query.value.trim().toLowerCase())))

async function refresh () {
  if (loading.value) return
  clearTimeout(timer)
  loading.value = true
  projectError.value = ''
  try { const data = await api.projects(); if (!disposed) projects.value = data.projects }
  catch (failure) { if (!disposed) projectError.value = failure.message }
  finally {
    loading.value = false
    if (!disposed && projects.value.some((project) => project.status === 'cloning')) timer = setTimeout(refresh, 2000)
  }
}

async function loadRepositories (nextPage) {
  const request = ++repositoryRequest
  repositories.value = []
  total.value = 0
  page.value = nextPage
  if (!selectedConnection.value) { repositoryLoading.value = false; return }
  repositoryLoading.value = true
  repositoryError.value = ''
  try {
    const result = await api.projectRepositories(nextPage, selectedConnection.value)
    if (request !== repositoryRequest || disposed) return
    repositories.value = result.repositories
    total.value = result.total_count
  } catch (failure) { if (request === repositoryRequest && !disposed) repositoryError.value = failure.message }
  finally { if (request === repositoryRequest) repositoryLoading.value = false }
}

async function loadApp () {
  appLoading.value = true
  appError.value = ''
  try {
    const data = await api.projectApp()
    if (disposed) return
    app.value = data
    for (const connection of app.value.connections || []) {
      if (!mentionForms[connection.id] || JSON.stringify(mentionForms[connection.id]) === mentionSaved[connection.id]) {
        mentionForms[connection.id] = { ids: (connection.mention_user_ids || []).join(', '), acknowledge: connection.mention_acknowledge !== false }
        mentionSaved[connection.id] = JSON.stringify(mentionForms[connection.id])
      }
    }
    if (!connectionSaved.value) {
      if (app.value.public_url) form.public_url = app.value.public_url
      connectionSaved.value = connectionDraft()
    }
    if (!availableConnections.value.some((connection) => connection.id === selectedConnection.value)) {
      selectedConnection.value = availableConnections.value[0]?.id || ''
    }
    if (!disposed) await loadRepositories(1)
  } catch (failure) { if (!disposed) appError.value = failure.message }
  finally { appLoading.value = false }
}

async function connectApp (connection) {
  if (busy.value || appLoading.value) return
  const key = connection?.id || 'setup'
  busy.value = connection ? `access-${connection.id}` : 'app'
  delete connectErrors[key]
  try {
    const payload = connection
      ? { public_url: connection.public_url || form.public_url, connection_id: connection.id }
      : { public_url: form.public_url, organization: !resuming.value && owner.value === 'organization' ? form.organization : '', new_app: newApp.value }
    const result = await api.connectProjectApp(payload)
    if (!connection) connectionSaved.value = connectionDraft()
    window.location.assign(result.start_url)
  } catch (failure) { connectErrors[key] = failure.message }
  finally { busy.value = '' }
}

async function add (fullName, connectionId) {
  busy.value = fullName
  error.value = ''
  try { await api.addProject(fullName, connectionId); await refresh() }
  catch (failure) { error.value = failure.message }
  finally { busy.value = '' }
}

function remove (project) {
  $q.dialog({ title: `Remove ${project.full_name}?`, message: 'Local files and unpushed changes will be kept.', cancel: true }).onOk(async () => {
    busy.value = project.id
    error.value = ''
    try { await api.removeProject(project.id); await refresh() }
    catch (failure) { error.value = failure.message }
    finally { busy.value = '' }
  })
}

onMounted(() => { refresh(); loadApp() })
onUnmounted(() => { disposed = true; clearTimeout(timer) })
</script>

<style scoped>
.project-heading { gap: 8px; margin-bottom: 12px; flex-wrap: wrap; }
.project-heading .material-icons, .project-actions .material-icons, .project-row .btn .material-icons { font-size: 1rem; }
.project-form { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px; }
.project-form label { display: flex; flex-direction: column; gap: 6px; min-width: 0; font-size: 0.8125rem; }
.project-form input { min-width: 0; max-width: 100%; }
.project-form__wide { grid-column: 1 / -1; }
.project-actions { gap: 8px; flex-wrap: wrap; }
.project-actions .btn { white-space: normal; text-align: left; }
.connections { display: grid; gap: 12px; }
.project-section-title { margin: 0; font-size: .9375rem; font-weight: 650; line-height: 1.4; }
.connections .btn { min-height: 44px; white-space: normal; }
.connections .btn .material-icons { font-size: 1rem; }
.connections-footer { padding-block: 4px; }
.connections-footer > button { margin-inline-start: auto; }
.connections-next { color: var(--accent); text-decoration: none; }
.project-connection { padding: 14px 16px 0; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-panel); overflow-wrap: anywhere; }
.connection-row { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 12px; padding-bottom: 12px; }
.connection-icon { display: grid; place-items: center; flex: none; width: 36px; height: 36px; font-size: 1.25rem; border-radius: var(--radius-sm); color: var(--text-muted); background: var(--surface-hover); }
.connection-identity { flex: 1; min-width: 7ch; }
.connection-identity h3 { margin: 0; font-size: .875rem; font-weight: 650; line-height: 1.4; }
.connection-access { flex: none; }
.connection-disclosure + .connection-disclosure { margin-top: 0; }
.connection-disclosure :deep(summary) { padding-block: 9px; min-height: 44px; }
.connection-details, .connection-editor, .connection-field, .connection-setup { display: grid; gap: 8px; min-width: 0; }
.connection-editor p, .connection-details p { max-width: 64ch; }
.connection-field, .mention-checkbox { font-size: .8125rem; }
.connection-field .field { width: 100%; }
.mention-checkbox { display: flex; align-items: center; gap: 8px; margin-top: 4px; min-height: 44px; }
.mention-checkbox input { flex: none; margin: 0; }
.project-connection .connection-notice, .connection-setup .connection-notice { margin-bottom: 8px; color: var(--warning); }
.project-connection > .projects-error { margin-bottom: 8px; }
.connection-setup--additional { padding-top: 12px; border-top: 1px solid var(--border); }
.connection-setup h2 + p { margin-top: 4px; }
#github-setup-url-hint { margin-top: -8px; }
@container settings-content (width < 30rem) {
  .connection-access { flex-basis: 100%; justify-content: space-between; }
}
@container settings-content (width < 22rem) {
  .connection-icon { display: none; }
  .connection-disclosure :deep(summary) { gap: 6px; }
  .connection-disclosure :deep(.settings-disclosure__meta) { font-size: .625rem; }
  .connections-footer > button { margin-inline-start: 0; }
}

.project-selector { display: grid; gap: 6px; margin-bottom: 12px; font-size: 0.8125rem; }
.project-selector select { min-width: 0; width: 100%; }
.project-row { display: flex; align-items: center; gap: 8px; padding: 12px 0; border-bottom: 1px solid var(--border); }
.project-row > .grow { min-width: 0; }
.project-row__icon { flex: none; font-size: 1.25rem; color: var(--text-dim); }
.project-name { display: block; overflow-wrap: anywhere; font-size: 0.8125rem; }
.project-path { display: block; overflow-wrap: anywhere; margin-top: 4px; }
.projects-error { color: var(--danger); overflow-wrap: anywhere; }
.project-search { width: 100%; }
.project-pagination { justify-content: flex-end; gap: 8px; padding-top: 10px; }
@media (max-width: 420px) {
  .project-form { grid-template-columns: minmax(0, 1fr); }
  .project-row { flex-wrap: wrap; }
  .project-row > .grow { flex-basis: calc(100% - 36px); }
}
</style>