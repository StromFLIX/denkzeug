<template>
  <div class="account-settings stack">
    <SettingsPageHeader v-if="!hub" :title="title" :description="subtitle" />
    <p v-if="error" role="alert" class="account-error">{{ error }}</p>
    <div v-if="loadFailed" class="account-load-error"><p class="muted">Account settings could not be loaded. Your saved settings have not changed.</p><button class="btn" :disabled="loading || busy" @click="initialize">Retry loading</button></div>
    <p v-if="notice" role="status" class="account-notice">{{ notice }}</p>
    <section v-if="tab === 'account' && hub" class="account-section account-session">
      <div class="account-identity"><h3>{{ account.user?.display_name || account.user?.username }}</h3>
      <p class="caption muted">@{{ account.user?.username }} · {{ account.user?.role }}</p></div>
      <div class="row account-session-actions">
        <button class="btn" :disabled="busy" @click="signOut()">Sign out</button>
        <button v-if="isNative" class="btn" :disabled="busy" @click="switchWorkspace">Switch workspace</button>
      </div>
    </section>

    <div v-if="loading" role="status">Loading account settings…</div>
    <template v-else-if="loaded && tab === 'account' && !hub">
      <section v-if="subview === 'profile'" id="account-profile" class="account-section">
        <p class="caption muted">{{ !account.user.email ? 'No recovery email (optional)' : account.user.email_verified ? 'Recovery email verified' : 'Recovery email not verified' }}</p>
        <form class="account-form" @submit.prevent="saveProfile">
          <label>Display name<input v-model="displayName" class="field" autocomplete="name" maxlength="100" :disabled="busy" /></label>
          <label>Recovery email (optional)<input v-model="email" class="field" type="email" autocomplete="email" :disabled="busy" /></label>
          <p class="caption muted">Your username and password work without email. Leave this blank to use administrator-issued reset codes instead.</p>
          <template v-if="email !== (account.user.email || '')">
            <p class="caption muted">Confirm your password to add, change or remove this optional address. Email recovery is available only after verification.</p>
            <label>Current password<input v-model="emailPassword" class="field" type="password" required autocomplete="current-password" :disabled="busy" /></label>
          </template>
          <button v-if="account.user.email && !account.user.email_verified && meta.mail_available" type="button" class="btn" :disabled="busy" @click="perform(() => accountApi.requestVerification(), 'Verification link queued. Your account works without verifying email.')">Verify recovery email</button>
          <SettingsSaveBar save-label="Save profile" :dirty="profileDirty" :saving="savingProfile" :disabled="busy" :discard-disabled="busy" :discard="resetProfile" />
        </form>
      </section>
      <section v-if="subview === 'password'" id="account-password" class="account-section">
        <form class="account-form" @submit.prevent="changePassword">
          <label>Current password<input v-model="currentPassword" class="field" type="password" required autocomplete="current-password" :disabled="busy" /></label>
          <label>New password<input v-model="password" class="field" type="password" required minlength="15" autocomplete="new-password" :disabled="busy" /></label>
          <p class="caption muted">Use at least 15 characters and a password you don’t use elsewhere.</p>
          <label>Confirm new password<input v-model="confirmation" class="field" type="password" required autocomplete="new-password" :disabled="busy" /></label>
          <SettingsSaveBar save-label="Change password" :dirty="passwordDirty" :saving="savingPassword" :disabled="busy" :discard-disabled="busy" :discard="resetPassword" />
        </form>
      </section>
      <section v-if="subview === 'sessions'" id="account-sessions" class="account-section">
        <div class="account-section-heading"><h2 class="setting__group-title">Signed-in devices</h2><span class="caption muted">{{ sessions.length }} signed in</span></div>
        <p class="muted caption">Sign out devices you no longer use or recognize. Device names are estimates, not proof of identity.</p>
        <p v-if="!sessions.length" class="muted">No active sessions found.</p>
        <ul class="device-list">
          <li v-for="session in devices" :key="session.id" class="device-row">
            <span class="material-icons device-icon" aria-hidden="true">{{ session.label.icon }}</span>
            <div class="device-content">
              <div class="device-title"><strong>{{ session.label.name }} on {{ session.label.platform }}</strong><span v-if="session.current" class="device-current">This device</span></div>
              <p class="caption muted">{{ relativeActivity(session.last_seen_at, now) }}</p>
              <SettingsDisclosure class="device-details" :title="`Details for ${session.label.name} on ${session.label.platform}`">
                <dl><dt>Signed in</dt><dd>{{ date(session.created_at) }}</dd><dt>Last active</dt><dd>{{ date(session.last_seen_at) }}</dd><dt>Expires</dt><dd>{{ date(session.expires_at) }}</dd><dt>Session type</dt><dd>{{ session.native ? 'Native app' : 'Browser' }}</dd><dt>User agent</dt><dd class="device-agent">{{ session.device || 'Not available' }}</dd></dl>
              </SettingsDisclosure>
            </div>
            <button class="btn device-signout" :disabled="busy" :aria-label="session.current ? 'Sign out this device' : `Sign out ${session.label.name} on ${session.label.platform}`" @click="endSession(session)">Sign out</button>
          </li>
        </ul>
        <div class="row account-device-actions"><button class="btn" :disabled="busy || !otherDevices" @click="signOutOthers">Sign out other devices</button><button class="btn btn--danger" :disabled="busy" @click="signOut(true)">Sign out all devices</button></div>
        <p class="caption muted">Signing out all devices includes this one and closes your private workspace.</p>
      </section>
    </template>
    <template v-else-if="loaded && isAdmin && tab === 'users'">
      <section id="account-users" class="account-section">
        <p class="muted">Administrators manage accounts. Conversations stay private. Recovery codes let their recipient replace a password, expire after 30 minutes and are audited.</p>
        <div v-if="recovery" class="account-notice" role="status"><h3>Password recovery for @{{ recovery.username }}</h3><p>Share this code securely with this person only. It expires {{ date(recovery.expires_at) }} and can be used once.</p><label>Password reset code<input class="field" readonly :value="recovery.code" @focus="$event.target.select()" /></label><button class="btn" @click="perform(() => copyText(recovery.code), 'Reset code copied.')">Copy reset code</button><button v-if="recovery.link" class="btn" @click="perform(() => copyText(recovery.link), 'Reset link copied.')">Copy reset link</button><button class="btn" @click="recovery = null">Hide reset code</button></div>
        <p v-if="!users.length">No accounts found.</p>
        <ul class="account-list"><li v-for="user in users" :key="user.id"><div class="grow"><strong>{{ user.display_name || user.username }}</strong><p class="caption muted">@{{ user.username }} · {{ user.email || 'No recovery email' }} · {{ user.status }}{{ user.id === account.user.id ? ' · You' : '' }}</p></div><label class="account-inline">Role<select class="field" :value="user.role" :disabled="busy" @change="updateUser(user, { role: $event.target.value }, $event)"><option value="member">Member</option><option value="admin">Administrator</option></select></label><button v-if="user.status === 'active'" class="btn" :disabled="busy" @click="createRecovery(user)">Create reset code</button><button class="btn" :disabled="busy" @click="updateUser(user, { status: user.status === 'active' ? 'suspended' : 'active' })">{{ user.status === 'active' ? 'Suspend' : 'Reactivate' }}</button></li></ul>
      </section>
    </template>
    <template v-else-if="loaded && isAdmin && tab === 'invitations'">
      <section id="account-invitations" class="account-section">
        <form class="account-form" @submit.prevent="createInvitation">
          <p class="muted">Create a code, copy it and share it however you like. No email address is required.</p>
          <label>Note (optional)<input v-model="inviteLabel" class="field" maxlength="100" placeholder="For Sam" autocomplete="off" :disabled="busy" /></label>
          <label>Send to email (optional)<input v-model="inviteEmail" class="field" type="email" autocomplete="off" :disabled="busy" /></label>
          <label>Role<select v-model="inviteRole" class="field" :disabled="busy"><option value="member">Member</option><option value="admin">Administrator</option></select></label>
          <label v-if="policy.mail_available && inviteEmail.trim()" class="account-checkbox"><input v-model="sendEmail" type="checkbox" /> Send invitation by email</label>
          <p v-else class="muted caption">Copy and share the invitation code. Email is completely optional.</p>
          <p class="caption muted">Invitations expire after 7 days and can only be used once. {{ policy.registration_mode === 'paused' ? 'Registration is currently paused. Enable invitation-only access in Access policies before inviting.' : '' }}</p>
          <button class="btn btn--primary" :disabled="busy || policy.registration_mode === 'paused'">Create invitation</button>
        </form>
        <div v-if="created" class="account-notice" role="status"><h3>Invitation created</h3><p>Copy it now. The secret code is not shown again after you leave this page.</p><label v-if="created.link">Invitation link<input class="field" readonly :value="created.link" aria-label="Invitation link" @focus="$event.target.select()" /></label><label>Invitation code<input class="field" readonly :value="created.code" aria-label="Invitation code" @focus="$event.target.select()" /></label><button class="btn btn--primary" @click="perform(() => copyText(created.code), 'Invitation code copied.')">Copy code</button><button v-if="created.link" class="btn" @click="copyInvitation">Copy link</button><button class="btn" @click="created = null">Hide secret</button></div>
        <ul class="account-list"><li v-for="invite in invitations" :key="invite.id"><div class="grow"><strong>{{ invite.label || invite.email || `Code-only invitation · ${invite.id.slice(0, 6)}` }}</strong><p class="caption muted">{{ invite.role }} · {{ invite.status || 'pending' }} · Expires {{ date(invite.expires_at) }}</p></div><button v-if="!invite.status || ['pending', 'active'].includes(invite.status)" class="btn" :disabled="busy" @click="perform(async () => { await accountApi.revokeInvitation(invite.id); await load() }, 'Invitation revoked.')">Revoke</button></li></ul>
      </section>
    </template>
    <template v-else-if="loaded && isAdmin && tab === 'access'">
      <section id="account-policy" class="account-section">
        <form class="account-form" @submit.prevent="saveRegistration">
          <label>Registration<select v-model="registrationMode" aria-label="Registration" class="field" :disabled="busy"><option value="invite_only">Invitation only</option><option value="paused">Paused</option></select></label>
          <p class="muted">There is no public sign-up. Invitation only lets invited people join. Paused stops new registrations; existing accounts can still sign in.</p>
          <SettingsSaveBar save-label="Save access policy" :dirty="policyDirty" :saving="savingRegistration" :disabled="busy" :discard-disabled="busy" :discard="resetRegistration" />
        </form>
        <h3>Email delivery</h3><p>{{ policy.mail_available ? 'Configured. Invitations, email verification and password resets are available.' : 'Not configured—and not required. Copy/paste invitation codes and administrator-issued reset codes work without email.' }}</p>
        <AccessSharing />
        <h3>Identity providers</h3><p class="muted">This workspace uses account passwords. External identity providers are not enabled.</p>
      </section>
    </template>
  </div>
</template>
<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute } from 'vue-router'
import { account, isNative } from '../../auth-session.js'
import { accountSubview, describeDevice, relativeActivity, sessionDate } from '../../account-devices.js'
import { accountApi } from '../../account.js'
import { useSettingsDestination } from '../../settings-destination.js'
import { copyText } from '../../clipboard.js'
import AccessSharing from './AccessSharing.vue'
import SettingsPageHeader from './SettingsPageHeader.vue'
import SettingsDisclosure from './SettingsDisclosure.vue'
import SettingsSaveBar from './SettingsSaveBar.vue'
const route = useRoute(), tab = computed(() => route.params.tab || 'account'), isAdmin = computed(() => account.user?.role === 'admin')
const titles = { account: 'Profile & security', users: 'Users', invitations: 'Invitations', access: 'Access policies' }
defineProps({ hub: Boolean })
const destination = useSettingsDestination()
const subview = computed(() => ({ profile: 'profile', password: 'password', devices: 'sessions' })[destination.value] || accountSubview(route.hash))
const title = computed(() => tab.value === 'account' ? { profile: 'Profile', password: 'Password', sessions: 'Devices & sessions' }[subview.value] : titles[tab.value])
const subtitle = computed(() => tab.value !== 'account' ? 'Manage who can join and use this workspace.' : { profile: 'Change your display name and recovery email.', password: 'Change the password you use to sign in.', sessions: 'Review and sign out devices you no longer use or recognize.' }[subview.value])
const now = ref(Date.now()), devices = computed(() => sessions.value.map(session => ({ ...session, label: describeDevice(session) })))
const otherDevices = computed(() => sessions.value.some(session => !session.current))
const meta = ref({}), recovery = ref(null)
const loading = ref(true), loaded = ref(false), loadFailed = ref(false), busy = ref(false), error = ref(''), notice = ref(''), sessions = ref([]), users = ref([]), invitations = ref([]), policy = ref({}), registrationMode = ref('paused')
const displayName = ref(account.user.display_name || ''), email = ref(account.user.email || ''), emailPassword = ref(''), currentPassword = ref(''), password = ref(''), confirmation = ref('')
const inviteEmail = ref(''), inviteLabel = ref(''), inviteRole = ref('member'), sendEmail = ref(false), created = ref(null)
const date = value => sessionDate(value)?.toLocaleString(undefined, { timeZoneName: 'short' }) || 'Unknown'
// Drafts remain in memory when changing account subviews; never persist passwords.
const profileDirty = computed(() => Boolean(account.user && (displayName.value !== (account.user.display_name || '') || email.value !== (account.user.email || '') || emailPassword.value)))
const passwordDirty = computed(() => Boolean(currentPassword.value || password.value || confirmation.value))
const policyDirty = computed(() => tab.value === 'access' && loaded.value && registrationMode.value !== policy.value.registration_mode)
const dirty = computed(() => policyDirty.value || (tab.value === 'account' && (profileDirty.value || passwordDirty.value)))
const savingProfile = ref(false), savingPassword = ref(false), savingRegistration = ref(false)
function confirmDiscard () { return !dirty.value || window.confirm(policyDirty.value ? 'Discard unsaved access policy changes?' : 'Discard unsaved profile or password changes?') }
function resetProfile () {
  displayName.value = account.user?.display_name || ''; email.value = account.user?.email || ''; emailPassword.value = ''
  error.value = notice.value = ''
}
function resetPassword () {
  currentPassword.value = password.value = confirmation.value = ''
  error.value = notice.value = ''
}
function resetRegistration () {
  registrationMode.value = policy.value.registration_mode
  error.value = notice.value = ''
}
function clearDrafts () { resetProfile(); resetPassword() }
function leaveAccount () { return !busy.value && confirmDiscard() }
onBeforeRouteLeave(leaveAccount)
onBeforeRouteUpdate(to => to.params.tab === 'account' && tab.value === 'account' ? true : leaveAccount())
function beforeUnload (event) { if (dirty.value || busy.value) { event.preventDefault(); event.returnValue = '' } }
async function initialize () {
  loading.value = true; loaded.value = loadFailed.value = false; error.value = ''
  try { await load(); loaded.value = true } catch (e) { loadFailed.value = true; error.value = e.message } finally { loading.value = false }
}
async function load () {
  if (tab.value === 'account') {
    const [result, metadata] = await Promise.all([accountApi.sessions(), accountApi.meta()])
    sessions.value = result.sessions; meta.value = metadata
  }
  else if (isAdmin.value && tab.value === 'users') users.value = (await accountApi.users()).users
  else if (isAdmin.value) {
    policy.value = await accountApi.policy(); registrationMode.value = policy.value.registration_mode
    if (tab.value === 'invitations') invitations.value = (await accountApi.invitations()).invitations
  }
}
async function perform (task, success = '') {
  if (busy.value) return
  busy.value = true; error.value = notice.value = ''
  try { const result = await task(); notice.value = success; return result } catch (e) { error.value = e.message } finally { busy.value = false }
}
async function saveProfile () {
  if (busy.value || !profileDirty.value) return
  savingProfile.value = true
  try {
    await perform(async () => {
      const body = { display_name: displayName.value }
      if (email.value !== (account.user.email || '')) Object.assign(body, { email: email.value, current_password: emailPassword.value })
      await accountApi.profile(body)
      resetProfile()
    }, 'Profile saved. Recovery email is optional; verify it to enable email recovery.')
  } finally { savingProfile.value = false }
}
async function changePassword () {
  if (busy.value || !passwordDirty.value) return
  if (password.value !== confirmation.value) { error.value = 'Passwords do not match.'; return }
  savingPassword.value = true
  try {
    await perform(async () => {
      await accountApi.changePassword({ current_password: currentPassword.value, password: password.value })
      resetPassword()
    }, 'Password changed. Sign in again.')
  } finally { savingPassword.value = false }
}
async function saveRegistration () {
  if (busy.value || !policyDirty.value) return
  savingRegistration.value = true
  try {
    await perform(async () => {
      policy.value = await accountApi.savePolicy({ registration_mode: registrationMode.value })
      registrationMode.value = policy.value.registration_mode
    }, 'Access policy saved.')
  } finally { savingRegistration.value = false }
}
function signOut (allDevices = false) {
  if (busy.value || !confirmDiscard()) return
  if (allDevices && !window.confirm('Sign out all devices, including this one? You will need to sign in again.')) return
  return perform(async () => { await accountApi.logout(allDevices); clearDrafts() })
}
function switchWorkspace () {
  if (busy.value || !confirmDiscard()) return
  return perform(async () => { await accountApi.switchServer(''); clearDrafts() })
}
function endSession (session) {
  // Use the existing logout path for this device: cookies, native secret storage
  // and cross-tab private workspace cleanup must retain the same semantics.
  if (session.current) return signOut()
  return perform(async () => { await accountApi.revokeSession(session.id); await load() }, 'Device signed out.')
}
function signOutOthers () {
  if (busy.value || !otherDevices.value || !window.confirm('Sign out all other devices? This device stays signed in.')) return
  return perform(async () => { await accountApi.revokeOtherSessions(); await load() }, 'Other devices signed out. This device is still signed in.')
}
async function updateUser (user, body, event) {
  if (event) event.target.value = user.role
  if (body.role === 'admin' && user.role !== 'admin' && !window.confirm(`Give @${user.username} administrator access? Administrators manage accounts and workspace infrastructure.`)) return
  const result = await perform(async () => { const changed = await accountApi.updateUser(user.id, body); await load(); if (user.id === account.user.id) await accountApi.me(); return changed }, 'Account updated.')
  if (result?.automation_pause_pending) notice.value = 'Account access updated. Automation pause is pending; the backend will retry.'
}
function createRecovery (user) { return perform(async () => { recovery.value = { ...await accountApi.recoveryCode(user.id), username: user.username } }) }
function createInvitation () { if (inviteRole.value === 'admin' && !window.confirm('Create an administrator invitation? Anyone you give this single-use code to can manage accounts and workspace infrastructure.')) return; return perform(async () => { created.value = await accountApi.invite({ label: inviteLabel.value.trim(), ...(inviteEmail.value.trim() ? { email: inviteEmail.value.trim() } : {}), role: inviteRole.value, expires_in_days: 7, send_email: Boolean(policy.value.mail_available && inviteEmail.value.trim() && sendEmail.value) }); inviteEmail.value = inviteLabel.value = ''; await load() }) }
function copyInvitation () { return perform(async () => { await copyText(created.value.link) }, 'Invitation link copied.') }
// A parent may reuse this pane for another administration tab.
watch(tab, () => { clearDrafts(); initialize() })
let activityTimer
onMounted(() => { initialize(); window.addEventListener('beforeunload', beforeUnload); activityTimer = window.setInterval(() => { now.value = Date.now() }, 60000) })
onUnmounted(() => { window.removeEventListener('beforeunload', beforeUnload); window.clearInterval(activityTimer) })
</script>
<style scoped>
.account-settings { max-width: 48rem; gap: 1rem; min-width: 0; }
.account-settings > header p { margin: .375rem 0 0; }
.account-settings .account-session { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .75rem; border-top: 0; padding-top: 0; }
.account-session .account-identity { min-width: 0; overflow-wrap: anywhere; }
.account-session .account-identity h3 { margin: 0; }
.account-session .account-identity p { margin: .25rem 0 0; }
.account-session .account-session-actions { margin-top: 0; }
.account-settings :is(#account-profile, #account-password, #account-sessions) { border-top: 0; padding-top: 0; }
.account-subviews { position: sticky; top: 0; z-index: 1; display: flex; gap: .25rem; border-bottom: 1px solid var(--border); background: var(--surface-app); }
/* Keep hash-linked headings below the account navigation while scrolling. */
.account-settings .account-section { scroll-margin-top: 64px; }
.account-subviews a { display: flex; align-items: center; justify-content: center; min-height: 44px; padding: .5rem 1rem; border-bottom: 2px solid transparent; color: var(--text-muted); text-decoration: none; font-size: .875rem; font-weight: 500; touch-action: manipulation; }
.account-subviews a.is-selected { color: var(--accent); border-bottom-color: var(--accent); }
.account-subviews a:active { background: var(--surface-active); }
.account-subviews a:focus-visible, .device-details summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.account-section-heading { display: flex; align-items: baseline; justify-content: space-between; gap: .75rem; flex-wrap: wrap; }
.account-section-heading h3 { margin-bottom: .5rem; }
.device-list { list-style: none; margin: 1rem 0; padding: 0; }
.device-row { display: grid; grid-template-columns: 2.5rem minmax(0, 1fr) auto; align-items: start; gap: .875rem; padding: 1rem 0; border-bottom: 1px solid var(--border); }
.device-icon { display: grid; place-items: center; width: 2.5rem; height: 2.5rem; border-radius: var(--radius-sm); background: var(--surface-raised); color: var(--text-muted); font-size: 1.375rem; }
.device-content { min-width: 0; }
.device-title { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; font-size: .875rem; overflow-wrap: anywhere; }
.device-current { border-radius: var(--radius-xs); padding: .2rem .5rem; background: var(--success-soft); color: var(--success); font-size: .6875rem; font-weight: 500; white-space: nowrap; }
.device-content p { margin: .375rem 0 0; }
.device-details { font-size: .75rem; }
.device-details summary { cursor: pointer; width: fit-content; min-height: 32px; display: list-item; align-content: center; color: var(--text-muted); touch-action: manipulation; }
.device-details dl { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: .5rem .75rem; margin: .25rem 0 .5rem; }
.device-details dt { color: var(--text-muted); }
.device-details dd { margin: 0; overflow-wrap: anywhere; }
.device-details .device-agent { white-space: pre-wrap; }
.account-device-actions { flex-wrap: wrap; gap: .5rem; }
.account-load-error p { margin-top: 0; }
@media (hover: hover) and (pointer: fine) { .account-subviews a:hover, .device-details summary:hover { color: var(--text); } }
@media (max-width: 600px) {
  .account-subviews a { flex: 1; padding-inline: .5rem; }
  .device-row { grid-template-columns: 2.25rem minmax(0, 1fr); gap: .5rem .75rem; }
  .device-icon { width: 2.25rem; height: 2.25rem; }
  .device-signout { grid-column: 2; justify-self: start; }
  .device-details summary { min-height: 44px; }
  .device-details dl { grid-template-columns: 1fr; gap: .25rem; }
  .device-details dd { margin-bottom: .5rem; }
  .account-device-actions .btn { flex: 1 1 100%; white-space: normal; }
  .account-form .field { font-size: 16px; min-height: 44px; }
}
@media (max-width: 360px) {
  .account-subviews { flex-wrap: wrap; gap: 2px; }
  .account-subviews a { padding-inline: 0; min-inline-size: max-content; }
}
.account-section { border-top: 1px solid var(--border); padding-top: 1.5rem; }
.account-section h3 { font-size: 1rem; margin: 0 0 .75rem; font-weight: 600; }
.account-session-actions { flex-wrap: wrap; margin-top: .75rem; }
.account-section .account-form { max-width: 27rem; margin: 1rem 0 1.5rem; }
.account-section .account-form .btn { justify-self: start; }
.account-list { list-style: none; padding: 0; margin: 1rem 0; }
.account-list li { display: flex; flex-wrap: wrap; align-items: center; gap: .75rem; padding: 1rem 0; border-bottom: 1px solid var(--border); }
.account-list .grow { min-width: min(12rem, 100%); overflow-wrap: anywhere; }
@media (max-width: 420px) { .account-session-actions .btn { flex: 1 1 100%; justify-content: flex-start; white-space: normal; text-align: left; } }
.account-list p { margin: .4rem 0 0; }
.account-inline { display: grid; gap: .3rem; font-size: .75rem; }
.account-inline select { min-height: 44px; font-size: max(16px, .875rem); }
.account-form .account-checkbox { display: flex; align-items: center; }
.account-checkbox input { width: 1rem; }
.account-settings .btn { min-height: 44px; touch-action: manipulation; user-select: none; }
/* Existing generic button hover styles must not stick after a phone tap. */
@media (hover: none) {
  .account-settings .btn:not(:disabled):hover { background: transparent; }
  .account-settings .btn--primary:not(:disabled):hover { background: var(--action-bg); }
  .account-settings .btn:not(:disabled):active { background: var(--surface-active); }
  .account-settings .btn--primary:not(:disabled):active { background: var(--action-hover); }
}
.account-notice label { display: grid; gap: .5rem; margin-bottom: .75rem; }
</style>
