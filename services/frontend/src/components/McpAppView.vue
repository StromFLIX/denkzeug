<template>
  <section ref="root" class="mcp-app" :aria-label="title">
    <!-- The same dialog/iframe stays mounted inline and in the browser top layer. -->
    <dialog ref="surface" class="mcp-app__surface" :role="fullscreen ? 'dialog' : 'presentation'" :aria-modal="fullscreen ? 'true' : undefined" :aria-label="fullscreen ? title : undefined" @cancel.prevent="exitFullscreen" @close="closedFullscreen">
    <header class="mcp-app__title caption">
      <span>{{ title }}</span>
      <button v-if="!fullscreen" ref="expandButton" class="btn btn--icon btn--sm mcp-app__display" :aria-label="`Expand ${title}`" title="Expand app" @click="enterFullscreen">
        <span class="material-icons" aria-hidden="true">open_in_full</span>
      </button>
      <button v-else class="btn btn--icon mcp-app__display" aria-label="Close fullscreen app" title="Close fullscreen" autofocus @click="exitFullscreen">
        <span class="material-icons" aria-hidden="true">close</span>
      </button>
    </header>
    <div class="mcp-app__viewport" tabindex="0" :aria-label="`${title} app area`">
      <div v-if="!visible" class="mcp-app__notice caption dim">Interactive result loads when visible.</div>
      <p v-else-if="loading" class="mcp-app__notice mcp-app__loading caption" role="status">Loading {{ title }}…</p>
      <div v-if="failure" class="mcp-app__notice">
        <p class="caption" role="status">{{ failure }}</p>
        <button class="btn btn--sm btn--outline" @click="restart">Reload interface</button>
      </div>
      <iframe v-if="document && visible && !failure" ref="frame" class="mcp-app__frame" :title="title" :style="{ height: `${height}px` }" sandbox="allow-scripts allow-same-origin" referrerpolicy="no-referrer" />
    </div>
    <p v-if="pendingLink" class="mcp-app__notice caption"><a :href="pendingLink" target="_blank" rel="noopener noreferrer" @click="pendingLink = ''">Open {{ linkHost }} in a new tab</a></p>
    <section v-if="handoff" class="mcp-app__handoff" aria-label="Start an agent chat">
      <h3>New chat with {{ handoff.agentName }}</h3>
      <p class="caption dim">Review the app-provided prompt. Starting sends it to the agent with its saved tools and projects.</p>
      <label class="caption">Prompt<textarea v-model="handoff.text" rows="6" maxlength="32000" :disabled="startingChat" /></label>
      <div class="mcp-app__handoff-actions">
        <button class="btn btn--primary" :disabled="startingChat || !handoff.text.trim() || handoff.uncertain" @click="startHandoff">{{ startingChat ? 'Starting…' : 'Start chat' }}</button>
        <button class="btn btn--outline" :disabled="startingChat" @click="handoff = null">Dismiss</button>
      </div>
    </section>
    <p v-if="actionNotice" class="mcp-app__notice caption" role="status">{{ actionNotice }}</p>
    <details class="mcp-app__fallback" :open="Boolean(failure)">
      <summary class="caption">Original result</summary>
      <MarkdownBody v-if="fallbackText.trim()" :text="fallbackText" />
      <pre v-else-if="fallback">{{ fallback }}</pre>
      <p v-else class="caption dim">{{ failure ? 'The original result is in the conversation.' : 'Original result available when the app loads.' }}</p>
    </details>
    </dialog>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, request, isNative } from '../api'
import { belongsToAgent } from '../agent-config'
import { delivery } from '../delivery'
import { connectApp } from '../mcp-apps'
import { currentTokens } from '../preferences'
import { chatLocation } from '../router'
import { actions } from '../store'
import { chatCacheScope } from '../chat-cache'
import MarkdownBody from './MarkdownBody.vue'

const props = defineProps({
  app: { type: Object, default: null },
  instance: { type: Object, default: null },
  chatId: { type: String, default: '' },
  workflowId: { type: String, default: '' },
  sandboxUrl: { type: String, default: '' },
  fallbackText: { type: String, default: '' }
})
const route = useRoute()
const router = useRouter()
const root = ref(null), frame = ref(null), document = ref(null), visible = ref(false)
const surface = ref(null), expandButton = ref(null), fullscreen = ref(false)
let previousOverflow = null
const loading = ref(false), failure = ref(''), height = ref(320), pendingLink = ref(''), actionNotice = ref('')
const startingChat = ref(false), handoff = ref(null)
const title = computed(() => props.app?.title || props.instance?.title || 'Interactive result')
const fallback = computed(() => {
  const result = document.value?.result
  if (!result) return ''
  const text = result.content?.filter(p => p.type === 'text').map(p => p.text).join('\n\n') || ''
  return [text, result.structuredContent ? JSON.stringify(result.structuredContent, null, 2) : ''].filter(Boolean).join('\n\n')
})
const linkHost = computed(() => { try { return new URL(pendingLink.value).hostname } catch { return '' } })
const hostContext = () => ({
  theme: window.getComputedStyle(window.document.documentElement).colorScheme === 'dark' ? 'dark' : 'light',
  displayMode: fullscreen.value ? 'fullscreen' : 'inline', availableDisplayModes: ['inline', 'fullscreen'],
  platform: isNative ? (globalThis.denkzeugDesktop || globalThis.nautionetteDesktop ? 'desktop' : 'mobile') : 'web',
  locale: navigator.language, timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  containerDimensions: fullscreen.value ? { height: Math.max(100, window.innerHeight - 100), width: window.innerWidth } : { maxHeight: 1400 },
  styles: { variables: {
    '--color-background-primary': currentTokens.value['surface-app'],
    '--color-background-secondary': currentTokens.value['surface-panel'],
    '--color-text-primary': currentTokens.value.text,
    '--color-text-secondary': currentTokens.value['text-muted'],
    '--color-border-primary': currentTokens.value.border,
    '--color-text-info': currentTokens.value.accent,
    '--color-text-success': currentTokens.value.success,
    '--color-text-warning': currentTokens.value.warning,
    '--color-text-danger': currentTokens.value.danger
  } }
})
let bridge, observer, controller, generation = 0, destroyed = false
function updateDisplayContext () { bridge?.setContext(hostContext()) }
async function enterFullscreen () {
  if (fullscreen.value || !surface.value?.showModal) return
  // Native top-layer modal avoids both transformed-ancestor clipping and moving
  // the iframe between parents (which would destroy the app's local state).
  surface.value.showModal()
  previousOverflow = window.document.body.style.overflow
  window.document.body.style.overflow = 'hidden'
  fullscreen.value = true
  await nextTick()
  surface.value?.querySelector('[aria-label="Close fullscreen app"]')?.focus()
  updateDisplayContext()
}
function closedFullscreen () {
  if (surface.value?.open) return
  const wasFullscreen = fullscreen.value
  fullscreen.value = false
  if (previousOverflow !== null) {
    window.document.body.style.overflow = previousOverflow
    previousOverflow = null
  }
  if (wasFullscreen && !destroyed) {
    updateDisplayContext()
    nextTick(() => expandButton.value?.focus({ preventScroll: true }))
  }
}
function exitFullscreen () { surface.value?.close(); closedFullscreen() }
async function startHandoff () {
  const intent = handoff.value
  if (!intent || startingChat.value || intent.uncertain || !intent.text.trim()) return
  const scope = chatCacheScope(), mine = generation
  startingChat.value = true
  actionNotice.value = ''
  try {
    // Never replay an uncertain create. A failed enqueue may reuse the known chat.
    if (!intent.created) {
      intent.uncertain = true
      intent.created = await api.createChat({ agent_id: intent.agentId, ...(intent.title ? { title: intent.title } : {}) })
      intent.uncertain = false
    }
    if (destroyed || mine !== generation || scope !== chatCacheScope()) return
    const created = intent.created
    if (created.agent_id !== intent.agentId) throw new Error('The saved agent changed. No prompt was sent.')
    actions.addChat(created, scope)
    if (!intent.enqueued) {
      delivery.enqueue(created.id, intent.text.trim(), created.project_ids || [], [])
      intent.enqueued = true
    }
    await router.push(chatLocation(created.id, belongsToAgent(created, route.query?.agent) ? route.query.agent : null))
    handoff.value = null
  } catch (err) {
    if (mine === generation && !destroyed && scope === chatCacheScope()) {
      actionNotice.value = intent.uncertain
        ? 'Chat creation could not be confirmed. Check Chats before trying again; the prompt was not resent.'
        : (err.message || 'Could not start chat. Your prompt is retained.')
    }
  } finally { startingChat.value = false }
}
async function close () { const previous = bridge; bridge = null; await previous?.close() }
async function load () {
  exitFullscreen()
  const mine = ++generation
  controller?.abort()
  controller = new AbortController()
  await close()
  if (!visible.value || destroyed) return
  loading.value = true; failure.value = ''; pendingLink.value = ''; actionNotice.value = ''; handoff.value = null
  try {
    const signal = controller.signal
    const data = props.app || await request(props.workflowId
      ? `/api/runs/${encodeURIComponent(props.workflowId)}/app`
      : `/api/chats/${encodeURIComponent(props.chatId)}/apps/${encodeURIComponent(props.instance.id)}`, { signal })
    if (mine !== generation || destroyed) return
    document.value = data
    const config = props.sandboxUrl ? { sandbox_url: props.sandboxUrl } : await request('/api/mcp-apps/runtime', { signal })
    if (mine !== generation || destroyed) return
    if (!config.sandbox_url) throw new Error('Interactive apps need a configured sandbox origin. See Settings → Apps. The original result is unchanged.')
    await nextTick()
    if (mine !== generation || !frame.value || destroyed) return
    const sendMessage = props.app
      ? async intent => {
        if (mine === generation && !destroyed) {
          actionNotice.value = `Sample preview: "${intent.title || 'New chat'}" starts a live chat when opened from a workflow result.`
        }
        return {}
      }
      : data?.source === 'workflow'
        ? async intent => {
          if (mine !== generation || destroyed || startingChat.value || handoff.value) return { isError: true }
          const scope = chatCacheScope()
          try {
            if (!intent.agentId) throw new Error('Choose a saved agent in the app before starting a chat.')
            const agent = await api.agent(intent.agentId)
            if (mine !== generation || destroyed || scope !== chatCacheScope() || handoff.value) return { isError: true }
            handoff.value = { ...intent, agentName: agent.name || 'Selected agent', uncertain: false, enqueued: false, created: null }
            // An iframe message is not proof of a human gesture. No mutation
            // occurs until Start chat is clicked in this trusted host panel.
            nextTick(() => root.value?.querySelector('.mcp-app__handoff')?.scrollIntoView({ block: 'nearest' }))
            return { pending: true }
          } catch (err) {
            if (mine === generation && !destroyed) actionNotice.value = err.message || 'The selected agent is unavailable.'
            return { isError: true }
          }
        }
        : undefined
    const connection = await connectApp(frame.value, data, config.sandbox_url, {
      context: hostContext(),
      exitFullscreen,
      resize: value => { if (mine === generation) height.value = value },
      ready: () => { if (mine === generation) loading.value = false },
      error: text => { if (mine === generation) { loading.value = false; failure.value = text } },
      openLink: url => {
        if (mine !== generation) return
        if (!navigator.userActivation?.isActive || !window.open(url, '_blank', 'noopener,noreferrer')) pendingLink.value = url
      },
      sendMessage
    })
    if (mine !== generation || destroyed) await connection.close()
    else bridge = connection
  } catch (error) {
    if (mine !== generation || error.name === 'AbortError' || destroyed) return
    loading.value = false; failure.value = error.message || 'The interface could not load. The original result is unchanged.'
  }
}
function restart () { document.value = null; load() }
// Compare stable identities individually: live chat snapshots replace descriptor
// objects without changing the saved app instance or its mounted local state.
watch([() => props.app, () => props.instance?.id, () => props.chatId, () => props.workflowId, () => props.sandboxUrl], load)
// Preferences apply color-scheme in a post-flush watcher. Wait for that DOM
// update so new palette tokens are never paired with the previous light/dark mode.
watch(currentTokens, async () => { await nextTick(); bridge?.setContext(hostContext()) }, { deep: true })
onMounted(() => {
  window.addEventListener('resize', updateDisplayContext)
  if (!window.IntersectionObserver) { visible.value = true; load(); return }
  observer = new IntersectionObserver(entries => {
    if (visible.value || destroyed || !entries.some(entry => entry.isIntersecting)) return
    // Lazy-start once, not once per viewport entry. Keep the iframe and its
    // local state alive while this message remains mounted in the chat.
    visible.value = true
    observer.disconnect()
    load()
  }, { rootMargin: '0px' })
  observer.observe(root.value)
})
onBeforeUnmount(() => { destroyed = true; exitFullscreen(); window.removeEventListener('resize', updateDisplayContext); ++generation; observer?.disconnect(); controller?.abort(); close() })
</script>

<style scoped>
.mcp-app { min-width: 0; margin: 10px 0; border: 1px solid var(--border); border-radius: var(--radius-sm); overflow: hidden; background: var(--surface-app); }
/* Reserve the same space before loading and after every app size notification.
   App content scrolls here instead of moving the surrounding conversation. */
.mcp-app__viewport { position: relative; height: 420px; max-height: 60svh; overflow: auto; }
.mcp-app__viewport:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
.mcp-app__surface { position: static; display: block; width: auto; max-width: none; max-height: none; margin: 0; padding: 0; border: 0; color: var(--text); background: var(--surface-app); }
.mcp-app__surface:modal { position: fixed; inset: 0; display: flex; flex-direction: column; width: 100dvw; height: 100dvh; max-width: 100dvw; max-height: 100dvh; padding: env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left); box-sizing: border-box; }
.mcp-app__surface::backdrop { background: var(--surface-app); }
.mcp-app__surface:modal .mcp-app__viewport { flex: 1; min-height: 100px; height: auto; max-height: none; }
.mcp-app__surface:modal .mcp-app__frame { height: 100% !important; max-height: none; }
.mcp-app__surface:modal .mcp-app__handoff, .mcp-app__surface:modal .mcp-app__fallback[open] { max-height: 35dvh; overflow: auto; flex-shrink: 0; }
.mcp-app__title { display: flex; align-items: center; justify-content: space-between; gap: 12px; min-height: 44px; padding: 2px 6px 2px 14px; border-bottom: 1px solid var(--border); color: var(--text-muted); flex-shrink: 0; }
.mcp-app__title > span { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.mcp-app__display { flex: none; min-width: 44px; min-height: 44px; }
.mcp-app__display:focus-visible { outline: 2px solid var(--accent); outline-offset: -3px; }
.mcp-app__display .material-icons { font-size: 18px; }
.mcp-app__loading { position: absolute; inset: 0 0 auto; background: var(--surface-app); z-index: 1; }
.mcp-app__frame { display: block; border: 0; width: 100%; max-height: 1400px; background: var(--surface-app); color-scheme: inherit; }
.mcp-app__notice { padding: 10px 14px; margin: 0; }
.mcp-app__handoff { border-top: 1px solid var(--border); padding: 16px; }
.mcp-app__handoff h3 { font-size: 1rem; margin: 0 0 8px; }
.mcp-app__handoff label { display: grid; gap: 6px; }
.mcp-app__handoff textarea { width: 100%; padding: 10px; font: inherit; color: var(--text); background: var(--surface-input); border: 1px solid var(--border); border-radius: var(--radius-sm); resize: vertical; }
.mcp-app__handoff-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
.mcp-app__notice p { margin: 0 0 8px; }
.mcp-app__notice a { color: var(--accent); overflow-wrap: anywhere; }
.mcp-app__fallback { border-top: 1px solid var(--border); padding: 8px 14px; }
.mcp-app__fallback summary { cursor: pointer; color: var(--text-muted); }
.mcp-app__fallback pre { white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; max-height: 420px; overflow: auto; }
</style>
