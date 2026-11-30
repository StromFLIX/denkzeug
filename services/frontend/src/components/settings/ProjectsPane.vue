<template>
  <h2 class="settings__title">Projects</h2>
  <p class="settings__intro">Connect repositories for agents to work on. Access is shared by the instance; each chat selects its own writable projects.</p>
  <ManagementViews :model-value="view" label="Project views" :views="views" @update:model-value="selectView" />
  <p v-if="error" class="projects-error" role="alert">{{ error }}</p>
  <p v-if="route.query.github === 'pending'" class="caption" role="status">Waiting for organization approval.</p>
  <section v-show="view === 'connections'" id="github-app" class="setting">
    <p v-if="appLoading" class="caption dim" role="status">Loading GitHub connections…</p>
    <p v-if="appError" class="projects-error" role="alert">{{ appError }} <button class="btn btn--sm" :disabled="appLoading" @click="loadApp">Retry connections</button></p>
    <div class="row project-heading">
      <div class="setting__label grow">GitHub connections</div>
      <button class="btn btn--icon btn--sm" aria-label="Refresh GitHub connections" :disabled="appLoading" @click="loadApp">
        <span class="material-icons">refresh</span><q-tooltip>Refresh connections</q-tooltip>
      </button>
    </div>
    <p class="caption dim">Connect personal and organization accounts separately. Each project keeps its own connection.</p>
    <div v-for="connection in app.connections" :key="connection.id" class="project-connection">
      <div class="row project-heading">
        <strong class="project-name grow">{{ connection.account || connection.slug || 'GitHub' }}</strong>
        <span class="chip" :class="connection.configured ? 'chip--success' : 'chip--warning'">{{ connectionState(connection) }}</span>
      </div>
      <span class="caption dim">{{ connection.slug }} · Installation {{ connection.installation_id }}</span>
      <span v-if="connection.automatic" class="caption dim">{{ connection.webhook?.last_received_at ? `Webhook received ${new Date(connection.webhook.last_received_at * 1000).toLocaleString()}` : 'Awaiting first webhook' }}</span>
      <p v-if="connection.mention_inbox?.pending" class="caption" role="status">{{ connection.mention_inbox.pending }} mention request(s) pending; {{ connection.mention_inbox.retrying }} retrying after a failure. Check App permissions and system events, then refresh to update.</p>
      <form v-if="connection.automatic" class="project-form" @submit.prevent="saveMentions(connection)">
        <label class="project-form__wide">Authorized GitHub user IDs
          <input v-model="mentionForms[connection.id].ids" :disabled="Boolean(busy)" class="field" placeholder="123456, 789012" :aria-label="`Authorized GitHub user IDs for ${connection.slug}`" />
        </label>
        <p class="caption dim project-form__wide">Empty disables mentions. These users can run the default agent with its tools and this repository's write access. Use numeric IDs, not usernames. Type @{{ connection.slug }} in a new issue comment (GitHub autocomplete is not required; the [bot] suffix is optional). Follow-up mentions continue the same chat. Only added, ready repositories are accepted. Existing Apps must enable Issues: read/write and the Issue comment event in GitHub App settings, then approve the installation update.</p>
        <label class="project-form__wide"><span><input v-model="mentionForms[connection.id].acknowledge" :disabled="Boolean(busy)" type="checkbox" /> Reply on GitHub with the chat link</span></label>
        <p class="caption dim project-form__wide">The link requires instance sign-in but reveals your instance URL. Existing Apps need Issues: read and write permission and the Issue comment webhook event enabled in GitHub App settings, then installation approval.</p>
        <button class="btn btn--sm" :disabled="Boolean(busy)">Save mention access</button>
      </form>
      <button v-if="connection.automatic" class="btn btn--sm" :aria-label="`Repository access for ${connection.account || connection.slug}`" :disabled="Boolean(busy) || appLoading" @click="connectApp(connection)">
        <span class="material-icons">open_in_new</span>Repository access
      </button>
      <a v-else-if="connection.install_url" class="btn btn--sm" :href="connection.install_url" target="_blank" rel="noopener noreferrer">
        <span class="material-icons">open_in_new</span>Repository access
      </a>
    </div>
    <form class="project-form" @submit.prevent="connectApp()">
      <label class="project-form__wide">Public instance URL
        <input v-model="form.public_url" class="field" type="url" placeholder="https://nautionette.example.com" :readonly="resuming" :disabled="appLoading || Boolean(busy)" required />
      </label>
      <label v-if="!resuming">App owner
        <select v-model="owner" class="field" :disabled="appLoading || Boolean(busy)"><option value="personal">Personal account</option><option value="organization">Organization</option></select>
      </label>
      <label v-if="!resuming && owner === 'organization'">Organization
        <input v-model="form.organization" class="field" placeholder="your-organization" pattern="[A-Za-z0-9-]+" maxlength="39" :disabled="appLoading || Boolean(busy)" required />
      </label>
      <div class="project-form__wide row project-actions">
        <button class="btn btn--primary btn--sm" :disabled="Boolean(busy) || appLoading">
          <span class="material-icons">open_in_new</span>{{ busy === 'app' ? 'Connecting...' : resuming ? 'Complete installation' : app.connections?.length ? 'Add GitHub connection' : 'Connect GitHub' }}
        </button>
        <button v-if="resuming" type="button" class="btn btn--sm" :disabled="Boolean(busy) || appLoading" @click="newApp = true">Connect another account</button>
        <button v-else-if="app.registered" type="button" class="btn btn--sm" @click="newApp = false">Resume pending installation</button>
      </div>
    </form>
  </section>

  <section v-show="view === 'repositories'" id="repositories" class="setting">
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
      <button class="btn btn--icon btn--sm" :aria-label="`Remove ${project.full_name}`" :disabled="Boolean(busy) || project.status === 'cloning'" @click="remove(project)">
        <span class="material-icons">remove_circle_outline</span><q-tooltip>Remove from projects; keep files</q-tooltip>
      </button>
    </div>
  </section>

  <section v-show="view === 'repositories'" id="available-repositories" class="setting">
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
    <p v-else-if="!app.configured" class="caption dim">Connect GitHub to browse available repositories. <button class="btn btn--sm" @click="selectView('connections')">Open GitHub connections</button></p>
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
  <WorktreeRetention v-show="view === 'retention'" ref="retention" />
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { useRoute, useRouter } from 'vue-router'
import { api, server } from '../../api'
import WorktreeRetention from './WorktreeRetention.vue'
import ManagementViews from './ManagementViews.vue'
import { guardManagementDrafts } from './management-drafts'

const $q = useQuasar()
const route = useRoute()
const router = useRouter()
const views = [{ id: 'repositories', label: 'Repositories' }, { id: 'connections', label: 'GitHub connections & mentions' }, { id: 'retention', label: 'Worktree retention' }]
const view = ref('repositories')
const retention = ref(null)
function selectView (id) {
  view.value = id
  router.replace({ hash: { repositories: '#repositories', connections: '#github-app', retention: '#worktree-retention' }[id] })
}
function revealSetting (id) {
  view.value = id === 'github-app' ? 'connections' : id === 'worktree-retention' ? 'retention' : 'repositories'
}
watch(() => route.hash, hash => {
  if (!hash) return
  try { revealSetting(decodeURIComponent(hash.slice(1))) } catch { /* Ignore malformed URL anchors. */ }
}, { immediate: true, flush: 'sync' })
defineExpose({ revealSetting })
const app = ref({ configured: false, connections: [] })
const selectedConnection = ref('')
const mentionForms = reactive({})
const mentionSaved = reactive({})
const connectionSaved = ref('')
const connectionDraft = () => JSON.stringify({ ...form, owner: owner.value, newApp: newApp.value })
const dirty = computed(() => Boolean(retention.value?.dirty) || Object.keys(mentionSaved).some(id => JSON.stringify(mentionForms[id]) !== mentionSaved[id]) || (connectionSaved.value && connectionDraft() !== connectionSaved.value))
guardManagementDrafts(dirty)

async function saveMentions (connection) {
  busy.value = `mentions-${connection.id}`
  error.value = ''
  try {
    const form = mentionForms[connection.id]
    const parts = form.ids.trim() ? form.ids.trim().split(/[\s,]+/) : []
    if (parts.some((value) => !/^[1-9][0-9]*$/.test(value) || !Number.isSafeInteger(Number(value)))) throw new Error('Enter positive numeric GitHub user IDs, separated by commas.')
    await api.configureMentions(connection.id, { user_ids: parts.map(Number), acknowledge: form.acknowledge })
    mentionSaved[connection.id] = JSON.stringify(form)
    $q.notify({ type: 'positive', message: 'GitHub mention access saved.' })
  } catch (failure) { error.value = failure.message }
  finally { busy.value = '' }
}
const availableConnections = computed(() => (app.value.connections || []).filter((connection) => connection.configured))
function connectionLabel (id) {
  const connection = (app.value.connections || []).find((item) => item.id === id)
  return connection ? `${connection.account || connection.slug} · ${connection.slug || connection.app_id} (${connection.installation_id})` : 'GitHub connection unavailable'
}
const newApp = ref(false)
const resuming = computed(() => app.value.registered && !newApp.value)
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
  busy.value = 'app'
  error.value = ''
  try {
    const payload = connection
      ? { public_url: connection.public_url || form.public_url, connection_id: connection.id }
      : { public_url: form.public_url, organization: !resuming.value && owner.value === 'organization' ? form.organization : '', new_app: newApp.value }
    const result = await api.connectProjectApp(payload)
    connectionSaved.value = connectionDraft()
    window.location.assign(result.start_url)
  } catch (failure) { error.value = failure.message }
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
.project-connection { display: grid; gap: 6px; margin-bottom: 14px; padding-bottom: 14px; border-bottom: 1px solid var(--border); overflow-wrap: anywhere; }
.project-connection .project-heading { margin-bottom: 0; }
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