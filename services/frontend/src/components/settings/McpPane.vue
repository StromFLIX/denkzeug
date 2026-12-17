<template>
  <section v-if="destination === 'servers'" id="mcp-servers" class="setting connection-pane" aria-label="MCP connections">
    <SettingsPageHeader title="Servers" description="Connect external services. Agents and chats choose which connected tools they can use.">
      <template #actions><button class="btn btn--primary" :disabled="!state.writable || adding || Boolean(busy)" @click="openForm(null)"><span class="material-icons" aria-hidden="true">add</span>Add server</button></template>
    </SettingsPageHeader>
    <div class="settings-section-heading"><h2 class="setting__group-title">Connections</h2><button class="btn btn--outline btn--sm" :disabled="loading || Boolean(busy)" @click="refresh">{{ loading ? 'Checking…' : 'Refresh' }}</button></div>
    <p v-if="loading" class="caption dim" role="status">Loading server connections…</p>
    <div v-if="loadError" class="connection-error" role="alert">
      <p>{{ loadError }}</p>
      <p v-if="loadedAt" class="caption dim">Showing cached connections. Last check: {{ checkedAt(loadedAt) }}.</p>
      <button class="btn btn--outline" :disabled="loading || Boolean(busy)" @click="load">Retry loading connections</button>
    </div>
    <p v-if="loadedAt && !loadError" class="caption dim">Last connection check: {{ checkedAt(loadedAt) }}</p>
    <p v-if="loadedAt && !state.writable" class="caption dim">Connections are managed by gateway configuration and cannot be changed here.</p>
    <div v-if="capabilityError" class="connection-error" role="alert">
      <p>Sign-in setup capabilities could not be checked: {{ capabilityError }}</p>
      <button class="btn btn--outline" :disabled="loading" @click="loadCapabilities">Retry sign-in setup check</button>
    </div>
    <p v-if="store.mcpAuth.error" class="connection-error" role="alert">{{ store.mcpAuth.error }} Use Sign in again to retry.</p>
    <div v-if="store.mcpAuth.snoozedUntil" class="row integration-snooze" role="status">
      <p class="caption grow">Login reminders on this device are snoozed until {{ new Date(store.mcpAuth.snoozedUntil).toLocaleString() }}. Other devices are unaffected.</p>
      <button class="btn btn--sm btn--outline" @click="actions.resumeMcpLoginReminders()">Resume login reminders</button>
    </div>

    <div v-if="adding" class="integration-add">
      <strong>{{ editing ? `Connection settings · ${editing}` : 'Add a server' }}</strong>
      <DeclaredField
        v-for="field in basicFields"
        :key="field.key"
        v-model="draft[field.key]"
        :field="field"
        :disabled="Boolean(busy) || (Boolean(editing) && field.key === 'name')"
      />
      <SettingsDisclosure :open="advanced" class="integration-details" title="Advanced settings" @toggle="advanced = $event.target.open">
        <label class="integration-field"
          ><span class="caption">Transport</span>
          <select v-model="transport" class="field" aria-label="Transport" :disabled="Boolean(busy)">
            <option value="http">HTTP — connect to a server</option>
            <option value="stdio">stdio — run inside agentgateway</option>
          </select>
        </label>
        <label class="integration-field"
          ><span class="caption">Authentication</span>
          <select
            v-model="authentication"
            class="field"
            aria-label="Authentication"
            :disabled="Boolean(busy)"
          >
            <option value="auto">Automatic</option>
            <option value="token">
              {{ transport === 'http' ? 'Access token / none' : 'Environment credentials / none' }}
            </option>
            <option value="oauth">{{ transport === 'http' ? 'OAuth' : 'CLI OAuth' }}</option>
          </select>
        </label>
        <template v-if="transport === 'http'">
          <section class="integration-details" aria-label="Custom HTTP headers">
            <h3>Custom HTTP headers</h3>
            <p class="caption dim">Sent to this MCP server only. For GitHub, use <code>X-MCP-Toolsets</code> to select tool groups.</p>
            <div v-for="(header, index) in headers" :key="header.id" class="mcp-env-row mcp-header-row">
              <input
                v-model.trim="header.key"
                class="field mono"
                :aria-label="`Header ${index + 1} name`"
                :disabled="header.stored || Boolean(busy)"
                placeholder="X-MCP-Toolsets"
                autocomplete="off"
                spellcheck="false"
              />
              <input
                v-model="header.value"
                class="field mono"
                type="password"
                :aria-label="`Header ${index + 1} value`"
                :disabled="Boolean(busy)"
                :placeholder="header.stored ? 'Stored — leave blank to keep' : 'Header value'"
                autocomplete="new-password"
              />
              <button
                class="btn btn--sm"
                :aria-label="`Remove header ${index + 1}`"
                :disabled="Boolean(busy)"
                @click="headers.splice(index, 1)"
              >Remove</button>
            </div>
            <button class="btn btn--sm btn--outline" :disabled="Boolean(busy) || headers.length >= 32" @click="addHeader">
              Add header
            </button>
            <p v-if="headerError" class="caption field-hint--bad" role="alert">{{ headerError }}</p>
          </section>
          <DeclaredField
            v-if="authentication === 'token' && tokenField"
            v-model="draft.token"
            :field="tokenField"
            :credential="editingCredential"
            :disabled="Boolean(busy)"
          />
          <section v-else class="integration-details">
            <h3>OAuth provider overrides</h3>
            <p class="caption dim">
              Provider settings are detected automatically. Only override these if the provider requires a
              custom client.
            </p>
            <label class="integration-field">
              <span class="caption">OAuth grant</span>
              <select v-model="httpConfig.grant_type" class="field" aria-label="OAuth grant" :disabled="Boolean(busy)">
                <option value="authorization_code">Authorization code — browser sign-in</option>
                <option value="device_code">Device code — enter a code in your browser</option>
                <option value="client_credentials">Client credentials — service account</option>
              </select>
            </label>
            <label v-if="httpConfig.grant_type === 'authorization_code'" class="integration-field">
              <span class="caption">Callback destination</span>
              <select v-model="httpConfig.callback_mode" class="field" aria-label="Callback destination" :disabled="Boolean(busy)">
                <option value="desktop">Desktop app — local callback</option>
                <option value="web">Web — backend callback</option>
              </select>
            </label>
            <label class="integration-field"
              ><span class="caption">OAuth client ID</span
              ><input
                v-model="httpConfig.client_id"
                class="field mono"
                aria-label="OAuth client ID"
                :disabled="Boolean(busy)"
                placeholder="Automatic"
            /></label>
            <label v-if="httpConfig.grant_type === 'authorization_code'" class="integration-field"
              ><span class="caption">Callback URI</span
              ><input
                v-model="httpConfig.redirect_uri"
                class="field mono"
                aria-label="Callback URI"
                :disabled="Boolean(busy) || httpConfig.callback_mode === 'web'"
                :placeholder="httpConfig.callback_mode === 'web' ? (capabilities.http?.web_callback || 'Configure the public HTTPS instance URL') : 'Provider default'"
            /></label>
            <label class="integration-field"
              ><span class="caption">OAuth scopes</span
              ><input
                v-model="httpConfig.scope"
                class="field mono"
                aria-label="OAuth scopes"
                :disabled="Boolean(busy)"
                placeholder="Provider default"
            /></label>
            <label v-if="httpConfig.grant_type === 'authorization_code'" class="integration-field"
              ><span class="caption">Callback response mode</span
              ><select
                v-model="httpConfig.response_mode"
                class="field"
                aria-label="Callback response mode"
                :disabled="Boolean(busy)"
              >
                <option value="">Automatic</option>
                <option value="query">GET redirect</option>
                <option value="form_post">Form POST</option>
              </select></label
            >
            <label class="integration-field">
              <span class="caption">Token endpoint authentication</span>
              <select v-model="httpConfig.token_endpoint_auth_method" class="field" aria-label="Token endpoint authentication" :disabled="Boolean(busy)">
                <option value="none">None — public client</option>
                <option value="client_secret_basic">Client secret — HTTP Basic</option>
                <option value="client_secret_post">Client secret — request body</option>
                <option value="private_key_jwt">Private key JWT</option>
                <option value="client_secret_jwt">Client secret JWT</option>
              </select>
            </label>
            <label v-if="httpConfig.token_endpoint_auth_method.startsWith('client_secret')" class="integration-field">
              <span class="caption">Client secret</span>
              <input v-model="httpConfig.client_secret" type="password" class="field" aria-label="Client secret" autocomplete="new-password" :disabled="Boolean(busy)" :placeholder="storedOAuth.client_secret_configured ? 'Stored — leave blank to keep' : 'Client secret'" />
            </label>
            <template v-if="httpConfig.token_endpoint_auth_method === 'private_key_jwt'">
              <label class="integration-field">
                <span class="caption">Private key (PEM, write-only)</span>
                <textarea v-model="httpConfig.private_key" class="field mono" aria-label="Private key (PEM)" rows="3" autocomplete="off" spellcheck="false" :disabled="Boolean(busy)" :placeholder="storedOAuth.private_key_configured ? 'Stored — leave blank to keep' : 'Paste PEM private key'" />
              </label>
            </template>
            <label v-if="httpConfig.token_endpoint_auth_method.endsWith('_jwt')" class="integration-field">
              <span class="caption">Key ID (optional)</span>
              <input v-model="httpConfig.key_id" class="field mono" aria-label="Key ID" :disabled="Boolean(busy)" />
            </label>
            <label v-if="httpConfig.token_endpoint_auth_method.endsWith('_jwt')" class="integration-field">
              <span class="caption">JWT signing algorithm</span>
              <input v-model="httpConfig.token_endpoint_auth_signing_alg" class="field mono" aria-label="JWT signing algorithm" placeholder="Automatic — match provider and key" :disabled="Boolean(busy)" />
            </label>
            <label class="integration-field">
              <span class="caption">Client registration</span>
              <select v-model="httpConfig.registration_method" class="field" aria-label="Client registration" :disabled="Boolean(busy)">
                <option value="auto">Automatic — use approved client ID first</option>
                <option value="manual">Manual — approved client ID</option>
                <option value="cimd">Client ID Metadata Document — public web client</option>
                <option value="dcr">Dynamic registration — provider compatibility</option>
              </select>
            </label>
            <label class="integration-field">
              <span class="caption">Provider metadata</span>
              <select v-model="httpConfig.metadata_mode" class="field" aria-label="Provider metadata" :disabled="Boolean(busy)">
                <option value="discovery">Discovery</option>
                <option value="manual">Manual endpoints</option>
              </select>
            </label>
            <label class="integration-field">
              <span class="caption">Issuer</span>
              <input v-model="httpConfig.issuer" class="field mono" aria-label="Issuer" placeholder="https://login.example.com" :disabled="Boolean(busy)" />
            </label>
            <template v-if="httpConfig.metadata_mode === 'manual'">
              <label v-for="field in endpointFields.filter(field => field.grant === httpConfig.grant_type || !field.grant)" :key="field.key" class="integration-field">
                <span class="caption">{{ field.label }}</span>
                <input v-model="httpConfig[field.key]" class="field mono" :aria-label="field.label" placeholder="https://login.example.com/…" :disabled="Boolean(busy)" />
              </label>
            </template>
            <label class="integration-field">
              <span class="caption">Resource parameter</span>
              <select v-model="httpConfig.resource_parameter" class="field" aria-label="Resource parameter" :disabled="Boolean(busy)">
                <option value="">Provider default</option>
                <option value="resource">resource</option>
                <option value="audience">audience</option>
                <option value="none">None</option>
              </select>
            </label>
            <label v-if="httpConfig.resource_parameter !== 'none'" class="integration-field">
              <span class="caption">Resource value (optional)</span>
              <input v-model="httpConfig.resource_value" class="field mono" aria-label="Resource value" placeholder="Server URL by default" :disabled="Boolean(busy)" />
            </label>
            <label class="integration-field">
              <span class="caption">Token expiry fallback (seconds, optional)</span>
              <input v-model.number="httpConfig.token_expiry_seconds" type="number" min="1" max="31536000" class="field" aria-label="Token expiry fallback" placeholder="Only if the provider omits expires_in" :disabled="Boolean(busy)" />
            </label>
            <label class="integration-field">
              <span class="caption">Authorization parameters (JSON object)</span>
              <textarea v-model="authorizationParamsText" class="field mono" aria-label="Authorization parameters" rows="2" :disabled="Boolean(busy)" placeholder='{"prompt":"consent"}' />
            </label>
            <p class="caption dim">Supported keys: prompt, login_hint, domain_hint, access_type, audience, organization. Use string values; do not include secrets.</p>
            <p v-if="parsedAuthorizationParams === null" class="caption field-hint--bad" role="alert">Enter a JSON object with supported keys and string values.</p>
            <label class="integration-field">
              <span class="caption">Registration access token (write-only, optional)</span>
              <input v-model="httpConfig.registration_access_token" type="password" class="field" aria-label="Registration access token" autocomplete="new-password" :disabled="Boolean(busy)" placeholder="Leave blank to keep a stored token" />
            </label>
          </section>
        </template>
        <template v-else>
          <label class="integration-field"
            ><span class="caption">Arguments (JSON array)</span
            ><textarea
              v-model="argsText"
              class="field mono"
              aria-label="Arguments"
              rows="3"
              :disabled="Boolean(busy)"
              placeholder='["-y", "trusted-mcp", "mcp"]'
            />
          </label>
          <p v-if="parsedArgs === null" class="caption field-hint--bad" role="alert">
            Enter a JSON array of strings (up to 256 arguments, no NUL characters).
          </p>
          <div class="integration-field">
            <span class="caption">Environment variables</span>
            <div v-for="(variable, index) in environment" :key="variable.id" class="mcp-env-row">
              <input
                v-model="variable.key"
                class="field mono"
                :aria-label="`Variable ${index + 1} name`"
                :disabled="variable.stored || Boolean(busy)"
                placeholder="API_KEY"
              />
              <input
                v-model="variable.value"
                class="field mono"
                type="password"
                :aria-label="`Variable ${index + 1} value`"
                :disabled="Boolean(busy)"
                :placeholder="variable.stored ? 'stored — leave blank to keep' : 'Value (literal)'"
                autocomplete="new-password"
              />
              <button
                class="btn btn--sm"
                :aria-label="`Remove variable ${index + 1}`"
                :disabled="Boolean(busy)"
                @click="environment.splice(index, 1)"
              >
                Remove
              </button>
            </div>
            <button class="btn btn--sm btn--outline" :disabled="Boolean(busy)" @click="addVariable">
              Add variable
            </button>
            <p v-if="environmentError" class="caption field-hint--bad" role="alert">{{ environmentError }}</p>
          </div>
          <template v-if="authentication === 'oauth'">
            <label class="integration-field"
              ><span class="caption">CLI adapter</span
              ><select
                v-model="oauthProvider"
                class="field"
                aria-label="CLI adapter"
                :disabled="Boolean(busy)"
                @change="configureCli"
              >
                <option value="generic">Generic OAuth CLI</option>
                <option v-if="capabilities.workiq || oauthProvider === 'workiq'" value="workiq">WorkIQ CLI</option>
              </select></label
            >
            <template v-if="oauthProvider === 'generic'">
              <label class="integration-field"
                ><span class="caption">Login arguments</span
                ><textarea
                  v-model="loginArgsText"
                  class="field mono"
                  aria-label="Login arguments"
                  rows="2"
                  :disabled="Boolean(busy)"
                />
              </label>
              <label class="integration-field"
                ><span class="caption">Setup commands</span
                ><textarea
                  v-model="setupArgsText"
                  class="field mono"
                  aria-label="Setup commands"
                  rows="2"
                  :disabled="Boolean(busy)"
                />
              </label>
            </template>
            <label v-else-if="!eulaStored" class="integration-field row"
              ><input
                v-model="acceptEula"
                type="checkbox"
                aria-label="Accept WorkIQ EULA"
                :disabled="Boolean(busy)"
              /><span class="caption"
                >I accept the
                <a :href="capabilities.workiq?.eula_url" target="_blank" rel="noopener">WorkIQ CLI EULA</a
                >.</span
              ></label
            >
          </template>
          <p class="caption">
            Only run trusted packages: they share agentgateway's container, network, data and credentials. Use
            environment variables for secrets, not visible arguments.
          </p>
        </template>
      </SettingsDisclosure>
      <p v-if="!editing" class="caption dim">
        If sign-in is required, your browser will open. Account access and tools are shared across this
        instance.
      </p>
      <p v-if="browserUrl && busy" class="caption">
        <a :href="browserUrl" target="_blank" rel="noopener noreferrer">Open sign-in page</a>
        <span class="dim"> if your browser did not open.</span>
      </p>
      <SettingsSaveBar :save-label="error ? 'Try again' : editing ? 'Save connection' : 'Connect'" :save="connect"
        :discard="requestCancel" discard-label="Cancel" allow-pristine :dirty="dirty" :saving="pendingWrite && operation === 'connect'"
        :progress="busy ? stage : ''" :disabled="Boolean(busy) || !valid" :discard-disabled="pendingWrite" :error="error" />
    </div>

    <p v-if="loadedAt && !loadError && !state.servers.length && !savedLogins.length && !loading" class="caption dim">
      No MCP server is configured.
    </p>
    <div v-for="server in state.servers" :key="server.name" class="integration-card">
      <div class="row">
        <span class="material-icons integration-card__icon">hub</span
        ><strong class="grow">{{ server.name }}</strong
        ><span class="chip" :class="connectionStatus(server).tone ? `chip--${connectionStatus(server).tone}` : ''">{{ connectionStatus(server).label }}</span>
        <span class="caption dim">{{ server.tool_count }} tools</span>
        <SettingsActionsMenu :label="`Actions for ${server.name}`">
          <q-item v-close-popup clickable :disable="Boolean(busy)" @click="test(server)"><q-item-section>{{ tests[server.name]?.ok === false ? 'Retry test' : 'Test' }}</q-item-section></q-item>
          <q-item v-if="server.managed" v-close-popup clickable :disable="Boolean(busy) || !state.writable" @click="openForm(server)"><q-item-section>Connection settings</q-item-section></q-item>
          <q-item v-if="server.oauth && server.oauth.status === 'connected'" v-close-popup clickable :disable="Boolean(busy) || Boolean(store.mcpAuth.busyName)" @click="actions.openMcpLogin(server)"><q-item-section>Sign in again</q-item-section></q-item>
          <q-item v-if="server.managed" v-close-popup clickable class="settings-action--danger" :disable="Boolean(busy) || !state.writable" @click="remove(server)"><q-item-section>Remove</q-item-section></q-item>
        </SettingsActionsMenu>
      </div>
      <p v-if="server.url" class="caption dim mono truncate">{{ server.url }}</p>
      <p v-if="server.oauth" class="caption dim">
        {{
          server.oauth.status === 'connected'
            ? 'Signed in'
            : 'Sign-in required'
        }}
      </p>
      <SettingsDisclosure class="integration-details" title="Connection details">
        <p class="caption dim">
          {{ server.transport === 'stdio' ? 'stdio · runs in agentgateway' : 'HTTP' }} ·
          {{ credentialLabel(server.credential || { mode: 'none' }) }}
        </p>
        <p v-if="server.command" class="caption mono">
          {{ server.command }} {{ JSON.stringify(server.args || []) }}
        </p>
        <p v-if="!server.managed" class="caption dim">Managed by gateway configuration</p>
      </SettingsDisclosure>
      <p class="caption dim">Last test: {{ checkedAt(tests[server.name]?.checkedAt) }}</p>
      <p v-if="tests[server.name]" class="caption" :class="{ 'connection-error': !tests[server.name].ok }" :role="tests[server.name].ok ? 'status' : 'alert'">{{ tests[server.name].message }}</p>
      <p v-if="rowErrors[server.name]" class="connection-error" role="alert">{{ rowErrors[server.name] }} Retry Remove below.</p>
      <p v-if="busy === server.name && operation === 'test'" class="caption muted" role="status">Testing {{ server.name }}…</p>
      <button v-if="server.oauth && server.oauth.status !== 'connected'" class="btn btn--outline btn--sm" :disabled="Boolean(busy) || Boolean(store.mcpAuth.busyName)" @click="actions.openMcpLogin(server)">Sign in again</button>
    </div>
    <div v-for="item in savedLogins" :key="item.name" class="integration-card">
      <div class="row">
        <strong class="grow">{{ item.name }}</strong
        ><span class="chip chip--warning">{{
          item.status === 'storage_unavailable' ? 'Needs attention' : 'Sign-in required'
        }}</span>
      </div>
      <p class="caption dim mono truncate">{{ item.url }}</p>
      <p v-if="item.status === 'storage_unavailable'" class="caption">
        Restore the backend credential-key backup.
      </p>
      <p v-if="rowErrors[item.name]" class="connection-error" role="alert">{{ rowErrors[item.name] }} Retry Remove below.</p>
      <div class="row integration-actions">
        <button
          v-if="item.status !== 'storage_unavailable'"
          class="btn btn--sm btn--primary"
          :disabled="Boolean(store.mcpAuth.busyName) || !state.writable"
          @click="actions.openMcpLogin(item)"
        >
          Login</button
        ><span class="grow" /><button class="btn btn--sm btn--danger" :disabled="Boolean(busy) || !state.writable" @click="remove(item)">
          Remove saved connection
        </button>
      </div>
    </div>
  </section>
  <div v-else-if="destination === 'catalog'" id="tool-catalog" class="setting connection-pane">
    <SettingsPageHeader title="Tool catalog" description="Browse tools by server and see what each one does.">
      <template #actions><button class="btn btn--outline" :disabled="catalogLoading" @click="loadCatalog">Refresh</button></template>
    </SettingsPageHeader>
    <input
      v-model="toolQuery"
      class="field"
      type="search"
      placeholder="Search tools…"
      aria-label="Search tool catalog"
    />
    <p v-if="catalogLoading" class="caption dim" role="status">Loading tool catalog…</p>
    <div v-if="store.catalogError" class="connection-error" role="alert">
      <p>{{ store.catalogError }}</p>
      <p v-if="store.catalogLoaded" class="caption dim">Showing cached tools. Last check on this page: {{ checkedAt(catalogAt) }}.</p>
      <button class="btn btn--outline" :disabled="catalogLoading" @click="loadCatalog">Retry tool catalog</button>
    </div>
    <p v-if="store.catalogLoaded && !catalogLoading && !store.catalogError && !toolGroups.length" class="caption dim">
      {{ toolQuery ? 'No matching tools.' : 'No MCP server answered.' }}
    </p>
    <SettingsDisclosure v-for="group in toolGroups" :key="group.name" class="model-catalog" :title="group.name" :meta="`${group.tools.length} tools`" :open="Boolean(toolQuery)">
      <div v-for="tool in group.tools" :key="tool.name" class="line line--stacked line--nested">
        <span class="mono">{{ tool.name }}</span
        ><span class="caption dim">{{ tool.description }}</span>
      </div>
    </SettingsDisclosure>
  </div>
</template>

<script setup>
import SettingsActionsMenu from './SettingsActionsMenu.vue'
import SettingsDisclosure from './SettingsDisclosure.vue'
import SettingsPageHeader from './SettingsPageHeader.vue'
import SettingsSaveBar from './SettingsSaveBar.vue'
import { useSettingsDestination } from '../../settings-destination.js'
const destination = useSettingsDestination()
import { computed, onMounted, onBeforeUnmount, reactive, ref } from 'vue'
import { checkedAt, mcpConnectionState } from '../../connection-state.js'
import { useConnectionDraft } from './connection-draft.js'
import { useConnectionRequests } from './connection-requests.js'
import { useQuasar } from 'quasar'
import DeclaredField from './DeclaredField.vue'
import { credentialLabel, draftIsValid, resetDraft } from './fields'
import { actions, store } from '../../store'
import { api, server as instance } from '../../api'
import { account } from '../../auth-session.js'
import { desktopOAuth, oauthConnection } from '../../mcp-oauth.js'
import { hostedOAuthDraft, hostedOAuthPayload, parseAuthorizationParams } from '../../mcp-oauth-config.js'
const $q = useQuasar()
const state = reactive({ servers: [], fields: [], stdio_fields: [], oauth_connections: {}, writable: false })
const capabilities = reactive({})
const draft = reactive({}),
  tests = reactive({})
const adding = ref(false),
  editing = ref(''),
  advanced = ref(false),
  loading = ref(true),
  busy = ref('')
const loadedAt = ref(0), loadError = ref(''), capabilityError = ref(''), checkFailedAt = ref(0)
const catalogLoading = ref(!store.catalogLoaded), catalogAt = ref(0)
const operation = ref(''), rowErrors = reactive({}), oauthActive = ref(false)
const changedConnections = reactive(new Set())
const pendingWrite = computed(() => Boolean(busy.value) && (operation.value === 'remove' || operation.value === 'connect' && !oauthActive.value))
const error = ref(''),
  stage = ref(''),
  browserUrl = ref(''),
  toolQuery = ref(''),
  transport = ref('http'),
  authentication = ref('auto')
const httpConfig = reactive(hostedOAuthDraft())
const storedOAuth = ref({}), authorizationParamsText = ref('{}')
const parsedAuthorizationParams = computed(() => parseAuthorizationParams(authorizationParamsText.value))
const endpointFields = [
  { key: 'authorization_endpoint', label: 'Authorization endpoint', grant: 'authorization_code' },
  { key: 'token_endpoint', label: 'Token endpoint' },
  { key: 'device_authorization_endpoint', label: 'Device authorization endpoint', grant: 'device_code' },
]
const argsText = ref('[]'),
  environment = ref([]),
  headers = ref([]),
  loginArgsText = ref('[]'),
  setupArgsText = ref('[]'),
  oauthProvider = ref('generic'),
  acceptEula = ref(false),
  eulaStored = ref(false)
let nextVariable = 0,
  controller = null,
  attempt = 0
const context = () => `${instance.url}|${account.user?.id}|${account.sessionId}`
const { capture, invalidate } = useConnectionRequests(context)
const basicFields = computed(() =>
  transport.value === 'stdio' ? state.stdio_fields : state.fields.filter((field) => field.key !== 'token'),
)
const tokenField = computed(() => state.fields.find((field) => field.key === 'token'))
const editingCredential = computed(
  () => state.servers.find((server) => server.name === editing.value)?.credential,
)
function parse(text) {
  try {
    const value = JSON.parse(text)
    return Array.isArray(value) &&
      value.length <= 256 &&
      value.every((v) => typeof v === 'string' && v.length <= 8192 && !v.includes('\u0000'))
      ? value
      : null
  } catch {
    return null
  }
}
const parsedArgs = computed(() => parse(argsText.value))
const parsedSetup = computed(() => {
  try {
    const value = JSON.parse(setupArgsText.value)
    return Array.isArray(value) && value.length <= 4 && value.every((v) => parse(JSON.stringify(v)) !== null)
      ? value
      : null
  } catch {
    return null
  }
})
const environmentError = computed(() => {
  const keys = environment.value.map((v) => v.key)
  if (
    new Set([...keys, 'HOME', 'PATH']).size > 128 ||
    new Set(keys).size !== keys.length ||
    keys.some((key) => !/^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(key))
  )
    return 'Use unique valid environment variable names (at most 128).'
  return environment.value.some((v) => v.value.length > 32768 || v.value.includes('\u0000'))
    ? 'Invalid environment value.'
    : ''
})
const headerError = computed(() => {
  const keys = headers.value.map(header => header.key.toLowerCase())
  if (new Set(keys).size !== keys.length || keys.some(key => !/^[!#$%&'*+.^_`|~0-9a-z-]{1,128}$/.test(key)))
    return 'Enter a valid, unique name for each header.'
  if (keys.includes('authorization')) return 'Set Authorization using the Authentication options instead.'
  if (headers.value.some(({ value }) => value.length > 8192 || /[^ -~]/.test(value) || value !== value.trim()))
    return 'Use printable ASCII values without leading or trailing spaces.'
  return ''
})
const valid = computed(
  () =>
    !loading.value && state.writable && draftIsValid(basicFields.value, draft) &&
    (transport.value !== 'http' || (!headerError.value &&
      (authentication.value === 'token' || parsedAuthorizationParams.value !== null))) &&
    (transport.value !== 'stdio' ||
      (parsedArgs.value !== null &&
        !environmentError.value &&
        (authentication.value !== 'oauth' ||
          (oauthProvider.value === 'workiq'
            ? acceptEula.value || eulaStored.value
            : parse(loginArgsText.value) !== null && parsedSetup.value !== null)))),
)
const savedLogins = computed(() =>
  Object.entries(state.oauth_connections || {})
    .filter(([name]) => !state.servers.some((server) => server.name === name))
    .map(([name, item]) => ({ name, ...item })),
)
const toolGroups = computed(() => {
  const query = toolQuery.value.toLowerCase()
  return (store.catalog.tool_servers || [])
    .map((group) => ({
      ...group,
      tools: (store.catalog.tools || []).filter(
        (tool) =>
          tool.server === group.name &&
          `${tool.name} ${tool.description || ''}`.toLowerCase().includes(query),
      ),
    }))
    .filter((group) => !query || group.tools.length)
})
const { dirty, markClean, discard } = useConnectionDraft(
  () => JSON.stringify([draft, transport.value, authentication.value, httpConfig, authorizationParamsText.value, argsText.value, environment.value, headers.value, loginArgsText.value, setupArgsText.value, oauthProvider.value, acceptEula.value]),
  () => adding.value, options => $q.dialog(options), () => oauthActive.value, () => pendingWrite.value,
)
const connectionStatus = server => (loadError.value || store.catalogError) && !(tests[server.name]?.ok && tests[server.name].checkedAt > checkFailedAt.value)
  ? { label: 'Check failed — cached state', tone: 'warning' }
  : mcpConnectionState(server, tests[server.name], changedConnections.has(server.name) ? null : store.catalog.tool_servers?.find(item => item.name === server.name))
function addVariable() {
  environment.value.push({ id: nextVariable++, key: '', value: '', stored: false })
}
function addHeader() {
  headers.value.push({ id: nextVariable++, key: '', value: '', stored: false })
}
async function loadCapabilities() {
  const current = capture('capabilities')
  try {
    const data = await api.mcpOAuthCapabilities()
    if (current()) { Object.assign(capabilities, data); capabilityError.value = '' }
  } catch (failure) { if (current()) capabilityError.value = failure.message }
}
async function load() {
  const current = capture('load')
  loading.value = true
  try {
    const data = await api.mcpServers()
    if (!current()) return
    Object.assign(state, data)
    loadedAt.value = Date.now()
    loadError.value = ''
  } catch (failure) {
    if (current()) { loadError.value = failure.message; checkFailedAt.value = Date.now() }
  } finally {
    if (current()) loading.value = false
  }
}
async function loadCatalog() {
  catalogLoading.value = true
  try {
    if (await actions.loadCatalog(true)) { catalogAt.value = Date.now(); changedConnections.clear() }
    else if (store.catalogError) checkFailedAt.value = Date.now()
  }
  finally { catalogLoading.value = false }
}
async function refresh() {
  await Promise.all([load(), loadCatalog(), actions.loadMcpAuth()])
}
async function openForm(server) {
  if (busy.value || !await discard()) return
  adding.value = true
  editing.value = server?.name || ''
  transport.value = server?.transport || 'http'
  authentication.value = server?.oauth ? 'oauth' : server?.credential?.mode === 'stored' ? 'token' : 'auto'
  advanced.value = server?.transport === 'stdio' || Boolean(Object.keys(server?.headers || {}).length)
  error.value = stage.value = browserUrl.value = ''
  resetDraft(draft, [...state.fields, ...state.stdio_fields], server || {})
  storedOAuth.value = {
    client_secret_configured: Boolean(server?.oauth?.client_secret_configured),
    private_key_configured: Boolean(server?.oauth?.private_key_configured),
  }
  Object.assign(httpConfig, hostedOAuthDraft(server?.oauth))
  if (!server?.oauth && !desktopOAuth() && capabilities.http?.web_callback) httpConfig.callback_mode = 'web'
  authorizationParamsText.value = JSON.stringify(server?.oauth?.authorization_params || {}, null, 2)
  argsText.value = JSON.stringify(server?.args || [], null, 2)
  environment.value = Object.keys(server?.env || {}).map((key) => ({
    id: nextVariable++,
    key,
    value: '',
    stored: true,
  }))
  headers.value = Object.keys(server?.headers || {}).map(key => ({
    id: nextVariable++, key, value: '', stored: true,
  }))
  oauthProvider.value = server?.oauth?.provider || 'generic'
  loginArgsText.value = JSON.stringify(server?.oauth?.login_args || [])
  setupArgsText.value = JSON.stringify(server?.oauth?.setup_args || [])
  eulaStored.value = server?.oauth?.accept_eula === true
  acceptEula.value = false
  markClean()
}
function configureCli() {
  if (oauthProvider.value === 'workiq' && capabilities.workiq) {
    draft.command = capabilities.workiq.command
    argsText.value = JSON.stringify(capabilities.workiq.args)
    eulaStored.value = false
  }
}
function clearOAuthSecrets() {
  httpConfig.client_secret = httpConfig.private_key = httpConfig.registration_access_token = ''
}
async function requestCancel() {
  if (pendingWrite.value) return
  if (oauthActive.value || await discard()) cancel()
}
function cancel() {
  clearOAuthSecrets()
  resetDraft(draft, [])
  environment.value = []
  headers.value = []
  argsText.value = loginArgsText.value = setupArgsText.value = '[]'
  markClean()
  const name = busy.value
  attempt++
  controller?.cancel()
  controller = null
  oauthActive.value = false
  adding.value = false
  busy.value = ''
  error.value = stage.value = browserUrl.value = ''
  if (name) actions.finishMcpLogin(name)
}
async function connect() {
  if (busy.value || !valid.value) return
  operation.value = 'connect'
  oauthActive.value = false
  const name = draft.name,
    id = ++attempt,
    initial = context()
  busy.value = name
  error.value = browserUrl.value = ''
  stage.value = transport.value === 'stdio' ? 'Saving trusted stdio configuration to agentgateway…' : editing.value ? 'Saving HTTP connection to agentgateway…' : 'Detecting authentication at the endpoint…'
  actions.beginMcpLogin(name)
  try {
    let config
    if (transport.value === 'stdio') {
      config = {
        transport: 'stdio',
        command: draft.command,
        args: parsedArgs.value,
        env: Object.fromEntries(environment.value.map((v) => [v.key, v.stored && !v.value ? null : v.value])),
      }
      if (authentication.value !== 'oauth') {
        const data = await api.saveMcpServer(name, config)
        if (id !== attempt || initial !== context()) return
        Object.assign(state, data)
        config = null
      } else
        config = {
          ...config,
          provider: oauthProvider.value,
          login_args: parse(loginArgsText.value),
          setup_args: parsedSetup.value,
          accept_eula: acceptEula.value || eulaStored.value,
        }
    } else {
      stage.value = editing.value ? 'Saving HTTP connection to agentgateway and checking access…' : 'Detecting authentication at the endpoint…'
      const result = await api.connectMcpServer(name, {
        transport: 'http',
        url: draft.url,
        authentication: authentication.value,
        headers: Object.fromEntries(headers.value.map(({ key, value, stored }) => [key, stored && !value ? null : value])),
        ...(authentication.value === 'token'
          ? { token: draft.token }
          : hostedOAuthPayload(httpConfig, parsedAuthorizationParams.value)),
      })
      if (id === attempt && initial === context()) clearOAuthSecrets()
      config = result.status === 'oauth_required' ? result.config : null
    }
    if (id !== attempt || initial !== context()) return
    if (config) {
      oauthActive.value = true
      controller = oauthConnection({ backend: api, context, onBrowser: url => {
        if (id === attempt && initial === context()) browserUrl.value = url
      } })
      await controller.connect(name, config, (value) => {
        if (id === attempt) stage.value = value
      })
    }
    if (id !== attempt || initial !== context()) return
    invalidate('load'); loading.value = false
    delete tests[name]
    changedConnections.add(name)
    stage.value = 'Connection saved. Refreshing available tools…'
    clearOAuthSecrets()
    resetDraft(draft, [])
    environment.value = []
    headers.value = []
    markClean()
    adding.value = false
    controller = null
    oauthActive.value = false
    $q.notify({ type: 'positive', message: `${name} connected` })
    refresh()
  } catch (failure) {
    if (id === attempt && initial === context()) {
      error.value = failure.message
      if (failure.detail?.code === 'oauth_client_required') {
        authentication.value = 'oauth'
        advanced.value = true
      }
    }
  } finally {
    if (id === attempt) {
      busy.value = ''
      oauthActive.value = false
      actions.finishMcpLogin(name)
    }
  }
}
function remove(server) {
  $q.dialog({
    title: `Remove ${server.name}`,
    message:
      'Its tools and local connection credentials will be removed. Revoke provider consent separately if needed.',
    cancel: true,
  }).onOk(async () => {
    if (loading.value || busy.value || !state.writable) return
    const current = capture('mutation')
    busy.value = server.name
    operation.value = 'remove'
    delete rowErrors[server.name]
    try {
      const data = await api.removeMcpServer(server.name)
      if (!current()) return
      invalidate('load'); loading.value = false
      delete tests[server.name]
      changedConnections.delete(server.name)
      Object.assign(state, data)
      refresh()
    } catch (failure) {
      if (current()) rowErrors[server.name] = failure.message
    } finally {
      busy.value = ''
    }
  })
}
async function test(server) {
  if (busy.value) return
  const current = capture('mutation')
  busy.value = server.name
  operation.value = 'test'
  try {
    const result = await api.testMcpServer(server.name)
    if (current()) tests[server.name] = { ...result, checkedAt: Date.now() }
  } catch (failure) {
    if (current()) tests[server.name] = { ok: false, message: failure.message, checkedAt: Date.now() }
  } finally {
    busy.value = ''
  }
}
onMounted(() => { load(); loadCapabilities(); if (!store.catalogLoaded) loadCatalog() })
onBeforeUnmount(cancel)
</script>
<style scoped>
.connection-pane .row { flex-wrap: wrap; }
.connection-pane .btn { min-height: 44px; max-width: 100%; white-space: normal; }
.connection-pane .integration-card > .row > strong { flex: 1 1 160px; min-width: 0; overflow-wrap: anywhere; }
.connection-pane .integration-head .setting__label { flex-basis: 100%; }
.connection-pane .integration-details summary { min-height: 44px; display: flex; align-items: center; }
.connection-error { color: var(--warning); margin-block: 12px; overflow-wrap: anywhere; }
.connection-secondary { display: flex; flex-wrap: wrap; gap: 8px; margin-inline-start: auto; }
@media (max-width: 480px) {
  .connection-secondary { width: 100%; margin-inline-start: 0; }
  .integration-actions > .btn, .connection-secondary > .btn { flex: 1 1 auto; }
}
.mcp-env-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.mcp-env-row .field {
  flex: 1 1 150px;
  min-width: 0;
}
.mcp-header-row { margin-block: 8px; }
@media (max-width: 480px) {
  .mcp-header-row .field { flex-basis: 100%; }
}
.integration-add > details {
  margin-block: 12px;
}
</style>
