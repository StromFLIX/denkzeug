<template>
  <div class="cli-access">
    <SettingsPageHeader title="CLI access" description="Control how terminals connect to your Denkzeug account.">
      <template v-if="data" #actions><RouterLink class="btn btn--outline" to="/settings/cli#cli-setup">Set up the CLI</RouterLink></template>
    </SettingsPageHeader>
    <p v-if="error" class="field-hint--bad" role="alert">{{ error }}</p>
    <p v-if="loading" class="muted" role="status">Loading CLI settings…</p>
    <button v-else-if="!data" type="button" class="btn" @click="load">Retry</button>
    <template v-if="data">
      <section id="cli-access" aria-labelledby="cli-defaults-title">
        <h2 id="cli-defaults-title">Access &amp; defaults</h2>
        <form @submit.prevent="save">
          <fieldset :disabled="busy || loading">
            <label class="cli-access__row cli-access__gate">
              <span><strong>Allow CLI access</strong><small>Turning this off blocks pairing and disconnects your terminals. It does not revoke their keys.</small></span>
              <input v-model="draft.enabled" class="cli-access__switch" type="checkbox" role="switch" aria-label="Allow CLI access" />
            </label>
            <label class="cli-access__row cli-access__agent">
              <span><strong>Default agent</strong><small>Used for new terminal chats unless you choose an agent. The agent supplies the model, reasoning and tools.</small></span>
              <select v-model="draft.default_agent_id" aria-label="Default agent" class="field">
                <option :value="null">Use workspace default</option>
                <option v-if="draft.default_agent_id && !data.agents.some(agent => agent.id === draft.default_agent_id)" :value="draft.default_agent_id">Unavailable agent (uses account default)</option>
                <option v-for="agent in data.agents" :key="agent.id" :value="agent.id">{{ agent.name }}</option>
              </select>
            </label>
            <label class="cli-access__row">
              <span><strong>Accept browser prompts by default</strong><small>In sessions started from a terminal, let your signed-in account send prompts that can use local files and commands. Listeners are started separately.</small></span>
              <input v-model="draft.browser_prompts" class="cli-access__switch" type="checkbox" role="switch" aria-label="Accept browser prompts by default" />
            </label>
            <label class="cli-access__row">
              <span><strong>Share local tool previews by default</strong><small>Show command and output previews in synced chats. Previews may contain sensitive data.</small></span>
              <input v-model="draft.share_tool_details" class="cli-access__switch" type="checkbox" role="switch" aria-label="Share local tool previews by default" />
            </label>
          </fieldset>
          <p class="caption muted cli-access__note">Defaults apply on the updated CLI when you start or resume a session. Terminal flags can override them.</p>
          <SettingsSaveBar :dirty="dirty" :saving="saving" :disabled="busy && !saving || loading"
            :discard="reset" :discard-disabled="busy || loading" :status="saveStatus" :error="saveError" save-label="Save changes" />
        </form>
      </section>

      <section id="cli-devices" aria-labelledby="cli-devices-title">
        <div class="cli-access__heading">
          <div><h2 id="cli-devices-title">CLI devices <span v-if="data.devices.length" class="cli-access__count">{{ data.devices.length }}</span></h2>
            <p class="muted caption">Paired terminals and API keys with CLI access. Revoked and expired keys stay in the list.</p>
          </div>
          <button type="button" class="btn btn--icon" aria-label="Refresh CLI devices" :disabled="loading || busy" @click="load">
            <span class="material-icons" aria-hidden="true">refresh</span>
          </button>
        </div>
        <p v-if="deviceNotice" class="caption" role="status">{{ deviceNotice }}</p>
        <p v-if="deviceError" class="field-hint--bad" role="alert">{{ deviceError }}</p>
        <div v-if="!data.devices.length" class="cli-access__empty">
          <span class="material-icons" aria-hidden="true">terminal</span>
          <div><strong>No CLI devices yet</strong><p class="muted caption">Install the CLI and pair a terminal to see it here.</p></div>
        </div>
        <table v-else aria-label="CLI devices" class="cli-access__devices" role="table">
          <thead role="rowgroup"><tr role="row"><th scope="col">Device</th><th scope="col">Status</th><th scope="col">Last seen</th><th scope="col">Key expires</th><th scope="col" class="cli-access__actions">Actions</th></tr></thead>
          <tbody role="rowgroup">
            <tr v-for="device in data.devices" :key="device.id" role="row">
              <th scope="row"><strong>{{ device.name.replace(/^CLI · /, '') }}</strong><small>Key created {{ day(device.created_at) }}</small></th>
              <td><span class="cli-access__pill" :class="{ 'cli-access__pill--online': device.status === 'Online' }">{{ device.status }}</span></td>
              <td><span class="cli-access__mobile-label" aria-hidden="true">Last seen</span>{{ device.last_seen_at == null ? 'Never' : moment(device.last_seen_at) }}</td>
              <td><span class="cli-access__mobile-label" aria-hidden="true">Key expires</span>{{ device.expires_at == null ? 'No expiry' : day(device.expires_at) }}</td>
              <td class="cli-access__actions">
                <SettingsActionsMenu :label="`Actions for ${device.name}`">
                  <q-item clickable v-close-popup role="menuitem" :to="{ path: '/settings/api-keys', query: { token: device.id } }"><q-item-section>View key activity</q-item-section></q-item>
                  <q-item v-if="device.status !== 'Revoked' && device.status !== 'Expired'" clickable v-close-popup role="menuitem" :disable="busy || loading" @click="revoke(device)"><q-item-section class="field-hint--bad">Revoke key</q-item-section></q-item>
                </SettingsActionsMenu>
              </td>
            </tr>
          </tbody>
        </table>
      </section>

      <section id="cli-setup" aria-labelledby="cli-setup-title">
        <h2 id="cli-setup-title">Set up the CLI</h2>
        <p class="muted caption">Install on a trusted machine, then run the CLI in the directory you want to work in.</p>
        <q-tabs v-model="setupTab" align="left" active-color="primary" no-caps aria-label="CLI setup options" class="cli-access__tabs">
          <q-tab v-for="tab in tabs" :key="tab.id" :name="tab.id" :label="tab.label" :id="`cli-tab-${tab.id}`" aria-controls="cli-setup-panel" />
        </q-tabs>
        <div id="cli-setup-panel" class="cli-access__setup" role="tabpanel" :aria-labelledby="`cli-tab-${setupTab}`" tabindex="0">
          <h3>{{ setup.title }}</h3>
          <p class="caption muted">{{ setup.description }}</p>
          <div v-if="setup.command" class="cli-access__command">
            <pre><code>{{ setup.command }}</code></pre>
            <button type="button" class="btn btn--icon" :aria-label="`Copy ${setup.label} command`" @click="copyCommand"><span aria-hidden="true" class="material-icons">content_copy</span></button>
          </div>
          <p v-else class="caption muted">This instance has no public URL configured. Ask your administrator to set it before using the hosted installer.</p>
          <p v-if="copyStatus" class="caption" role="status">{{ copyStatus }}</p>
          <p v-if="setupTab === 'key'" class="caption">Create a key with <code>cli:connect</code> for terminal access. Grant individual <code>cli:tools</code> only if needed. <RouterLink to="/settings/api-keys">Manage API keys</RouterLink></p>
          <p v-else-if="setupTab === 'listener'" class="caption">While the listener is running, choose it under <strong>Run on</strong> in a new chat. Browser prompts can use this machine’s local tools.</p>
          <div v-else class="cli-access__pair">
            <RouterLink v-if="data.preferences.enabled" to="/cli/connect" class="btn btn--outline">Enter device code</RouterLink>
            <span v-else class="caption muted">Enable CLI access to pair a terminal.</span>
            <a v-if="data.origin" :href="`${data.origin}/install.${setupTab === 'windows' ? 'ps1' : 'sh'}`" target="_blank" rel="noopener" class="caption">Inspect installer</a>
          </div>
        </div>
      </section>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../../api.js'
import { copyText } from '../../clipboard.js'
import SettingsActionsMenu from './SettingsActionsMenu.vue'
import SettingsPageHeader from './SettingsPageHeader.vue'
import SettingsSaveBar from './SettingsSaveBar.vue'

const data = ref(null), draft = ref(null), loading = ref(false), saving = ref(false), revoking = ref(false)
const error = ref(''), saveError = ref(''), saveStatus = ref(''), deviceError = ref(''), deviceNotice = ref(''), copyStatus = ref('')
const setupTab = ref('unix')
const tabs = [{ id: 'unix', label: 'macOS / Linux' }, { id: 'windows', label: 'Windows' }, { id: 'key', label: 'API key' }, { id: 'listener', label: 'Listener' }]
const dayFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' })
const timeFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })
const day = seconds => dayFormat.format(new Date(seconds * 1000))
const moment = seconds => timeFormat.format(new Date(seconds * 1000))
const busy = computed(() => saving.value || revoking.value)
const dirty = computed(() => draft.value && Object.keys(draft.value).some(key => draft.value[key] !== data.value.preferences[key]))
const setup = computed(() => {
  const origin = data.value?.origin
  return {
    unix: { label: 'macOS / Linux', title: 'Install in your terminal', description: 'Run these commands, then enter the device code printed by Denkzeug.', command: origin && `curl -fsSL ${origin}/install.sh | sh\ndenkzeug` },
    windows: { label: 'Windows', title: 'Install in PowerShell', description: 'No administrator access is required. Enter the device code printed by Denkzeug.', command: origin && `& ([scriptblock]::Create((Invoke-WebRequest -UseBasicParsing ${origin}/install.ps1).Content))\ndenkzeug` },
    key: { label: 'API key', title: 'Sign in with an API key', description: 'Use a scoped key instead of device pairing. The terminal will ask for it without echoing it.', command: `denkzeug login ${origin || 'https://your-instance.example'}\ndenkzeug` },
    listener: { label: 'Listener', title: 'Start terminal chats from the browser', description: 'After pairing, run this in the working directory you want browser-started chats to use.', command: 'denkzeug listen --name my-terminal' }
  }[setupTab.value]
})
watch(setupTab, () => { copyStatus.value = '' })

function reset () {
  draft.value = { ...data.value.preferences }
  saveError.value = saveStatus.value = ''
}

async function load () {
  loading.value = true
  error.value = ''
  const preserveDraft = dirty.value
  try {
    data.value = await api.cliSettings()
    if (!preserveDraft) reset()
  } catch (failure) { error.value = failure.message } finally { loading.value = false }
}

async function save () {
  if (!dirty.value || busy.value || loading.value) return
  saving.value = true
  saveError.value = saveStatus.value = ''
  try {
    data.value.preferences = await api.updateCliSettings(draft.value)
    if (!data.value.preferences.enabled) {
      data.value.devices = data.value.devices.map(device => device.status === 'Online' ? { ...device, status: 'Offline' } : device)
    }
    reset()
    saveStatus.value = 'CLI settings saved.'
  } catch (failure) { saveError.value = failure.message } finally { saving.value = false }
}

async function revoke (device) {
  if (busy.value || loading.value || !window.confirm(`Revoke the key for ${device.name}? This terminal will need a new key to connect again.`)) return
  revoking.value = true
  deviceError.value = deviceNotice.value = ''
  try {
    await api.revokeToken(device.id)
    device.status = 'Revoked'
    deviceNotice.value = `Key revoked for ${device.name}.`
  } catch (failure) { deviceError.value = failure.message } finally { revoking.value = false }
}

async function copyCommand () {
  try {
    await copyText(setup.value.command)
    copyStatus.value = 'Command copied.'
  } catch { copyStatus.value = 'Could not copy. Select and copy the command instead.' }
}

onMounted(load)
</script>

<style scoped>
.cli-access { max-width: 62rem; }
.cli-access section { margin-top: 2rem; }
h2, h3 { margin: 0; font-weight: 650; line-height: 1.3; }
h2 { font-size: 1.125rem; }
h3 { font-size: 1rem; }
p { margin: .4rem 0; }
fieldset { margin: .7rem 0 0; border: 0; padding: 0; min-width: 0; }
.cli-access__row { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 1rem; padding: .95rem 0; border-bottom: 1px solid var(--border); }
.cli-access__row strong, .cli-access__devices strong { font-size: .9rem; font-weight: 650; }
.cli-access__row small, .cli-access__devices small { display: block; color: var(--text-muted); line-height: 1.45; margin-top: .2rem; }
.cli-access__gate { border-top: 1px solid var(--border); }
.cli-access__row select { max-width: 17rem; min-width: 0; min-height: 44px; }
.cli-access__switch { appearance: none; width: 2.65rem; height: 1.55rem; border-radius: 2rem; border: 1px solid var(--text-muted); background: var(--surface-panel); cursor: pointer; margin: .55rem .1rem; position: relative; }
.cli-access__switch::before { content: ''; position: absolute; inset: -.6rem -.15rem; }
.cli-access__switch::after { content: ''; position: absolute; top: .24rem; left: .24rem; width: .94rem; height: .94rem; border-radius: 50%; background: var(--text-muted); }
.cli-access__switch:checked { background: var(--accent); border-color: var(--accent); }
.cli-access__switch:checked::after { left: 1.39rem; background: var(--surface-panel); }
.cli-access__switch:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
.cli-access__switch:disabled { cursor: wait; opacity: .6; }
.cli-access__note { margin: .7rem 0; }
.cli-access__heading { display: flex; justify-content: space-between; align-items: start; gap: .75rem; }
.cli-access__count { font-size: .75rem; font-variant-numeric: tabular-nums; color: var(--text-muted); margin-left: .25rem; }
.cli-access__empty { display: flex; align-items: center; gap: .85rem; margin-top: .75rem; padding: 1rem; border: 1px solid var(--border); border-radius: var(--radius-md); }
.cli-access__empty > .material-icons { color: var(--text-muted); }
.cli-access__devices { margin-top: .65rem; width: 100%; border-collapse: collapse; text-align: left; font-size: .825rem; font-variant-numeric: tabular-nums; }
.cli-access__devices thead th { text-align: left; color: var(--text-muted); font-weight: 550; background: var(--surface-hover); }
.cli-access__devices th, .cli-access__devices td { padding: .58rem .7rem; border-bottom: 1px solid var(--border); overflow-wrap: anywhere; }
.cli-access__devices th[scope=row] { width: 32%; text-align: left; font-weight: normal; }
.cli-access__pill { display: inline-flex; align-items: center; gap: .3rem; background: var(--surface-hover); padding: .2rem .55rem; border-radius: 2rem; color: var(--text-muted); }
.cli-access__pill--online { color: var(--text); }
.cli-access__pill--online::before { content: ''; width: .4rem; height: .4rem; border-radius: 50%; background: var(--accent); }
.cli-access__devices .cli-access__actions { text-align: right; }
.cli-access__mobile-label { display: none; }
.cli-access__tabs { margin-top: .85rem; border-bottom: 1px solid var(--border); }
.cli-access__setup { padding-top: .85rem; }
.cli-access__command { display: flex; align-items: start; gap: .5rem; margin: .8rem 0; padding: .45rem; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-hover); }
.cli-access__command pre { flex: 1; min-width: 0; margin: 0; padding: .5rem; white-space: pre-wrap; overflow-wrap: anywhere; user-select: text; }
.cli-access__pair { display: flex; flex-wrap: wrap; align-items: center; gap: .8rem; min-height: 44px; }
.cli-access__pair .btn, .cli-access__heading .btn, .cli-access__command .btn { min-height: 44px; }
@media (max-width: 700px) {
  .cli-access__agent { grid-template-columns: minmax(0, 1fr); gap: .55rem; }
  .cli-access__agent select { width: 100%; max-width: none; font-size: 16px; }
  .cli-access__devices, .cli-access__devices tbody { display: block; }
  .cli-access__devices thead { position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden; }
  .cli-access__devices tr { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: start; column-gap: .55rem; padding: .65rem 0; border-top: 1px solid var(--border); }
  .cli-access__devices th[scope=row], .cli-access__devices td { padding: .25rem 0; width: auto; border: 0; }
  .cli-access__devices td:nth-child(2) { grid-row: 2; grid-column: 1; }
  .cli-access__devices td:nth-child(3), .cli-access__devices td:nth-child(4) { grid-column: 1 / -1; display: grid; grid-template-columns: 6rem minmax(0, 1fr); gap: .5rem; }
  .cli-access__devices td.cli-access__actions { grid-row: 1; grid-column: 2; }
  .cli-access__mobile-label { display: inline; color: var(--text-muted); }
  .cli-access__tabs :deep(.q-tabs__content) { display: grid; grid-template-columns: minmax(0, 1.2fr) repeat(3, minmax(0, 1fr)); }
  .cli-access__tabs :deep(.q-tab) { min-height: 44px; min-width: 0; padding-inline: 0; }
  .cli-access__tabs :deep(.q-tab:first-child) { white-space: normal; }
  .cli-access__tabs :deep(.q-tab__label) { font-size: clamp(.66rem, 3.4vw, .8rem); line-height: 1.2; text-align: center; }
}
</style>
