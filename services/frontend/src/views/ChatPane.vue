<template>
  <div v-if="!chatId && route.query.archive === '1'" class="archive-overview grow">
    <span class="material-icons" aria-hidden="true">visibility_off</span>
    <h2>Hidden chats</h2>
    <p>Select a conversation to see its messages and published outputs.</p>
  </div>
  <ChatWelcome v-else-if="!chatId" :key="route.query.welcome === '1'" :busy="starting" :start-label="startLabel" :start-error="startError" @start="start" />

  <div v-else class="thread stack grow">
    <header class="pane-head thread__header" data-skin-part="header">
      <button class="btn btn--icon pane-head__back" :aria-label="route.query.archive === '1' ? 'Back to hidden chats' : 'Back to chats'" @click="backTo(chatLocation())">
        <span class="material-icons" aria-hidden="true">arrow_back</span>
        <span v-if="draftCount" class="pane-head__badge">{{ draftCount }}</span>
      </button>
      <ChatHeading :key="chatId" :title="chat?.title || 'Chat'" :meter="meter" :can-compact="canInsertCompact" @insert-compact="insertCompact">
        <template #facts>
          <template v-if="chat?.workflow_run">
            <dt>Workflow</dt>
            <dd>{{ workflowStatus }}</dd>
          </template>
          <template v-else>
            <template v-if="chat?.agent_name">
              <dt>Agent</dt>
              <dd>{{ chat.agent_name }}</dd>
            </template>
            <dt>Messages</dt>
            <dd>{{ messages.length.toLocaleString() }}</dd>
          </template>
          <template v-if="chat?.cli">
            <dt>CLI device</dt>
            <dd>{{ cliDevice }}<template v-if="chat.cli.runtime?.device_host && chat.cli.runtime.device_host !== cliDevice"> ({{ chat.cli.runtime.device_host }})</template></dd>
            <dt>Connection</dt>
            <dd>{{ chat.cli.connected ? 'Connected' : 'Offline' }} · Browser prompts {{ chat.cli.browser_enabled ? 'enabled' : 'disabled' }}</dd>
            <dt>Denkzeug host</dt>
            <dd>{{ cliHost }}</dd>
            <template v-if="chat.cli.runtime">
              <dt>CLI tools</dt>
              <dd class="thread__cli-tools">{{ chat.cli.runtime.tools.join(', ') || 'None' }}</dd>
              <dt>Tool previews</dt>
              <dd>{{ chat.cli.runtime.tool_previews ? 'Shared with this chat' : 'Not shared' }}</dd>
            </template>
          </template>
          <template v-if="chat?.timeout_exempt">
            <dt>Timeout</dt>
            <dd>No agent timeout</dd>
          </template>
        </template>
        <p v-if="chat?.parent_chat_id" class="caption dim" role="note">
          Branched from <RouterLink :to="chatLocation(chat.parent_chat_id)">{{ chat.parent_chat_title || 'original chat' }}</RouterLink>.
          Messages and project work are independent. Earlier outputs remain in the original chat.
        </p>
        <RouterLink v-if="chat?.promoted_to" class="caption" :to="`/workflows/${chat.promoted_to}`">
          Open workflow {{ chat.promoted_to }}
        </RouterLink>
      </ChatHeading>
      <div class="thread__tabs" role="tablist" aria-label="Chat views" @keydown="navigateTabs">
        <button id="chat-conversation-tab" class="tab" :class="{ 'tab--active': activeTab === 'chat' }" type="button" role="tab" :aria-selected="activeTab === 'chat'" :tabindex="activeTab === 'chat' ? 0 : -1" aria-controls="chat-conversation-panel" @click="activeTab = 'chat'">Chat</button>
        <button id="chat-outputs-tab" class="tab" :class="{ 'tab--active': activeTab === 'outputs' }" type="button" role="tab" :aria-selected="activeTab === 'outputs'" :tabindex="activeTab === 'outputs' ? 0 : -1" aria-controls="chat-outputs-panel" @click="activeTab = 'outputs'">Workspace<span v-if="outputs.length" class="thread__output-count">{{ outputs.length }}</span></button>
      </div>
      <div class="thread__actions">
        <ConnectionStatus compact :status="connectionError ? 'failed' : reconnecting ? 'reconnecting' : 'connected'" :error="connectionError" @retry="retryConnection" />
        <button class="btn btn--icon thread__view-toggle" type="button" :aria-label="activeTab === 'chat' ? 'Open Workspace' : 'Return to chat'"
          :aria-description="activeTab === 'chat' && outputs.length ? `${outputs.length} ${outputs.length === 1 ? 'output' : 'outputs'}` : undefined"
          :aria-controls="activeTab === 'outputs' ? 'chat-outputs-panel' : 'chat-conversation-panel'" @click="activeTab = activeTab === 'chat' ? 'outputs' : 'chat'">
          <span class="material-icons" aria-hidden="true">{{ activeTab === 'chat' ? 'folder_open' : 'chat_bubble_outline' }}</span>
          <span v-if="activeTab === 'chat' && outputs.length" class="thread__view-count" aria-hidden="true">{{ outputs.length > 99 ? '99+' : outputs.length }}</span>
        </button>
        <button class="btn btn--icon" type="button" aria-label="Chat options">
          <span class="material-icons" aria-hidden="true">more_vert</span>
          <q-menu anchor="bottom right" self="top right" class="pick-menu">
            <ChatMenuItems :chat="chat && { ...chat, answering: streaming, queued_count: queuedMessages.length }" :title-busy="titleBusy" :has-messages="Boolean(savedMessages.length)" :settings-busy="settingsPending > 0"
              :branch-busy="branchBusy" @branch="branch"
              @toggle-unread="markUnread" @rename="rename" @regenerate-title="regenerateTitle"
              @toggle-timeout="patch({ timeout_exempt: $event })" @delete="remove" />
          </q-menu>
        </button>
      </div>
    </header>

    <ChatOutputs v-if="chatId && activeTab === 'outputs'" id="chat-outputs-panel" :key="chatId" role="tabpanel" aria-label="Workspace"
      v-model:selected-id="selectedOutputId" v-model:selected-revision="selectedOutputRevision" :chat-id="chatId" :outputs="outputs" />

    <div v-show="activeTab === 'chat'" class="thread__conversation grow">
    <div id="chat-conversation-panel" ref="scroller" role="tabpanel" aria-label="Chat" data-skin-part="conversation" class="thread__body scroll-y grow" @scroll.passive="conversationScrolled">
      <div class="thread__inner">
        <p v-if="!conversation.messages.length && !conversation.activeTurn" class="caption dim" role="status">
          {{ connectionError ? 'Live updates unavailable.' : reconnecting ? 'Waiting for connection. No saved messages on this device.' : 'No messages yet.' }}
          <RouterLink v-if="chat && !chat.cli && !chat.workflow_run" :to="newChatTargetLocation()">Start a chat on a CLI instead</RouterLink>
        </p>
        <template v-for="entry in threadEntries" :key="entry.key">
          <MessageBubble
            v-if="entry.message" :id="`message-${entry.message.id}`" tabindex="-1"
            :class="{ 'msg--search-match': route.hash === `#message-${entry.message.id}` }"
            :role="entry.message.role" :content="entry.message.content"
            :meta="entry.message.meta" :created-at="entry.message.created_at" :chat-id="chatId"
            :delivery-state="entry.message.delivery || ''" :delivery-error="entry.message.deliveryError || ''"
            @retry="delivery.retry(entry.message.id)" @discard="delivery.discard(entry.message.id)" @open-output="openOutput"
          />
          <template v-else>
            <WorkflowRunEntry :run="entry" />
            <MessageBubble v-if="entry.result" :id="`message-${entry.result.id}`" tabindex="-1" hide-origin
              :role="entry.result.role" :content="entry.result.content" :meta="entry.result.meta"
              :created-at="entry.result.created_at" :chat-id="chatId" @open-output="openOutput" />
          </template>
        </template>
        <MessageBubble
          v-if="conversation.activeTurn" role="assistant" live
          :content="conversation.liveSteps.length || conversation.liveStatus || conversation.activeTurn.chat_activity ? '' : '…'" :meta="{ chat_activity: conversation.activeTurn.chat_activity, steps: conversation.liveSteps, timing: conversation.activeTurn?.timing, outputs: conversation.liveOutputs, origin: conversation.activeTurn?.origin, sender_agent: conversation.activeTurn?.sender_agent || (chat?.agent_id ? { id: chat.agent_id, name: chat.agent_name } : null) }"
          :chat-id="chatId" :status="conversation.liveStatus"
          :launch-label="firstPrompt && firstPrompt.id === conversation.activeTurn.user_id ? firstPrompt.label : ''" @open-output="openOutput"
        />
        <section v-if="conversation.queuedMessages.length" class="thread__queue" aria-label="Queued messages">
          <div class="thread__queue-heading caption dim" role="status">
            {{ chat?.queue_paused ? 'Queue paused' : 'Queued' }} · {{ conversation.queuedMessages.length }}
            <button v-if="chat?.queue_paused && !streaming" class="btn btn--icon" aria-label="Resume queued messages" :disabled="controlBusy" @click="resumeQueue">
              <span class="material-icons" aria-hidden="true">play_arrow</span>
              <q-tooltip>Resume queued messages</q-tooltip>
            </button>
          </div>
          <div v-for="message in conversation.queuedMessages" :key="message.id" class="thread__queued-message">
            <div>
              <p>{{ message.content }}</p>
              <div class="thread__queued-images">
                <ChatAttachment v-for="attachment in message.meta?.attachments || []" :key="attachment.id" :attachment="attachment" :chat-id="chatId" />
              </div>
            </div>
            <button v-if="!streaming" class="btn btn--icon" aria-label="Remove queued message" :disabled="controlBusy" @click="discardQueued(message.id)">
              <span class="material-icons" aria-hidden="true">close</span>
              <q-tooltip>Remove queued message</q-tooltip>
            </button>
          </div>
        </section>
      </div>
    </div>

    <button v-if="newMessages" class="btn btn--sm thread__new-messages" type="button" @click="showNewMessages">New messages ↓</button>
    </div>

    <div v-show="activeTab === 'chat'" class="thread__foot scroll-y">
      <div v-if="cacheError || (draftError && (draft || attachments.length)) || controlError || readError" class="thread__notices scroll-y" role="region" aria-label="Chat notices" tabindex="0">
      <p v-if="cacheError" class="caption" role="alert">{{ cacheError }}</p>
      <p v-if="draftError && (draft || attachments.length)" class="caption" role="alert">{{ draftError }}</p>
      <p v-if="controlError" class="caption" role="alert">{{ controlError }}</p>
      <p v-if="readError" class="caption" role="alert">{{ readError }}</p>
      </div>
      <button v-if="chat?.queue_paused && !streaming && !queuedMessages.length" class="btn btn--sm" :disabled="controlBusy" @click="resumeQueue">
        <span class="material-icons" aria-hidden="true">play_arrow</span>Resume chat
      </button>
      <ProjectChanges v-if="chatId && chat?.project_ids?.length" :key="chatId"
        :chat-id="chatId" :project-ids="chat.project_ids" :running="streaming" />
      <p v-if="workflowRunning" class="caption dim workflow-chat-note" role="status">Follow-up messages open when the run ends.</p>
      <div v-if="cliReadOnly" class="thread__cli-note">
        <p v-if="chat.cli.connected" role="status">Browser prompts are off for this CLI. <span class="dim">Reopen the terminal session with browser prompts enabled to continue here.</span></p>
        <p v-else role="status">The CLI is offline. <span class="dim">Run this on {{ cliDevice === 'CLI device' ? 'the original device' : cliDevice }} with the original CLI key.</span></p>
        <div v-if="cliResume" class="thread__cli-resume">
          <code>{{ cliResume }}</code>
          <button class="btn btn--outline btn--sm" type="button" @click="copy(cliResume, 'Resume command')">Copy resume command</button>
        </div>
        <div class="thread__cli-alternative">
          <button class="btn btn--sm" type="button" :disabled="streaming || branchBusy" @click="branch">{{ branchBusy ? 'Creating branch…' : 'Continue in hosted branch' }}</button>
          <span class="caption dim">Without local files</span>
        </div>
        <p v-if="cliResume" class="caption dim thread__cli-copy-status" aria-live="polite">{{ copyStatus }}</p>
      </div>
      <Composer
        :key="composerKey"
        :placeholder="chat?.workflow_run ? 'Ask about this run…' : 'Message…'"
        :read-only="workflowRunning || cliReadOnly"
        :cli="chat?.cli"
        :cli-delivery-pending="hasPendingDelivery"
        :send-disabled="Boolean(chat?.cli && (chat.cli.selection_pending || settingsPending > 0))"
        ref="composer"
        v-model="draft"
        v-model:attachments="attachments"
        :busy="sendingDraft"
        :agent-id="chat?.agent_id ?? null"
        :agent-name="chat?.agent_name || ''"
        :agent-customized="Boolean(chat?.agent_customized)"
        :system-prompt="chat?.system_prompt || ''"
        :agent-set="chat?.agent_set || ''"
        :model="chat?.model || store.catalog.default_model"
        :can-send-without-model="Boolean(chatId && !chat && reconnecting)"
        :reasoning-effort="chat?.reasoning_effort ?? null"
        :tools="chat?.tools ?? null"
        :tool-exposure="chat?.tool_exposure"
        :project-ids="chat?.project_ids || []"
        :packages="chat?.packages || []"
        :configuration-saving="settingsPending > 0"
        :commands="chat?.package_commands || []"
        :running="streaming"
        :stopping="stopping"
        :context="context"
        @update:agent-id="patch({ agent_id: $event })"
        @update:agent-set="patch({ agent_set: $event })"
        @select-model="patch({ reasoning_effort: null, ...$event })"
        @update:reasoning-effort="patch({ reasoning_effort: $event })"
        @update:tools="patch({ tools: $event })"
        @update:project-ids="patch({ project_ids: $event })"
        @update:packages="patch({ packages: $event })"
        @select-cli-settings="patch({ cli_selection: $event })"
        @send="send"
        @stop="stopResponse"
      />
    </div>
  </div>
</template>

<script setup>
import ConnectionStatus from '../components/ConnectionStatus.vue'
import { isTransientConnectionError } from '../connection-feedback.js'
import { captureReadingPosition, isFollowingConversation } from '../conversation-scroll.js'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { isNavigationFailure, NavigationFailureType, useRoute, useRouter } from 'vue-router'
import ChatWelcome from '../components/ChatWelcome.vue'
import ChatMenuItems from '../components/ChatMenuItems.vue'
import Composer from '../components/Composer.vue'
import ChatHeading from '../components/ChatHeading.vue'
import ProjectChanges from '../components/ProjectChanges.vue'
import MessageBubble from '../components/MessageBubble.vue'
import WorkflowRunEntry from '../components/WorkflowRunEntry.vue'
import { workflowChatEntries } from '../workflow-chat'
import ChatAttachment from '../components/ChatAttachment.vue'
import ChatOutputs from '../components/ChatOutputs.vue'
import { uploadAttachments } from '../attachments'
import { chatDrafts, useChatDraft } from '../chat-drafts'
import { backTo, chatLocation, newChatTargetLocation } from '../router'
import { actions, chatSettings, draftCount, onLiveEvent, store } from '../store'
import { api, chatStream, server } from '../api'
import { account, clearAccount } from '../auth-session.js'
import { delivery, onDelivery, pendingMessages } from '../delivery'
import { contextMeter, latestContext, modelContextWindow } from '../context'
import { cacheError, chatCache, chatCacheScope } from '../chat-cache'
import { useChatSession } from '../chat-session.js'
import { reducedMotion } from '../preferences'
import { CONFIG_KEYS, belongsToAgent } from '../agent-config'
import { useSelectionSnapshot } from '../selection-snapshot'
import { useChatBranch } from '../chat-branch'
import { useCopyStatus } from '../use-copy-status'

const $q = useQuasar()
const route = useRoute()
const router = useRouter()

const { chat, savedMessages, outputs, activeTurn, reconnecting, connectionError,
  reset: resetChat, connect: connectChat, close: closeChat, controlSnapshot, acceptDelivery } = useChatSession({
  identity: () => ({ id: chatId.value, scope: chatCacheScope(), epoch: account.epoch }),
  cache: chatCache,
  fetchSnapshot: api.chat,
  subscribe: chatStream,
  reconcileDelivery: delivery.reconcile,
  beforeSnapshot,
  onMissing: () => router.replace(chatLocation()),
  onUnauthorized: clearAccount
})
const workflowStatus = computed(() => {
  const run = chat.value?.workflow_run
  if (run?.status === 'running' && run.attempt > 1) return 'Retrying'
  return ({ running: 'Running', healing: 'Self-healing', finishing: 'Saving result', completed: 'Completed', failed: 'Failed', timed_out: 'Timed out', canceled: 'Canceled', terminated: 'Terminated' })[run?.status] || 'Pending'
})
const workflowRunning = computed(() => ['running', 'healing', 'finishing'].includes(chat.value?.workflow_run?.status))
const cliReadOnly = computed(() => Boolean(chat.value?.cli && (!chat.value.cli.connected || !chat.value.cli.browser_enabled)))
const cliDevice = computed(() => chat.value?.cli?.device_name || chat.value?.cli?.runtime?.device_host || 'CLI device')
const cliHost = computed(() => chat.value?.cli?.runtime?.server_host || new URL(server.url || location.href).host)
const cliResume = computed(() => {
  const cli = chat.value?.cli
  const id = chat.value?.id
  if (!cli || cli.connected || !/^(?:ch_)?[0-9a-f]{12}$/.test(id)) return ''
  return `denkzeug resume ${id}${cli.browser_enabled ? '' : ' --no-browser'}${cli.runtime?.tool_previews ? '' : ' --no-share-tool-details'}`
})
const { copy, copyStatus } = useCopyStatus()
const { branch, branchBusy } = useChatBranch(() => chat.value)
const activeTab = ref('chat')
const selectedOutputId = ref('')
const selectedOutputRevision = ref(null)

function openOutput (output) {
  selectedOutputId.value = output.id
  const current = outputs.value.find(item => item.id === output.id)
  selectedOutputRevision.value = current?.revision === output.revision ? null : output.revision
  activeTab.value = 'outputs'
}
function navigateTabs (event) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  activeTab.value = event.key === 'Home' ? 'chat' : event.key === 'End' ? 'outputs' : activeTab.value === 'chat' ? 'outputs' : 'chat'
  nextTick(() => document.getElementById(activeTab.value === 'chat' ? 'chat-conversation-tab' : 'chat-outputs-tab')?.focus())
}
watch(activeTab, (tab) => {
  if (tab === 'chat') nextTick(() => {
    if (!revealSearchMessage(true)) scrollDown('instant')
    acknowledgeRead()
  })
})
const draftKey = ref('')
const { text: draft, attachments, error: draftError } = useChatDraft(draftKey)
const sendingDraft = ref(false)
const streaming = computed(() => Boolean(activeTurn.value))
const controlBusy = ref(false)
const controlError = ref('')
const titleBusy = ref(false)
const settingsPending = ref(0)
const stopping = computed(() => controlBusy.value || Boolean(activeTurn.value?.stop_requested))
const liveSteps = computed(() => activeTurn.value?.steps || [])
const liveOutputs = computed(() => {
  // Steering saves an answer segment without ending the container's turn. Do
  // not repeat its published cards beneath the next live answer segment.
  const saved = new Set(savedMessages.value.flatMap(message => (message.meta?.outputs || []).map(output => `${output.id}:${output.revision}`)))
  return outputs.value.filter(output => output.turn_id === activeTurn.value?.id && !saved.has(`${output.id}:${output.revision}`))
})
const liveStatus = computed(() => activeTurn.value?.stop_requested ? 'Stopping...' : activeTurn.value?.status || '')
const starting = ref(false)
const startLabel = ref('')
const firstPrompt = ref(null)
const startError = ref('')
const scroller = ref(null)
const newMessages = ref(false)
const composer = ref(null)
const composerKey = ref(0)
const canInsertCompact = computed(() => Boolean(chat.value && !chat.value.cli && activeTab.value === 'chat' &&
  !workflowRunning.value && !streaming.value && !sendingDraft.value && !draft.value && !attachments.value.length))
function insertCompact () {
  if (!canInsertCompact.value) return
  draft.value = '/compact '
  nextTick(() => composer.value?.focus())
}

const chatId = computed(() => route.name === 'chats' ? route.params.id || '' : '')
const hasPendingDelivery = computed(() => pendingMessages.value.some(item => item.chatId === chatId.value && !item.error))
const queuedMessages = computed(() => savedMessages.value.filter((message) => message.meta?.queued))
const messages = computed(() => {
  const known = new Set(savedMessages.value.map((message) => message.id))
  const pending = pendingMessages.value.filter((item) => item.chatId === chatId.value && !known.has(item.id))
  return [...savedMessages.value.filter((message) => !message.meta?.queued), ...pending.map((item) => ({
    id: item.id, role: 'user', content: item.text, created_at: item.createdAt / 1000,
    meta: { attachments: item.attachments || [] },
    delivery: item.error ? 'failed' : 'sending', deliveryError: item.error
  }))]
})
const { snapshot: conversation, paused: selectionPaused } = useSelectionSnapshot(scroller, computed(() => ({
  messages: messages.value, queuedMessages: queuedMessages.value,
  activeTurn: activeTurn.value, liveSteps: liveSteps.value,
  liveOutputs: liveOutputs.value, liveStatus: liveStatus.value, workflowRun: chat.value?.workflow_run
})), chatId)
const threadEntries = computed(() => workflowChatEntries(conversation.value.messages, conversation.value.workflowRun))
const context = computed(() => latestContext(
  savedMessages.value, activeTurn.value, chat.value?.cli?.runtime?.model || chat.value?.model || store.catalog.default_model, store.catalog
))
const meter = computed(() => contextMeter(context.value,
  modelContextWindow(store.catalog, context.value?.model || chat.value?.cli?.runtime?.model || chat.value?.model)))

let creation = null
let generation = 0
let settingsSave = Promise.resolve(true)
let readKey = ''
let readSuspended = false
let clearManualOnOpen = true
const readError = ref('')

async function acknowledgeRead () {
  const el = scroller.value
  if (activeTab.value !== 'chat' || readSuspended || !chatId.value || !chat.value || reconnecting.value || document.visibilityState !== 'visible' || !el ||
      el.scrollHeight - el.scrollTop - el.clientHeight > 100) return
  const id = chatId.value
  const revision = chat.value.read_revision
  if (!Number.isInteger(revision)) return
  const messageId = savedMessages.value.findLast((message) => message.role === 'assistant')?.id || null
  const key = JSON.stringify([id, messageId, revision])
  if (readKey === key) return
  readKey = key
  const clearManual = clearManualOnOpen
  clearManualOnOpen = false
  try {
    await api.updateChatReadState(id, { message_id: messageId, revision, clear_manual: clearManual })
    if (chatId.value === id) readError.value = ''
    // The read write already succeeded; list discovery is best effort.
    await actions.loadChats().catch(() => {})
  } catch (error) {
    if (readKey === key) {
      readKey = ''
      clearManualOnOpen = clearManual
      readError.value = isTransientConnectionError(error) ? '' : `Could not save read status: ${error.message}`
    }
  }
}

async function markUnread () {
  const id = chatId.value
  // Keep the reminder until the next visit, rather than clearing it in this view.
  readSuspended = true
  try {
    await api.updateChatReadState(id, { unread: true })
    await router.push(chatLocation())
    await actions.loadChats()
  } catch (error) {
    readSuspended = false
    readError.value = `Could not mark chat as unread: ${error.message}`
  }
}

function beforeSnapshot (data, { addedMessages, source }) {
  const el = scroller.value
  const atBottom = activeTab.value === 'chat' && isFollowingConversation(el)
  const restorePosition = atBottom ? () => {} : captureReadingPosition(el)
  const authoritative = source !== 'cache'
  const version = generation
  if (!atBottom && authoritative && addedMessages) newMessages.value = true
  return () => {
    if (authoritative && route.query.agent && !belongsToAgent(data.chat, route.query.agent)) {
      router.replace(chatLocation(chatId.value, null))
    }
    nextTick(() => {
      if (version !== generation) return
      if (!revealSearchMessage() && !selectionPaused.value) {
        if (atBottom) scrollDown('instant')
        else restorePosition()
      }
      if (authoritative) acknowledgeRead()
    })
  }
}

function retryConnection () {
  if (store.liveStatus !== 'connected') actions.connect()
  else connectChat()
}

function conversationScrolled () {
  if (isFollowingConversation(scroller.value)) newMessages.value = false
  acknowledgeRead()
}
function showNewMessages () {
  newMessages.value = false
  scrollDown('instant')
  nextTick(acknowledgeRead)
}

let revealedMessage = ''
function revealSearchMessage (force = false) {
  if (!route.hash.startsWith('#message-')) return false
  const key = `${chatId.value}${route.hash}`
  if (!force && revealedMessage === key) return false
  const message = document.getElementById(route.hash.slice(1))
  if (!message || !scroller.value?.contains(message)) return false
  revealedMessage = key
  // Search and deep links must reveal activity hidden in a completed run.
  for (let parent = message; parent && parent !== scroller.value; parent = parent.parentElement) {
    if (parent.tagName === 'DETAILS' && parent.firstElementChild !== message) parent.open = true
  }
  message.scrollIntoView({ block: 'center', behavior: 'instant' })
  message.focus({ preventScroll: true })
  return true
}
watch(() => route.hash, () => {
  revealedMessage = ''
  if (route.hash.startsWith('#message-')) {
    activeTab.value = 'chat'
    nextTick(() => revealSearchMessage())
  }
})

function scrollDown (behavior = 'smooth') {
  nextTick(() => {
    const el = scroller.value
    if (el && activeTab.value === 'chat' && !selectionPaused.value) el.scrollTo({ top: el.scrollHeight, behavior: reducedMotion() ? 'instant' : behavior })
  })
}

function currentCreation (request) {
  return creation === request && route.name === 'chats' && request.scope === chatCacheScope() &&
    request.path === route.fullPath
}

async function start ({ text, configuration, attachments: images = [], target = null }) {
  if (starting.value || (!text.trim() && !images.length) || (target && images.length)) return
  const request = { scope: chatCacheScope(), agentView: route.query.agent ?? null, path: route.fullPath }
  creation = request
  starting.value = true
  startLabel.value = target ? `Starting on ${target.name}…` : 'Starting chat…'
  const launchLabel = target ? `Chat started on ${target.name}` : 'Chat created'
  startError.value = ''
  try {
    // An untouched agent view selects the person, not a possibly stale catalog
    // snapshot. Deliberate overrides have already returned the draft to All.
    const payload = account.user?.role === 'member' || (request.agentView && configuration.agent_id === request.agentView && !configuration.agent_customized)
      ? { agent_id: configuration.agent_id }
      : { agent_id: configuration.agent_id, agent_customized: Boolean(configuration.agent_customized), ...Object.fromEntries(CONFIG_KEYS.map(key => [key, configuration[key]])) }
    let created
    if (target) {
      if (!target.can_start) throw new Error(`${target.name} can’t start a chat right now. Reconnect it or choose Denkzeug.`)
      const launch = await api.requestCliChat(target.id, configuration.agent_id)
      const deadline = Date.now() + 106_000
      while (currentCreation(request) && Date.now() < deadline) {
        const status = await api.cliChatStatus(launch.id)
        if (status.state === 'failed') break
        if (status.state === 'ready' && status.chat_id) {
          created = (await api.chat(status.chat_id)).chat
          break
        }
        await new Promise(resolve => setTimeout(resolve, 800))
      }
      if (!currentCreation(request)) return
      if (!created?.cli?.connected) throw new Error(`Couldn’t start a chat on ${target.name}. Check its CLI listener or choose Denkzeug.`)
    } else {
      created = await api.createChat(payload)
    }
    actions.addChat(created, request.scope)
    if (!currentCreation(request)) return
    if (!target) chatSettings.remember(created, request.scope)
    const destination = chatLocation(created.id, belongsToAgent(created, route.query.agent) ? route.query.agent : null)
    if (route.query.welcome === '1') await router.replace(destination)
    else await router.push(destination)
    if (chatId.value !== created.id || request.scope !== chatCacheScope()) return
    draft.value = text
    attachments.value = images
    chatDrafts.save('local:welcome', '', [])
    chat.value = chat.value || created
    await send(launchLabel)
  } catch (error) {
    if (currentCreation(request)) startError.value = error.message
  } finally {
    if (creation === request) { creation = null; starting.value = false }
  }
}

async function send (launchLabel = '') {
  if (sendingDraft.value || !chatId.value || workflowRunning.value || cliReadOnly.value || (chat.value?.cli && (streaming.value || chat.value.cli.selection_pending))) return
  const id = chatId.value
  const version = generation
  const original = draft.value
  const text = original.trim()
  const images = attachments.value
  if (!text && !images.length) return
  sendingDraft.value = true
  try {
    if (!await settingsSave || version !== generation || id !== chatId.value) return
    const selectedProjects = [...(chat.value?.project_ids || [])]
    const uploaded = await uploadAttachments(id, images, api.uploadAttachment)
    if (version !== generation || id !== chatId.value) return
    const messageId = delivery.enqueue(id, text, selectedProjects, uploaded)
    if (launchLabel) firstPrompt.value = { id: messageId, label: launchLabel }
    if (!chat.value?.cli) chatSettings.remember(chat.value)
    // Do not erase edits made while file uploads were in progress.
    if (draft.value === original && attachments.value.map(item => item.id).join() === images.map(item => item.id).join()) {
      draft.value = ''
      attachments.value = []
    }
    scrollDown()
  } catch (error) {
    $q.notify({ type: 'negative', message: error.message })
  } finally {
    if (version === generation) sendingDraft.value = false
  }
  nextTick(() => composer.value?.focus())
}

function patch (fields) {
  const id = chatId.value
  if (!id) return
  const version = generation
  settingsPending.value++
  settingsSave = settingsSave.then(async () => {
    if (version !== generation || id !== chatId.value) return false
    try {
      const updated = await api.updateChat(id, fields)
      if (id === chatId.value && version === generation) {
        chat.value = updated
        // Keep the open conversation, but leave a scope it no longer belongs to.
        if (route.query.agent && !belongsToAgent(updated, route.query.agent)) await router.replace(chatLocation(id, null))
        if (['agent_id', ...CONFIG_KEYS].some(key => Object.hasOwn(fields, key))) chatSettings.remember(updated)
      }
      actions.loadChats()
      return true
    } catch (error) {
      $q.notify({ type: 'negative', message: error.message })
      return false
    } finally {
      if (version === generation) settingsPending.value--
    }
  })
  return settingsSave
}

async function chatControl (operation) {
  const id = chatId.value
  const version = generation
  if (controlBusy.value) return
  controlBusy.value = true
  controlError.value = ''
  const apply = controlSnapshot()
  try {
    const data = await operation(id)
    if (version === generation) apply(data)
  } catch (error) {
    if (version === generation) controlError.value = error.message
  } finally {
    if (version === generation) controlBusy.value = false
  }
}

function stopResponse () {
  const turnId = activeTurn.value?.id
  if (turnId) chatControl((id) => api.stopChat(id, turnId))
}

function resumeQueue () {
  chatControl((id) => api.resumeChatQueue(id))
}

function discardQueued (messageId) {
  chatControl((id) => api.discardQueuedMessage(id, messageId))
}

async function regenerateTitle () {
  if (titleBusy.value) return
  const id = chatId.value
  const version = generation
  titleBusy.value = true
  try {
    // Respect any settings/rename already being saved before generating a new title.
    if (!await settingsSave || version !== generation) return
    const updated = await api.regenerateChatTitle(id)
    if (version === generation) {
      // Don't replace unrelated settings that may have changed during generation.
      chat.value = { ...chat.value, title: updated.title }
      $q.notify({ type: 'positive', message: 'Chat title regenerated' })
    }
    await actions.loadChats()
  } catch (error) {
    if (version === generation) $q.notify({ type: 'negative', message: error.message })
  } finally {
    if (version === generation) titleBusy.value = false
  }
}

function rename () {
  $q.dialog({
    title: 'Rename chat',
    prompt: { model: chat.value?.title || '', type: 'text', outlined: true },
    cancel: true
  }).onOk((title) => patch({ title }))
}

function remove () {
  $q.dialog({ title: 'Delete chat', message: `Delete “${chat.value?.title}”?`, cancel: true })
    .onOk(async () => {
      const id = chatId.value
      await api.deleteChat(id)
      await chatCache.remove(id)
      await chatDrafts.remove(id)
      await actions.loadChats()
      router.push(chatLocation())
    })
}

watch(() => route.fullPath, () => {
  // Late responses must not navigate back or overwrite another draft.
  creation = null
  starting.value = false
  startError.value = ''
})

watch([chatId, () => account.epoch], ([id]) => {
  generation++
  creation = null
  starting.value = false
  startError.value = ''
  firstPrompt.value = null
  readSuspended = false
  readKey = ''
  clearManualOnOpen = true
  readError.value = ''
  newMessages.value = false
  controlBusy.value = false
  controlError.value = ''
  titleBusy.value = false
  resetChat()
  settingsSave = Promise.resolve(true)
  settingsPending.value = 0
  activeTab.value = 'chat'
  selectedOutputId.value = ''
  selectedOutputRevision.value = null
  composerKey.value++
  draftKey.value = id
  sendingDraft.value = false
  connectChat()
}, { immediate: true })

const stopNavigation = router.afterEach((to, from, failure) => {
  if (to.name === 'chats' && to.params.id === chatId.value &&
      isNavigationFailure(failure, NavigationFailureType.duplicated)) {
    if (route.hash.startsWith('#message-')) {
      activeTab.value = 'chat'
      nextTick(() => revealSearchMessage(true))
    } else scrollDown('instant')
  }
})
onUnmounted(stopNavigation)

let off = () => {}
let offDelivery = () => {}
function resumeRead () {
  if (document.visibilityState === 'visible') nextTick(acknowledgeRead)
}
onMounted(() => {
  off = onLiveEvent((event) => {
    if (event.kind === 'client.reconnect') connectChat()
  })
  document.addEventListener('visibilitychange', resumeRead)
  offDelivery = onDelivery((message) => {
    const atBottom = isFollowingConversation(scroller.value)
    if (!acceptDelivery(message)) return
    if (atBottom) scrollDown('instant')
    else newMessages.value = true
  })
})
onUnmounted(() => {
  generation++
  creation = null
  closeChat()
  off()
  offDelivery()
  document.removeEventListener('visibilitychange', resumeRead)
})
</script>

<style scoped>
.archive-overview { align-self: center; width: 100%; padding: 32px; text-align: center; color: var(--text-muted); }
.archive-overview .material-icons { font-size: 2rem; }
.archive-overview h2 { margin: 12px 0 8px; color: var(--text); font-size: 1.25rem; font-weight: 600; }
.archive-overview p { margin: 0; }
.workflow-chat-note { margin: 0 4px 6px; }
.thread__cli-note { display: grid; gap: var(--space-2); padding: var(--space-2) 0; }
.thread__cli-note p { margin: 0; }
.thread__cli-note p[role="status"] { font-size: .875rem; }
.thread__cli-copy-status:empty { position: absolute; }
.thread__cli-tools { overflow-wrap: anywhere; }
.thread__cli-resume, .thread__cli-alternative { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2) var(--space-3); }
.thread__cli-resume code { min-width: 0; font-size: .8125rem; overflow-wrap: anywhere; user-select: all; }
.msg--search-match { outline: 2px solid var(--accent); outline-offset: 4px; border-radius: var(--radius-sm); scroll-margin: 24px; }
.thread__queued-images { display: flex; flex-wrap: wrap; gap: 8px; }
.thread {
  container: chat / size;
  min-width: 0;
  overflow: hidden;
}

.thread__output-count { padding: 0 6px; border-radius: var(--radius-pill); background: var(--surface-active); color: var(--text); font-size: 0.75rem; }

.thread__conversation { position: relative; display: flex; flex-direction: column; min-height: 36px; }
.thread__new-messages { position: absolute; bottom: 12px; left: 50%; transform: translateX(-50%); z-index: 1; background: var(--surface-raised); border: 1px solid var(--border); box-shadow: var(--shadow-sm); white-space: nowrap; min-height: 44px; }
.thread__body {
  padding: var(--space-4) var(--pane-end) var(--space-4) var(--pane-start);
}

.thread__inner {
  display: flex;
  flex-direction: column;
  justify-content: flex-start;
  min-height: 100%;
}

.thread__hint {
  padding: 40px 0;
  text-align: center;
}

.thread__queue {
  border-top: 1px solid var(--border);
  padding-top: 10px;
  margin-top: 8px;
}

.thread__queue-heading,
.thread__queued-message {
  display: flex;
  align-items: center;
  gap: 8px;
}

.thread__queued-message p {
  flex: 1;
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  margin: 8px 0;
  font-size: 0.875rem;
}

.thread__foot {
  /* Let the in-place preferences body shrink and scroll when the keyboard is open. */
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: var(--space-2) var(--pane-end) max(var(--space-4), env(safe-area-inset-bottom)) var(--pane-start);
  background: var(--surface-app);
}

.thread__foot > :deep(.composer) { width: 100%; }

.thread__notices { flex: 0 1 auto; min-height: 0; width: 100%; }
.thread__notices:empty { display: none; }
.thread__foot:has(.composer--configuration) .thread__notices { max-height: 48px; }
.thread__notices > p:last-child { margin-bottom: 10px; }

.thread .thread__header {
  --chat-toolbar-height: 52px;
  gap: var(--space-2);
  min-height: var(--chat-toolbar-height);
  padding: 0 var(--pane-end) 0 var(--pane-start);
}
.thread__tabs { display: flex; flex: none; align-self: stretch; gap: var(--space-3); }
.thread__tabs .tab { display: inline-flex; gap: var(--space-1); align-items: center; padding: 0; white-space: nowrap; }
.thread__tabs .tab--active::after { inset-inline: 0; bottom: 0; }
.thread__tabs .tab:focus-visible { outline-offset: -2px; }
.thread__actions { display: flex; align-items: center; flex: none; }
.thread__header .btn--icon { flex: none; width: 44px; height: 44px; }
.thread__header :is(.thread__view-toggle, .pane-head__back) { display: none; position: relative; }
.thread__view-count {
  position: absolute;
  top: 3px;
  right: 3px;
  min-width: 15px;
  padding: 0 3px;
  border-radius: var(--radius-pill);
  background: var(--accent);
  color: var(--accent-text);
  font-size: .5rem;
  line-height: max(15px, 1em);
}

/* Something is waiting back on the lists, without a nav bar to say so. */
.pane-head__badge {
  position: absolute;
  top: 2px;
  right: 2px;
  min-width: 15px;
  height: 15px;
  padding: 0 4px;
  border-radius: var(--radius-pill);
  background: var(--warning);
  color: var(--warning-text);
  font-size: 0.625rem;
  font-weight: 700;
  line-height: 0.9375rem;
  text-align: center;
}

/* A wide sidebar can leave the chat pane narrow even on desktop. */
@container chat (width < 620px) {
  .thread__tabs { display: none; }
  .thread__header .thread__view-toggle { display: inline-flex; }
}
@media (max-width: 900px) {
  .thread:has(.workspace-explorer) > .thread__header { display: none; }
  .thread .thread__header {
    --chat-toolbar-height: 48px;
    min-height: calc(var(--chat-toolbar-height) + env(safe-area-inset-top));
    padding: env(safe-area-inset-top) max(8px, env(safe-area-inset-right)) 0 max(8px, env(safe-area-inset-left));
    gap: var(--space-1);
  }
  .thread__tabs { display: none; }
  .thread__header :is(.thread__view-toggle, .pane-head__back) { display: inline-flex; }

  .thread__conversation,
  .thread__body { min-height: min(72px, 16%); }

  .thread:has(.composer--configuration) .thread__conversation,
  .thread:has(.composer--configuration) .thread__body { min-height: 0; }

  .thread__foot {
    padding-block: var(--space-2) max(var(--space-2), env(safe-area-inset-bottom));
  }
}

@container chat (max-height: 480px) {
  .thread__conversation:has(+ .thread__foot .composer--configuration) { min-height: 0; }
  .thread__body { padding-block: 0; }
}
@container chat (max-height: 360px) {
  .thread__foot { --attachment-preview-size: 32px; --attachment-strip-top: 0px; --attachment-editor-budget: 44px; --attachment-bar-padding: 0px; padding-block: 2px max(2px, env(safe-area-inset-bottom)); }
}
@container chat (min-height: 300px) and (max-height: 360px) {
  /* A wrapping notice should scroll before it displaces attachment previews.
     Below this height, the editor itself can scroll to keep Send reachable. */
  .thread__body { min-height: 44px; }
  .thread__notices > p { line-height: 1.15; }
  .thread__foot > :deep(.composer--docked:not(.composer--configuration):has(.composer__attachments)) { flex-shrink: 0; }
}

</style>
