<template>
  <div class="welcome scroll-y" data-skin-part="welcome">
    <button class="btn btn--icon welcome__back" aria-label="Back to chats" @click="backTo(chatLocation())">
      <span class="material-icons" aria-hidden="true">arrow_back</span>
    </button>
    <div class="welcome__inner">
      <div class="welcome__intro">
        <div class="welcome__wordmark"><BrandMark class="welcome__mark" /><span>{{ brand.name }}</span></div>
        <h1 class="welcome__title">What should happen next?</h1>
        <p class="welcome__lead">A little more room for what’s on your mind.</p>
        <div v-if="quickAgents.length" class="welcome__agents" role="group" aria-label="Quick switch agent">
          <button v-for="agent in quickAgents" :key="agent.id" type="button" class="welcome__agent"
            :aria-label="agent.name" :aria-pressed="config.agent_id === agent.id"
            :disabled="!store.catalogLoaded || busy"
            @click="pickQuickAgent(agent.id)">
            <AgentAvatar :agent="agent" class="welcome__agent-avatar" />
            <q-tooltip anchor="bottom middle" self="top middle" :offset="[0, 8]">{{ agent.name }}</q-tooltip>
          </button>
        </div>
      </div>
      <div class="welcome__composer">
        <Composer v-if="!account.ready || account.user?.role === 'admin' || !store.catalogLoaded || store.catalog.agents?.length" ref="composer" v-model="text" v-model:attachments="attachments" :agent-id="config.agent_id" :agent-name="config.agent_name || ''" :agent-customized="Boolean(config.agent_customized)" :system-prompt="config.system_prompt || ''"
          :agent-set="config.agent_set" :model="config.model" :reasoning-effort="config.reasoning_effort" :tools="config.tools" :project-ids="config.project_ids" :packages="config.packages || []"
          variant="welcome" :busy="busy" :configuration-ready="Boolean(account.user) && store.catalogLoaded" placeholder="Ask, build, or automate…"
          @update:agent-id="chooseAgent" @update:agent-set="override('agent_set', $event)" @select-model="selectModel"
          @update:reasoning-effort="override('reasoning_effort', $event)" @update:tools="override('tools', $event)" @update:project-ids="override('project_ids', $event)"
          @update:packages="override('packages', $event)"
          @send="$emit('start', { text, configuration: config, attachments })" />

        <div v-else class="notice" role="status">Your account is ready. Ask an administrator to share an agent with you to start chatting. Your conversations will stay private. <button class="btn" @click="actions.loadCatalog(true)">Refresh access</button></div>
        <nav class="welcome__paths" aria-label="Ways to work">
          <RouterLink v-if="account.user?.role === 'admin'" to="/settings/creative-apps"><i class="welcome__tile welcome__tile--create" aria-hidden="true" /><span>Create<small>Code, slides, drawings</small></span></RouterLink>
          <RouterLink v-if="account.user?.role === 'admin' || store.workflows.length" to="/workflows"><i class="welcome__tile welcome__tile--process" aria-hidden="true" /><span>Process<small>Repeatable workflows</small></span></RouterLink>
        </nav>
        <p v-if="draftError" class="caption" role="alert">{{ draftError }}</p>
        <p v-if="account.user && !store.catalogLoaded && store.catalogError" class="caption" role="alert">{{ store.catalogError }} <button class="btn btn--sm" @click="actions.loadCatalog(true)">Retry defaults</button></p>

        <div v-if="store.ready && store.system.model_key_present === false" class="welcome__warn" role="status">
          <span class="material-icons" aria-hidden="true">info_outline</span>
          <span class="grow">Connect a model to start chatting.</span>
          <button class="btn btn--sm btn--outline" @click="actions.openSettings('agents')">Connect model<span class="material-icons" aria-hidden="true">arrow_outward</span></button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { backTo, chatLocation } from '../router'
import Composer from './Composer.vue'
import BrandMark from './BrandMark.vue'
import AgentAvatar from './AgentAvatar.vue'
import { brand } from '../brand'
import { actions, chatSettings, store } from '../store'
import { preferences } from '../preferences'
import { account } from '../auth-session.js'
import { agentConfig, copyConfig, defaultChatConfig, resolveAgentConfig } from '../agent-config'
import { topAgents } from '../agent-ranking'
import { reusableChatSettings } from '../new-chat-settings'
import { chatCacheScope } from '../chat-cache'
import { useChatDraft } from '../chat-drafts'

defineProps({ busy: { type: Boolean, default: false } })
defineEmits(['start'])
const draftKey = ref(account.user ? 'local:welcome' : '')
const { text, attachments, error: draftError } = useChatDraft(draftKey)
// Capture history once per new-chat draft, so saving an override cannot feed back
// into its own source. With no history (or in defaults mode), follow async defaults.
const scope = ref(chatCacheScope())
const remembered = ref(account.user ? chatSettings.load(scope.value) : null)
watch(() => account.user?.id, id => {
  if (!id) return
  const nextScope = chatCacheScope()
  // Carry over anything typed during the startup auth check into the signed-in draft.
  const pendingText = text.value
  const pendingAttachments = attachments.value.map(item => ({ ...item }))
  scope.value = nextScope
  remembered.value = chatSettings.load(nextScope)
  if (draftKey.value !== 'local:welcome') {
    draftKey.value = 'local:welcome'
    if (pendingText || pendingAttachments.length) {
      text.value = pendingText
      attachments.value = pendingAttachments
    }
  }
})
const route = useRoute(), router = useRouter()
const composer = ref(null)
async function focusWelcome () {
  // /chats itself is the list on mobile: never focus its hidden composer.
  if (route.query.welcome !== '1' || (account.ready && !account.user)) return
  await nextTick()
  composer.value?.focus()
}
onMounted(focusWelcome)
watch(() => [route.query.welcome, account.ready, account.user], focusWelcome)
const selectedAgent = ref(typeof route.query.agent === 'string' ? route.query.agent : undefined)
const overrides = ref({})
const customized = ref(false)
watch(() => route.query.agent, id => {
  if (typeof id === 'string' && id) { selectedAgent.value = id; overrides.value = {}; customized.value = false }
})
const source = computed(() => {
  if (selectedAgent.value !== undefined) return agentConfig(store.catalog, selectedAgent.value)
  if (preferences.newChatSettings === 'last' && remembered.value) {
    const saved = store.catalogLoaded ? reusableChatSettings(store.catalog, remembered.value) : copyConfig(remembered.value)
    return { ...saved, agent_name: agentConfig(store.catalog, saved.agent_id)?.agent_name ?? null }
  }
  return defaultChatConfig(store.catalog)
})
const hasExplicitDefault = computed(() => Boolean(
  selectedAgent.value !== undefined
  || (preferences.newChatSettings === 'last' && remembered.value)
  || store.catalog.default_agent_id
))
const lastSource = ref(defaultChatConfig(store.catalog))
watch(source, value => { if (value) lastSource.value = copyConfig(value) }, { immediate: true, deep: true })
const availableAgents = computed(() => store.catalog.agents?.length ? store.catalog.agents : store.agentNavigation.agents)
const topQuickAgents = computed(() => topAgents(availableAgents.value, {
  limit: 5,
  order: preferences.agentOrder,
  usage: store.agentUsage7d
}))
const effectiveSource = computed(() => {
  const base = source.value || lastSource.value
  if (hasExplicitDefault.value || base.agent_id || !store.catalogLoaded || !topQuickAgents.value.length) return base
  return agentConfig(store.catalog, topQuickAgents.value[0].id) || base
})
const config = computed(() => ({ ...resolveAgentConfig(overrides.value, effectiveSource.value),
  agent_customized: customized.value || Boolean(effectiveSource.value.agent_customized) }))
watch([config, () => store.catalogLoaded], () => {
  // Remember deliberate choices, including unsent drafts, but never loading placeholders.
  if (account.user && store.catalogLoaded && scope.value === chatCacheScope() && (selectedAgent.value !== undefined || Object.keys(overrides.value).length)) {
    chatSettings.remember(config.value, scope.value)
  }
}, { deep: true })
const quickAgents = computed(() => topAgents(availableAgents.value, {
  limit: 5,
  order: preferences.agentOrder,
  usage: store.agentUsage7d,
  activeId: config.value.agent_id
}))
function chooseAgent (id) {
  selectedAgent.value = id; overrides.value = {}; customized.value = false
  if (route.query.agent && route.query.agent !== id) router.replace(chatLocation('', null))
}
function pickQuickAgent (id) {
  chooseAgent(id)
  nextTick(() => composer.value?.focus())
}
function selectModel ({ model, reasoning_effort = model === config.value.model ? config.value.reasoning_effort : null }) {
  if (model === config.value.model && reasoning_effort === config.value.reasoning_effort) return
  overrides.value = { ...overrides.value, model, reasoning_effort }
  customized.value = true
}
function override (key, value) {
  if (JSON.stringify(value) === JSON.stringify(config.value[key])) return
  overrides.value = { ...overrides.value, [key]: value }
  customized.value = true
}
</script>

<style scoped>
.welcome { position: relative; isolation: isolate; flex: 1; display: flex; justify-content: center; padding: clamp(48px, 10vh, 110px) 40px 40px; background: var(--surface-app); }
.welcome::before { content: ''; position: absolute; z-index: -1; inset: 0; pointer-events: none; background-image: linear-gradient(var(--border) 1px, transparent 1px), linear-gradient(90deg, var(--border) 1px, transparent 1px); background-size: 28px 28px; opacity: .35; mask-image: radial-gradient(ellipse at 50% 0, #000, transparent 72%); }
.welcome__back { display: none; }
.welcome__inner { width: 100%; max-width: 760px; min-width: 0; }
.welcome__intro { text-align: center; margin-bottom: 32px; }
.welcome__wordmark { display: flex; justify-content: center; align-items: center; gap: 14px; margin-bottom: 36px; }
.welcome__wordmark > span { font-size: clamp(1.7rem, 3.2vw, 2.5rem); font-weight: 600; letter-spacing: -.075em; line-height: 1.2; }
.welcome__mark { width: 44px; height: 44px; }
.welcome__title { margin: 0; font-size: clamp(1.3rem, 2vw, 1.75rem); font-weight: 500; line-height: 1.25; letter-spacing: -.05em; }
.welcome__lead { margin: 14px 0 0; color: var(--text-muted); font-family: 'Source Serif', Georgia, serif; font-size: 1.125rem; line-height: 1.5; }
.welcome__agents {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 10px;
  margin-top: 22px;
  max-width: 100%;
}
.welcome__agent {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  padding: 3px;
  border: 2px solid transparent;
  border-radius: calc(var(--radius-sm) + 5px);
  background: transparent;
  cursor: pointer;
  touch-action: manipulation;
  user-select: none;
  -webkit-user-select: none;
  -webkit-touch-callout: none;
  --agent-avatar-size: 40px;
  opacity: 0.72;
  transition: transform 140ms cubic-bezier(0.23, 1, 0.32, 1), opacity 160ms ease-out, border-color 160ms ease-out, background 160ms ease-out, box-shadow 160ms ease-out;
}
.welcome__agent:active:not(:disabled) {
  transform: scale(0.95);
}
.welcome__agent:disabled {
  cursor: default;
}
.welcome__agent[aria-pressed="true"] {
  opacity: 1;
  border-color: var(--accent);
  background: var(--accent-soft);
  box-shadow: 0 0 0 3px var(--accent-soft);
}
.welcome__agent:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
@media (hover: hover) and (pointer: fine) {
  .welcome__agent:hover:not(:disabled) {
    opacity: 1;
    background: var(--surface-hover);
  }
  .welcome__agent[aria-pressed="true"]:hover:not(:disabled) {
    background: var(--accent-soft);
  }
}
@media (prefers-reduced-motion: reduce) {
  .welcome__agent { transition: opacity 140ms ease, border-color 140ms ease, background 140ms ease; }
  .welcome__agent:active:not(:disabled) { transform: none; }
}
.welcome__paths { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; margin-top: 24px; }
.welcome__paths a { display: flex; align-items: flex-start; gap: 9px; min-width: 0; min-height: 44px; padding: 8px 0; color: var(--text); text-decoration: none; font-size: .75rem; }
.welcome__paths small { display: block; color: var(--text-muted); font-size: .625rem; margin-top: 3px; }
.welcome__tile { display: block; flex: none; width: 9px; height: 9px; margin-top: 5px; border-radius: 3px; }
.welcome__tile--create { background: var(--agent-color); }
.welcome__tile--process { background: var(--workflow-color); }
@media (hover: hover) and (pointer: fine) { .welcome__paths a:hover { color: var(--accent); } }
@media (max-width: 600px) { .welcome__paths { gap: 10px; } .welcome__paths a { gap: 6px; font-size: .6875rem; } .welcome__paths small { font-size: .5625rem; } .welcome__wordmark { margin-bottom: 25px; } }
@media (max-width: 370px) { .welcome__paths { grid-template-columns: 1fr; gap: 0; } .welcome__paths a { align-items: center; padding: 2px 0; } .welcome__paths a > span { display: flex; gap: 10px; align-items: baseline; } .welcome__paths small { margin: 0; } }
.welcome__warn { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; margin-top: 24px; padding: 12px 14px; border: 1px solid var(--warning-soft); border-radius: var(--radius-md); background: var(--warning-soft); color: var(--warning); font-size: 0.75rem; }
.welcome__warn .material-icons { font-size: 1.0625rem; }
@media (max-width: 900px) {
  .welcome {
    padding: calc(52px + env(safe-area-inset-top)) max(12px, env(safe-area-inset-right)) max(10px, env(safe-area-inset-bottom)) max(12px, env(safe-area-inset-left));
    overflow: hidden;
  }
  .welcome::before { opacity: .2; }
  .welcome__back { display: inline-flex; position: absolute; top: calc(8px + env(safe-area-inset-top)); left: max(8px, env(safe-area-inset-left)); z-index: 1; }
  .welcome__inner {
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
  }
  .welcome__intro {
    flex: 1 1 auto;
    display: flex;
    flex-direction: column;
    justify-content: center;
    align-items: center;
    margin: 0;
    padding: 0 12px 16px;
    min-height: 0;
  }
  .welcome__wordmark { gap: 10px; margin-bottom: 12px; }
  .welcome__mark { width: 32px; height: 32px; }
  .welcome__wordmark > span { display: none; }
  .welcome__title { font-size: clamp(1.25rem, 5.5vw, 1.5rem); font-weight: 500; }
  .welcome__agents { gap: 8px; margin-top: 18px; }
  .welcome__agent { --agent-avatar-size: 44px; }
  .welcome__lead, .welcome__paths { display: none; }
  .welcome__composer {
    flex: none;
    display: flex;
    flex-direction: column;
    gap: 8px;
    min-height: 0;
    max-height: 100%;
  }
  .welcome__composer :deep(.composer--welcome) {
    border-radius: var(--radius-lg);
    box-shadow: none;
  }
  .welcome__composer :deep(.composer--welcome .composer__input) {
    min-height: 44px;
    padding: 12px 14px 6px;
  }
  .welcome__warn { margin-top: 0; }
}
/* Keep the quiet greeting and bottom composer together when a phone keyboard shrinks the viewport. */
@media (max-width: 900px) and (max-height: 520px) {
  .welcome { padding-top: calc(44px + env(safe-area-inset-top)); }
  .welcome__intro { padding-bottom: 8px; }
  .welcome__wordmark { display: none; }
  .welcome__title { font-size: 1.125rem; }
  .welcome__agents { gap: 6px; margin-top: 10px; }
  .welcome__agent { --agent-avatar-size: 36px; }
}
@media (max-width: 900px) and (max-height: 340px) {
  .welcome__intro { display: none; }
}
@media (max-width: 360px) {
  .welcome__agents { gap: 4px; }
  .welcome__agent { --agent-avatar-size: 38px; }
}
</style>
