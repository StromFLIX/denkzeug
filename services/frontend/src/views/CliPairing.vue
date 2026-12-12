<template>
  <div ref="scrollArea" class="cli-pairing scroll-y">
    <section class="cli-pairing__panel" aria-labelledby="cli-pairing-title">
      <header class="cli-pairing__header">
        <BrandMark />
        <h1 id="cli-pairing-title" ref="heading" tabindex="-1">{{ title }}</h1>
        <p v-if="result === 'approved'" role="status">Device approved. Return to your terminal; Pi will open automatically.</p>
        <p v-else-if="result" role="status">Device declined. No credential was issued.</p>
        <p v-else-if="details">Signed in as <strong>@{{ account.user?.username }}</strong></p>
        <p v-else>Enter the one-time code shown in your terminal.</p>
      </header>

      <template v-if="result">
        <RouterLink class="btn btn--outline cli-pairing__exit" to="/chats">Back to chats</RouterLink>
      </template>
      <template v-else-if="details">
        <div class="cli-pairing__card">
          <div class="cli-pairing__device">
            <span class="material-icons cli-pairing__device-icon" aria-hidden="true">terminal</span>
            <div><strong>{{ details.name }}</strong><p>CLI device</p></div>
          </div>
          <div class="cli-pairing__body">
            <h2>Requested permissions</h2>
            <div class="cli-pairing__required">
              <h3>Run agents and sync chats</h3>
              <span class="cli-pairing__badge">Required</span>
              <p>Use models and agents you can access.<br />Sync chats started on this device.</p>
            </div>
            <CliToolPermissions :key="reviewVersion" v-model="selection" :tools="tools" :disabled="busy || needsReview"
              :unavailable="Boolean(details.remote_tools_unavailable) || !Array.isArray(details.tools)" @retry="review(true)" />
          </div>
          <div class="cli-pairing__footer">
            <p v-if="error" ref="errorField" class="cli-pairing__error" role="alert" tabindex="-1">{{ error }}</p>
            <div class="cli-pairing__actions">
              <button type="button" class="btn btn--outline" :disabled="busy" @click="decide(false)">Cancel</button>
              <button v-if="needsReview" type="button" class="btn btn--primary consent-action" :disabled="busy" @click="review(true)">
                {{ busy ? 'Checking…' : 'Review tools again' }}
              </button>
              <button v-else type="button" class="btn btn--primary consent-action" :disabled="busy" @click="decide(true)">
                {{ busy ? 'Please wait…' : 'Authorize device' }}
              </button>
            </div>
          </div>
        </div>
        <p class="cli-pairing__fine">Access expires in {{ details.credential_days }} days.<br />Revoke anytime in <RouterLink to="/settings/api-keys">Settings → API keys</RouterLink>.</p>
      </template>
      <template v-else>
        <form class="cli-pairing__card cli-pairing__body" @submit.prevent="review()">
          <label for="cli-code" class="cli-pairing__label">Device code</label>
          <div class="device-code" :class="{ 'device-code--editing': editing }">
            <input id="cli-code" ref="codeField" :value="code" class="device-code__input"
              type="text" autocapitalize="characters" autocorrect="off" spellcheck="false" autocomplete="off" required
              :aria-describedby="`cli-code-warning cli-code-expiry${codeError ? ' cli-code-error' : ''}`" :aria-invalid="codeError || undefined"
              :readonly="busy" @input="updateCode" @focus="editing = true" @blur="editing = false" @select="trackCaret" @keyup="trackCaret" @click="trackCaret" />
            <div class="device-code__slots" aria-hidden="true">
              <template v-for="(length, group) in [4, 4]" :key="group">
                <span v-if="group" class="device-code__dash">–</span>
                <span v-for="n in length" :key="n" class="device-code__slot"
                  :class="{ 'device-code__slot--active': editing && Math.min(caret, 7) === group * 4 + n - 1 }">
                  {{ code[group * 4 + n - 1] }}
                </span>
              </template>
            </div>
          </div>
          <p v-if="error" id="cli-code-error" ref="errorField" class="cli-pairing__error" role="alert" tabindex="-1">{{ error }}</p>
          <button type="submit" class="btn btn--primary consent-action cli-pairing__continue" :disabled="busy || !validCode">
            {{ busy ? 'Checking…' : 'Continue' }}
          </button>
          <p id="cli-code-warning" class="cli-pairing__warning">
            <span class="material-icons" aria-hidden="true">gpp_maybe</span>
            <span>Only enter a code from a terminal you control.<br />Never use a code someone sent you.</span>
          </p>
        </form>
        <p id="cli-code-expiry" class="cli-pairing__fine">Codes expire after 10 minutes.</p>
      </template>
    </section>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, ref } from 'vue'
import { api } from '../api.js'
import { account } from '../auth-session.js'
import BrandMark from '../components/BrandMark.vue'
import CliToolPermissions from '../components/CliToolPermissions.vue'

const scrollArea = ref(null), heading = ref(null), codeField = ref(null), errorField = ref(null)
const code = ref(''), reviewedCode = ref(''), caret = ref(0), editing = ref(false)
const busy = ref(false), error = ref(''), codeError = ref(false), details = ref(null), result = ref('')
const selection = ref(new Set()), needsReview = ref(false), reviewVersion = ref(0)
const validCode = computed(() => /^[A-Z2-9]{8}$/.test(code.value))
const tools = computed(() => Array.isArray(details.value?.tools) ? details.value.tools : [])
const title = computed(() => {
  if (result.value) return result.value === 'approved' ? 'Device authorized' : 'Authorization cancelled'
  return details.value ? 'Authorize Denkzeug CLI' : 'Activate your device'
})
onMounted(() => codeField.value?.focus())

const cleanCode = value => value.replace(/[^a-z2-9]/gi, '').toUpperCase().slice(0, 8)
function updateCode ({ target }) {
  const position = cleanCode(target.value.slice(0, target.selectionStart ?? target.value.length)).length
  code.value = cleanCode(target.value)
  if (target.value !== code.value) {
    target.value = code.value
    target.setSelectionRange(position, position)
  }
  caret.value = position
  error.value = ''
  codeError.value = false
}
function trackCaret ({ target }) { caret.value = target.selectionStart ?? code.value.length }

async function focusStep () {
  await nextTick()
  scrollArea.value?.scrollTo(0, 0)
  heading.value?.focus()
}

async function review (refresh = false) {
  if (busy.value || !validCode.value) return
  const submitted = `${code.value.slice(0, 4)}-${code.value.slice(4)}`
  busy.value = true
  error.value = ''
  codeError.value = false
  try {
    details.value = await api.reviewCliDevice(submitted)
    selection.value = new Set(tools.value.map(tool => tool.name).filter(name => !refresh || selection.value.has(name)))
    needsReview.value = false
    reviewVersion.value++
    reviewedCode.value = submitted
    await focusStep()
  } catch (failure) {
    error.value = failure.message
    codeError.value = failure.status === 404
    if (codeError.value) details.value = null
  } finally { busy.value = false }
  if (error.value) {
    await nextTick()
    if (codeError.value) { codeField.value?.focus(); codeField.value?.select() }
    else errorField.value?.focus()
  }
}

async function decide (approve) {
  if (busy.value || !details.value || (approve && needsReview.value)) return
  busy.value = true
  error.value = ''
  try {
    const response = await api.decideCliDevice(reviewedCode.value, approve, approve ? [...selection.value].sort() : [])
    result.value = response.approved ? 'approved' : 'denied'
    code.value = reviewedCode.value = ''
    details.value = null
    await focusStep()
  } catch (failure) {
    error.value = failure.message
    if (failure.status === 404) {
      details.value = null
      codeError.value = true
    } else if (failure.detail?.code === 'device_tools_changed') needsReview.value = true
  } finally { busy.value = false }
  if (error.value) {
    await nextTick()
    if (codeError.value) { codeField.value?.focus(); codeField.value?.select() }
    else errorField.value?.focus()
  }
}
</script>

<style scoped>
.cli-pairing { flex: 1; min-height: 0; padding: clamp(24px, 4vw, 42px) max(16px, env(safe-area-inset-right)) max(24px, env(safe-area-inset-bottom)) max(16px, env(safe-area-inset-left)); }
.cli-pairing__panel { width: min(100%, 23rem); margin-inline: auto; font-size: .76rem; line-height: 1.4; }
.cli-pairing__header { text-align: center; margin: 0 0 1.2rem; overflow-wrap: anywhere; }
.cli-pairing__header .brand-mark { width: 32px; height: 32px; margin: 0 auto .65rem; }
h1 { margin: 0; font: var(--type-title); font-size: 1.27rem; }
h1:focus { outline: none; }
.cli-pairing__header p { color: var(--text-muted); margin: .35rem 0 0; }
.cli-pairing__header strong { color: var(--text); font-weight: 600; }
.cli-pairing__card { background: var(--surface-panel); border: 1px solid var(--border); border-radius: .7rem; }
.cli-pairing__device { display: flex; align-items: center; gap: .65rem; padding: .95rem 1.05rem; border-bottom: 1px solid var(--border); overflow-wrap: anywhere; }
.cli-pairing__device > div { min-width: 0; }
.cli-pairing__device strong { font-size: .85rem; }
.cli-pairing__device p, .cli-pairing__required p { color: var(--text-muted); font-size: .72rem; margin: .1rem 0 0; }
.cli-pairing__device-icon { background: var(--accent-soft); color: var(--accent-hover); border-radius: .48rem; width: 2.15rem; height: 2.15rem; display: grid; place-items: center; flex: none; }
.cli-pairing__body, .cli-pairing__footer { padding: .75rem 1.05rem; }
.cli-pairing__required { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: start; column-gap: .5rem; margin: .55rem 0 .65rem; }
.cli-pairing__required p { grid-column: 1 / -1; }
h2, h3 { margin: 0; font: inherit; font-weight: 650; }
h2 { font-size: .9rem; }
.cli-pairing__badge { border-radius: 100px; background: var(--surface-raised); color: var(--text-muted); padding: .13rem .5rem; font-size: .64rem; font-weight: 650; }
.cli-pairing__footer { border-top: 1px solid var(--border); }
.cli-pairing__label { display: inline-block; font-weight: 650; margin-bottom: .45rem; }
.device-code { position: relative; }
.device-code__slots { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)) auto repeat(4, minmax(0, 1fr)); gap: clamp(3px, 1vw, 8px); align-items: center; pointer-events: none; }
.device-code__slot { display: grid; place-items: center; border: 1px solid var(--border); border-radius: .4rem; background: var(--surface-raised); min-height: 46px; font: 650 1.1rem/1 var(--font-mono); }
.device-code__slot--active { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); background: var(--accent-soft); }
.device-code__dash { color: var(--text-muted); text-align: center; }
.device-code__input { position: absolute; inset: 0; width: 100%; padding: 0; border: 0; color: transparent; background: transparent; caret-color: transparent; font: 650 1.1rem/1 var(--font-mono); text-align: center; }
.device-code__input::selection { color: transparent; background: transparent; }
.device-code__input:focus { outline: none; }
.device-code__input:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; border-radius: .4rem; }
.device-code__input[aria-invalid='true'] + .device-code__slots .device-code__slot { border-color: var(--danger); }
.cli-pairing__warning { display: flex; gap: .45rem; align-items: flex-start; padding-top: .75rem; border-top: 1px solid var(--border); margin: .9rem 0 0; color: var(--text-muted); font-size: .76rem; }
.cli-pairing__warning .material-icons { font-size: 1rem; }
.cli-pairing__actions { display: flex; flex-wrap: wrap; gap: .45rem; }
.cli-pairing__actions > .btn, .cli-pairing__continue { min-height: 44px; font-size: .8rem; font-weight: 600; }
.cli-pairing__actions .consent-action { flex: 1 1 9rem; }
.cli-pairing__continue { width: 100%; margin-top: .9rem; }
.consent-action { --action-bg: var(--accent-hover); --action-hover: var(--accent-press); --action-text: var(--surface-app); }
.cli-pairing__fine { text-align: center; color: var(--text-muted); font-size: .76rem; line-height: 1.55; margin: .6rem 0 0; }
.cli-pairing__fine a { text-decoration: underline; text-underline-offset: .15em; }
.cli-pairing__error { color: var(--danger); margin: .65rem 0; overflow-wrap: anywhere; }
.cli-pairing__exit { display: flex; width: fit-content; margin-inline: auto; }
@media (max-width: 480px) {
  .cli-pairing__body, .cli-pairing__footer, .cli-pairing__device { padding-inline: .85rem; }
}
</style>
