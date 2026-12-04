<template>
  <div class="setting">
    <p class="caption dim">
      Sign in with {{ oauthLabel }}. Credentials are stored and refreshed on the gateway.
    </p>
    <div v-if="session" role="status" aria-live="polite" class="oauth-session">
      <div v-if="session.device">
        <p>
          Enter this one-time code: <strong class="mono">{{ session.device.user_code }}</strong>
        </p>
        <a
          class="btn btn--sm btn--primary"
          :href="session.device.verification_uri"
          target="_blank"
          rel="noopener noreferrer"
        >
          Open {{ providerName }} to authorize
        </a>
        <p v-if="session.device.expires_in" class="caption dim">
          Waiting for authorization. Expires in {{ Math.ceil(session.device.expires_in / 60) }} minutes.
        </p>
      </div>
      <div v-if="session.auth">
        <a
          class="btn btn--sm btn--primary"
          :href="session.auth.url"
          target="_blank"
          rel="noopener noreferrer"
        >
          Open {{ providerName }} sign-in
        </a>
        <p v-if="session.auth.instructions" class="caption dim">{{ session.auth.instructions }}</p>
      </div>
      <div v-if="session.prompt" class="oauth-prompt">
        <p class="caption">{{ session.prompt.message }}</p>
        <div v-if="session.prompt.type === 'select' && session.prompt.options?.length" class="row integration-actions">
          <button
            v-for="opt in session.prompt.options"
            :key="opt.id"
            class="btn btn--sm btn--outline"
            :disabled="submitting"
            @click="submitInput(opt.id)"
          >
            {{ opt.label }}
          </button>
        </div>
        <div v-else class="row integration-actions">
          <input
            v-model="promptValue"
            :type="session.prompt.type === 'secret' ? 'password' : 'text'"
            class="input grow"
            :placeholder="session.prompt.placeholder || 'Paste redirect URL or authorization code'"
            :disabled="submitting"
            @keyup.enter="submitInput(promptValue)"
          />
          <button
            class="btn btn--sm btn--primary"
            :disabled="submitting || !promptValue.trim()"
            @click="submitInput(promptValue)"
          >
            {{ submitting ? 'Submitting…' : 'Continue' }}
          </button>
        </div>
      </div>
      <p v-if="session.progress" class="caption dim">{{ session.progress }}</p>
    </div>
    <p v-if="error" class="caption integration-warning" role="alert">{{ error }}</p>
    <div class="row integration-actions">
      <button v-if="!session" class="btn btn--sm btn--primary" :disabled="disabled || working" @click="start">
        {{ working ? 'Starting sign-in…' : `Sign in with ${oauthLabel}` }}
      </button>
      <button v-if="session" class="btn btn--sm" :disabled="cancelling" @click="cancel">
        {{ cancelling ? 'Cancelling…' : 'Cancel sign-in' }}
      </button>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref } from 'vue'
import { api } from '../../api'

const props = defineProps({
  provider: { type: String, required: true },
  providerName: { type: String, required: true },
  oauth: { type: Object, required: true },
  disabled: Boolean,
})
const emit = defineEmits(['busy', 'connected'])

const oauthLabel = computed(() => props.oauth?.name || props.providerName)
const session = ref(null)
const error = ref('')
const working = ref(false)
const submitting = ref(false)
const cancelling = ref(false)
const promptValue = ref('')
let timer
let revision = 0

function setBusy (value) {
  working.value = value
  emit('busy', value)
}

function schedulePoll (ms = 2000) {
  clearTimeout(timer)
  timer = setTimeout(poll, ms)
}

async function start () {
  if (working.value || props.disabled) return
  const current = ++revision
  error.value = ''
  promptValue.value = ''
  setBusy(true)
  try {
    const result = await api.startProviderOAuth(props.provider, {
      prefer_device_code: true,
      instance: props.provider,
    })
    if (current !== revision) {
      if (result?.id) api.cancelProviderOAuth(props.provider, result.id).catch(() => {})
      return
    }
    session.value = result
    if (result.status === 'complete') {
      finish()
    } else if (result.status === 'failed') {
      error.value = result.error || 'OAuth sign-in failed.'
      session.value = null
      setBusy(false)
    } else {
      schedulePoll((result.device?.interval || 2) * 1000)
    }
  } catch (failure) {
    if (current === revision) {
      error.value = failure.message
      setBusy(false)
    }
  }
}

async function poll () {
  if (!session.value?.id) return
  const current = revision
  try {
    const result = await api.pollProviderOAuth(props.provider, session.value.id)
    if (current !== revision) return
    session.value = result
    if (result.status === 'complete') {
      finish()
      return
    }
    if (result.status === 'failed') {
      error.value = result.error || 'OAuth sign-in failed.'
      session.value = null
      setBusy(false)
      return
    }
    schedulePoll((result.device?.interval || 2) * 1000)
  } catch (failure) {
    if (current === revision) {
      error.value = failure.message
      session.value = null
      setBusy(false)
    }
  }
}

async function submitInput (value) {
  const trimmed = String(value || '').trim()
  if (!trimmed || !session.value?.id || submitting.value) return
  submitting.value = true
  error.value = ''
  try {
    const result = await api.submitProviderOAuthInput(props.provider, session.value.id, trimmed)
    promptValue.value = ''
    session.value = result
    schedulePoll(1000)
  } catch (failure) {
    error.value = failure.message
  } finally {
    submitting.value = false
  }
}

function finish () {
  clearTimeout(timer)
  session.value = null
  setBusy(false)
  emit('connected', props.providerName)
}

async function cancel () {
  clearTimeout(timer)
  revision++
  const id = session.value?.id
  session.value = null
  error.value = ''
  cancelling.value = true
  try {
    if (id) await api.cancelProviderOAuth(props.provider, id)
  } catch {
    /* ignore cancel errors */
  } finally {
    cancelling.value = false
    setBusy(false)
  }
}

onBeforeUnmount(() => {
  clearTimeout(timer)
  if (session.value?.id) {
    api.cancelProviderOAuth(props.provider, session.value.id).catch(() => {})
  }
})

defineExpose({ start })
</script>

<style scoped>
.oauth-session { display: flex; flex-direction: column; gap: 10px; margin-block: 8px; }
.oauth-prompt { display: flex; flex-direction: column; gap: 8px; }
</style>
