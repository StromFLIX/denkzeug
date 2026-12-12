<template>
  <div class="cli-pairing scroll-y">
    <section class="cli-pairing__panel" aria-labelledby="cli-pairing-title">
      <h1 id="cli-pairing-title">Connect Denkzeug CLI</h1>
      <p v-if="result" role="status" class="cli-pairing__lead">
        {{ result === 'approved' ? 'Device approved. Return to your terminal; Pi will open automatically.' : 'Device declined. No credential was issued.' }}
      </p>
      <template v-else-if="details">
        <p class="cli-pairing__lead">Connect <strong class="cli-pairing__device">{{ details.name }}</strong> as <strong>{{ account.user?.display_name || account.user?.username }}</strong>.</p>
        <p class="cli-pairing__warning">Only approve a code from a terminal you control.</p>
        <h2>Requested permissions</h2>
        <ul class="cli-pairing__permissions">
          <li v-for="permission in details.permissions" :key="permission.scope">
            <template v-if="permission.scope === 'cli:connect'">
              <strong>Run agents and sync CLI chats</strong>
              <span>{{ permission.description }} <code>{{ permission.scope }}</code></span>
            </template>
            <label v-else class="cli-pairing__optional">
              <input v-model="allowTools" type="checkbox" :disabled="busy" />
              <span><strong>Use remote tools and Workspace</strong><span>{{ permission.description }} <code>{{ permission.scope }}</code></span></span>
            </label>
          </li>
        </ul>
        <p class="caption dim">Access expires in {{ details.credential_days }} days. Revoke this device any time in Settings → API keys.</p>
        <div class="cli-pairing__actions">
          <button type="button" class="btn btn--outline" :disabled="busy" @click="decide(false)">Decline</button>
          <button type="button" class="btn btn--primary" :disabled="busy" @click="decide(true)">{{ busy ? 'Please wait…' : 'Approve device' }}</button>
        </div>
      </template>
      <form v-else class="cli-pairing__form" @submit.prevent="review">
        <p class="cli-pairing__lead">Enter the code shown in your terminal.</p>
        <label for="cli-code">Device code</label>
        <input id="cli-code" ref="codeField" v-model.trim="code" class="field cli-pairing__code" placeholder="ABCD-EFGH" maxlength="12"
          autocapitalize="characters" spellcheck="false" autocomplete="off" required :disabled="busy" />
        <div class="cli-pairing__actions">
          <button class="btn btn--primary" :disabled="busy || !validCode">{{ busy ? 'Checking…' : 'Review permissions' }}</button>
        </div>
      </form>
      <p v-if="error" role="alert" class="cli-pairing__error">{{ error }}</p>
      <RouterLink v-if="result" class="btn btn--outline" to="/chats">Back to chats</RouterLink>
    </section>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, ref } from 'vue'
import { api } from '../api.js'
import { account } from '../auth-session.js'

const code = ref(''), reviewedCode = ref(''), codeField = ref(null)
const busy = ref(false), error = ref(''), details = ref(null), result = ref(''), allowTools = ref(true)
const validCode = computed(() => /^[A-Z2-9]{8}$/i.test(code.value.replace(/[- ]/g, '')))
onMounted(() => codeField.value?.focus())

async function review () {
  if (busy.value || !validCode.value) return
  const submitted = code.value
  busy.value = true
  error.value = ''
  try {
    details.value = await api.reviewCliDevice(submitted)
    reviewedCode.value = submitted
  } catch (failure) { error.value = failure.message }
  finally { busy.value = false }
}

async function decide (approve) {
  if (busy.value || !details.value) return
  busy.value = true
  error.value = ''
  try {
    const response = await api.decideCliDevice(reviewedCode.value, approve, allowTools.value)
    result.value = response.approved ? 'approved' : 'denied'
    code.value = reviewedCode.value = ''
  } catch (failure) {
    error.value = failure.message
    if (failure.status === 404) {
      details.value = null
      nextTick(() => codeField.value?.focus())
    }
  } finally { busy.value = false }
}
</script>

<style scoped>
.cli-pairing { flex: 1; min-height: 0; padding: clamp(24px, 6vw, 72px) var(--space-4); }
.cli-pairing__panel { max-width: 33rem; margin-inline: auto; }
h1 { margin: 0 0 var(--space-3); font: var(--type-title); }
h2 { margin: var(--space-5) 0 var(--space-2); font: var(--type-label); }
.cli-pairing__lead { margin: 0 0 var(--space-4); line-height: 1.5; }
.cli-pairing__device { overflow-wrap: anywhere; }
.cli-pairing__warning { color: var(--text); margin: 0; }
.cli-pairing__form { display: grid; gap: var(--space-2); }
.cli-pairing__code { width: min(100%, 16rem); min-height: 44px; text-transform: uppercase; font-family: var(--font-mono, monospace); }
.cli-pairing__permissions { list-style: none; padding: 0; margin: 0 0 var(--space-3); border-block: 1px solid var(--border); }
.cli-pairing__permissions li { padding: var(--space-3) 0; }
.cli-pairing__permissions li + li { border-top: 1px solid var(--border); }
.cli-pairing__permissions span { display: block; overflow-wrap: anywhere; }
.cli-pairing__permissions code { white-space: nowrap; }
.cli-pairing__optional { display: flex; align-items: flex-start; gap: var(--space-2); cursor: pointer; }
.cli-pairing__optional input { margin-top: .25rem; accent-color: var(--accent); }
.cli-pairing__actions { display: flex; flex-wrap: wrap; gap: var(--space-2); margin-top: var(--space-3); }
.cli-pairing__actions button { min-height: 44px; }
.cli-pairing__error { margin-top: var(--space-3); color: var(--danger); }
</style>
