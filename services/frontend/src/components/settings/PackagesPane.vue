<template>
  <button v-if="selectedPackage" class="btn settings-editor-back" type="button" aria-label="Back to Installed extensions" @click="closeConfiguration"><span class="material-icons" aria-hidden="true">arrow_back</span>Installed extensions</button>
  <SettingsPageHeader :title="selectedPackage ? selectedPackage.metadata?.resolved || selectedPackage.source : titles[destination]" :description="selectedPackage ? 'Configure this package for future selections. Existing chats and agents keep their pinned revisions.' : 'Install extensions, skills and prompts once, then enable them in agents or chats.'" />
  <p v-if="error" class="caption field-hint--bad" role="alert">{{ error }} <button v-if="loadFailed" type="button" class="btn btn--sm" @click="load">Retry loading</button></p>
  <p v-if="loading" class="caption dim" role="status">Loading library…</p>
  <section v-show="destination === 'installed' && !selectedPackage" id="pi-packages" aria-label="Installed packages">
    <div v-if="!loading && !error && !installations.length" class="library-empty">
      <span class="material-icons" aria-hidden="true">extension</span><h3>Your extension library is empty</h3>
      <p class="caption dim">Find a package or install from npm or a public GitHub URL. Installing does not enable it in any chat.</p>
      <RouterLink class="btn btn--primary" to="/settings/packages/discover">Find extensions</RouterLink>
    </div>
    <article v-for="item in installations" :key="item.id" class="library-card">
      <div class="library-card__head"><span class="material-icons" aria-hidden="true">extension</span>
        <div class="grow"><h3>{{ item.metadata?.resolved || item.source }}</h3><p class="caption dim">{{ resources(item) }}</p></div>
        <span class="chip" :class="label(item) === 'Installed' ? 'chip--success' : 'chip--warning'">{{ label(item) }}</span>
      </div>
      <p v-if="pending(item)" class="caption dim" role="status">Downloading and installing dependencies. This can take up to five minutes; you can leave this page.</p>
      <p v-if="item.error" class="caption field-hint--bad" role="alert">{{ item.error }}</p>
      <p v-if="item.status === 'ready' && checks[artifactKey(item)]" class="caption dim" role="status">{{ checkMessages[checks[artifactKey(item)]] }}</p>
      <button v-if="item.status === 'failed'" type="button" class="btn btn--sm" :disabled="busy" @click="install(item.source, item.allow_scripts)">Retry installation</button>
      <template v-if="item.status === 'ready'">
        <button v-if="checks[artifactKey(item)] === 'missing'" type="button" class="btn btn--primary btn--sm" :disabled="busy" @click="reinstall(item)">Reinstall</button>
        <RouterLink v-else class="btn btn--outline btn--sm" :to="{ path: '/settings/packages/installed', query: { package: item.id } }">Configure package</RouterLink>
      </template>
      <SettingsDisclosure class="library-card__details" title="Installation details">
        <p class="caption dim">{{ item.source }} · {{ item.allow_scripts ? 'Install scripts allowed' : 'Install scripts disabled' }}</p>
        <p v-if="item.status === 'ready'" class="caption dim">Updating installs a separate version. Existing chats and agents stay pinned until you change their selection.</p>
        <pre v-if="item.metadata?.resources">{{ JSON.stringify(item.metadata.resources, null, 2) }}</pre>
        <div v-if="!pending(item)" class="library-card__actions">
          <button v-if="item.status === 'ready'" type="button" class="btn btn--sm" :disabled="busy" @click="check(item)">Check installation</button>
          <RouterLink v-if="item.status === 'ready'" class="btn btn--sm" :to="{ path: '/settings/packages/discover', query: { source: updateSource(item) } }">Update or change version</RouterLink>
          <button type="button" class="btn btn--sm" :disabled="busy" @click="remove(item)">Remove from library</button>
        </div>
      </SettingsDisclosure>
    </article>
    <p v-if="installations.length" class="caption dim library-next">Enable installed packages in <RouterLink to="/settings/agents#agent-profiles">Agents</RouterLink> or use <strong>Extensions</strong> alongside Tools and Projects below a message.</p>
  </section>
  <p v-if="destination === 'installed' && route.query.package && !loading && !selectedPackage" role="status" class="caption muted">This package is not in the installed library. <RouterLink to="/settings/packages/installed">Return to installed extensions</RouterLink></p>
  <template v-if="selectedPackage">
    <p v-if="revisionError" class="caption field-hint--bad" role="alert">{{ revisionError }} <button type="button" class="btn btn--sm" @click="loadConfiguration(selectedPackage.default_revision_id)">Retry loading configuration</button></p>
    <p v-else-if="selectedPackage.default_revision_id && !revisions[selectedPackage.default_revision_id]" class="caption dim" role="status">Loading configuration…</p>
    <PackageConfiguration v-if="revisions[selectedPackage.default_revision_id]" :key="selectedPackage.id" :revision="revisions[selectedPackage.default_revision_id]" :disabled="busy" library inline @replace="configured(selectedPackage, $event)" @busy="busy = $event" />
  </template>
  <section v-show="destination === 'discover'" aria-label="Discover packages">
    <p class="caption library-warning">Third-party extensions run with the agent’s access to tools, projects and supplied secrets. Only install code you trust. Terminal-only UI, interactive setup and background work across turns are not supported.</p>
    <WorkspaceSearchButton label="Search Pi packages" scope="packages" />
    <PackageSearch action-label="Install" :disabled="busy" :installations="installations" @select="install($event)" />
    <SettingsDisclosure class="settings-disclosure library-source" :open="Boolean(source)" title="Install from npm or public GitHub">
      <div class="library-source__body">
        <label class="setting__label" for="package-source">Package source</label>
        <div class="library-source__input"><input id="package-source" v-model="source" class="field grow" placeholder="npm:package@version or https://github.com/owner/repo@ref" :disabled="busy" />
          <button type="button" class="btn btn--primary" :disabled="busy || !source.trim()" @click="install(source, allowScripts)">Install source</button></div>
        <label class="caption"><input v-model="allowScripts" type="checkbox" :disabled="busy" /> Allow installation scripts (executes third-party install code)</label>
      </div>
    </SettingsDisclosure>
  </section>
</template>
<script setup>
import SettingsDisclosure from './SettingsDisclosure.vue'
import { useSettingsDestination, useSettingsEditor } from '../../settings-destination.js'
import SettingsPageHeader from './SettingsPageHeader.vue'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { backTo } from '../../router.js'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../../api'
import PackageSearch from './PackageSearch.vue'
import WorkspaceSearchButton from '../WorkspaceSearchButton.vue'
import PackageConfiguration from './PackageConfiguration.vue'
const destination = useSettingsDestination()
const titles = { installed: 'Installed extensions', discover: 'Discover packages' }

const route = useRoute()
const router = useRouter()
const installations = ref([]), revisions = ref({}), source = ref(''), allowScripts = ref(false), busy = ref(false), loading = ref(true), error = ref('')
const checks = ref({}), revisionError = ref(''), loadFailed = ref(false)
const checkMessages = {
  checking: 'Checking the artifact…',
  present: 'Artifact found. This check does not run the extension.',
  missing: 'Artifact missing. Reinstall the pinned version to restore it for existing chats and agents.',
  ownership_mismatch: 'Artifact ownership does not match this deployment. Restore a backup or install a new copy.',
  unknown: 'Could not check the artifact. Try again shortly.'
}
function artifactKey (item) { return item.metadata?.artifact_id || item.id }
function pending (item) { return item.status === 'installing' || item.status === 'repairing' }
function label (item) {
  if (item.status === 'installing') return 'Installing…'
  if (item.status === 'repairing') return 'Reinstalling…'
  if (item.status === 'failed') return 'Failed'
  if (checks.value[artifactKey(item)] === 'missing') return 'Artifact missing'
  if (checks.value[artifactKey(item)] === 'ownership_mismatch') return 'Ownership mismatch'
  return 'Installed'
}
function updateSource (item) {
  const source = item.metadata?.resolved || item.source
  if (source.startsWith('npm:')) return source.replace(/(.+)@[^/@]+$/, '$1') + '@latest'
  return item.source
}
const selectedPackage = computed(() => destination.value === 'installed' && installations.value.find(item => item.id === route.query.package && item.status === 'ready'))
function closeConfiguration () { return backTo('/settings/packages/installed') }
useSettingsEditor(computed(() => Boolean(selectedPackage.value)), 'Installed extensions', closeConfiguration)
let timer, disposed = false, generation = 0, revisionGeneration = 0
watch(() => route.query.source, value => { if (typeof value === 'string' && value) { source.value = value } }, { immediate: true })
function resources (item) { return Object.keys(item.metadata?.resources || {}).join(' · ') || item.source }
function configured (item, revision) { revisions.value[revision.id] = revision; item.default_revision_id = revision.id }
async function load () {
  const current = ++generation
  clearTimeout(timer)
  try {
    const data = await api.packageInstallations()
    if (disposed || current !== generation) return
    installations.value = data.installations
    if (loadFailed.value) error.value = ''
    loadFailed.value = false
    if (data.installations.some(pending)) timer = setTimeout(load, 1500)
  } catch (failure) {
    if (!disposed && current === generation) {
      loadFailed.value = true
      error.value = failure.message
    }
  } finally { if (!disposed && current === generation) loading.value = false }
}
async function loadConfiguration (id) {
  const current = ++revisionGeneration
  revisionError.value = ''
  if (!id || revisions.value[id]) return
  try {
    const revision = await api.packageRevision(id)
    if (!disposed) revisions.value[id] = revision
  } catch (failure) {
    if (!disposed && current === revisionGeneration) revisionError.value = failure.message
  }
}
watch(() => selectedPackage.value?.default_revision_id, loadConfiguration)
async function act (action) {
  if (busy.value) return
  busy.value = true; error.value = ''; loadFailed.value = false
  try { await action() }
  catch (failure) { if (!disposed) error.value = failure.message }
  finally { busy.value = false }
}
function check (item) {
  return act(async () => {
    const key = artifactKey(item)
    checks.value[key] = 'checking'
    try { checks.value[key] = (await api.packageArtifact(item.id)).status }
    catch { checks.value[key] = 'unknown' }
  })
}
function reinstall (item) {
  return act(async () => {
    await api.reinstallPackage(item.id)
    await load()
  })
}
function remove (item) {
  if (busy.value || !window.confirm('Remove this package from the library? Existing chats and agents keep their selections. This does not delete the artifact or free disk space.')) return
  return act(async () => {
    await api.removePackage(item.id)
    await load()
  })
}
function install (value, scripts = false) {
  return act(async () => {
    await api.installPackage({ source: value.trim(), allow_scripts: scripts })
    if (!disposed) {
      if (destination.value === 'discover') await router.push('/settings/packages/installed')
      await load()
    }
  })
}
onMounted(load)
onUnmounted(() => { disposed = true; clearTimeout(timer) })
</script>
<style scoped>
.library-empty { text-align: center; padding: 36px 16px; border: 1px dashed var(--border-strong); border-radius: var(--radius-md); }
.library-empty > .material-icons { color: var(--accent); font-size: 2rem; }
.library-empty h3 { font-size: 1rem; }
.library-empty p { max-width: 400px; margin: 12px auto 20px; }
.library-card { margin: 0; padding: 24px 0; border-top: 1px solid var(--border); overflow-wrap: anywhere; }
.library-card__head { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.library-card__head > .material-icons { color: var(--accent); font-size: 1.375rem; }
.library-card__head .grow { min-width: 0; flex-basis: 50%; }
.library-card h3 { margin: 0; font-size: 0.875rem; }
.library-card p { margin: 10px 0; }
.library-card__head p { margin: 4px 0 0; }
.library-card__details { margin-top: 16px; font-size: 0.75rem; }
.library-card__details summary { cursor: pointer; color: var(--text-muted); }
.library-card__actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
.library-card pre { max-height: 180px; overflow: auto; font-size: 0.6875rem; }
.library-next { margin-top: 24px; line-height: 1.7; }
.library-warning { padding: 12px 14px; border-radius: var(--radius-sm); background: var(--warning-soft); color: var(--text-muted); margin: 0 0 20px; }
.library-source { margin-top: 24px; }
.library-source__body { padding: 4px 0 16px 24px; }
.library-source__input { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0 14px; }
.library-source__input input { min-width: 0; flex-basis: 250px; }
.library-source input[type=checkbox] { accent-color: var(--accent); }
@media (max-width: 640px) { .library-source__body { padding-left: 20px; } }
</style>
