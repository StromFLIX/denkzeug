<template>
  <div class="msg" data-skin-part="message" :data-role="role" :class="[`msg--${role}`, { 'msg--workflow-activity': meta.workflow_activity && role === 'assistant' }]">
    <div class="bubble" :class="{ 'bubble--wide': origin?.relation === 'result' || hasTools || meta.workflow_call }">
      <div v-if="meta.sender_agent && !(role === 'user' && origin?.kind === 'agent')" class="bubble__sender">
        <AgentAvatar :agent="senderAgent" class="bubble__sender-avatar" />
        <span class="bubble__sender-name truncate" :title="senderAgent.name">{{ senderAgent.name }}</span>
        <RouterLink v-if="meta.sender_agent.chat_id" class="bubble__sender-source" :to="`/chats/${meta.sender_agent.chat_id}`">
          Source chat<span class="material-icons" aria-hidden="true">arrow_outward</span>
        </RouterLink>
      </div>
      <MessageOrigin v-if="origin && !meta.workflow_call && !hideOrigin" :origin="origin" />
      <div v-if="meta.attachments?.length" class="bubble__images">
        <ChatAttachment v-for="attachment in meta.attachments" :key="attachment.id" :attachment="attachment" :chat-id="chatId" />
      </div>
      <TurnStatus v-if="live" :items="statusItems" />
      <template v-for="(part, index) in groupedParts" :key="part.id || index">
        <template v-if="part.kind === 'tool-group'">
          <ToolCallGroup :steps="part.steps" :live="live" :current="part === latestToolGroup" :timing="meta.timing">
            <ToolCall v-for="(step, stepIndex) in part.steps" :key="step.id || stepIndex" :step="step" :live="live" />
          </ToolCallGroup>
          <McpAppView v-for="step in part.steps.filter(step => step.app)" :key="step.app.id" :instance="step.app" :chat-id="chatId" />
        </template>
        <TurnActivity v-else-if="part.kind === 'activity'" :rows="part.steps" :live="live" :current="part === latestActivity" :recent-count="recentCounts.get(part.id)" :timing="meta.timing" />
        <McpAppView v-else-if="part.kind === 'activity-app'" :instance="part.app" :chat-id="chatId" />
        <details v-else-if="part.kind === 'recovery' && part.detail" class="bubble__recovery bubble__recovery--details caption" role="status">
          <summary class="bubble__recovery-summary">
            <span class="material-icons" aria-hidden="true">history</span>
            <span class="bubble__recovery-text">{{ part.message }}</span>
            <span class="material-icons bubble__recovery-chevron" aria-hidden="true">chevron_right</span>
          </summary>
          <pre class="bubble__recovery-detail">{{ part.detail }}</pre>
        </details>
        <div v-else-if="part.kind === 'recovery'" class="bubble__recovery caption" role="status">
          <span class="material-icons" aria-hidden="true">history</span>{{ part.message }}
        </div>
        <div v-else-if="part.kind === 'compaction'" class="bubble__recovery caption" role="status">
          <span class="material-icons" aria-hidden="true">compress</span>
          {{ part.state === 'started' ? 'Compacting context…' : part.aborted || part.error ? 'Context compaction did not complete' : 'Context compacted · original history retained' }}
        </div>
        <MarkdownBody v-else-if="part.kind === 'text' && part.text.trim() && !workflowAppResult" :text="part.text" @copy-code="copy($event, 'Code')" />
      </template>
      <WorkflowCallCard v-if="meta.workflow_call" :call="meta.workflow_call" />
      <p v-if="meta.app_diagnostic" class="caption dim" role="status">The interactive view was unavailable when this result was saved. The original run data is retained.</p>
      <McpAppView v-for="app in meta.apps || []" :key="app.id" :instance="app" :chat-id="chatId" :fallback-text="workflowAppResult ? content : ''" />
      <OutputRow v-for="output in meta.outputs || []" :key="`${output.id}:${output.revision}`" :chat-id="chatId" :output="output" @open="$emit('open-output', $event)" />
      <div v-if="error" class="bubble__error caption">{{ error }}</div>
      <div v-if="role === 'assistant' && !meta.workflow_activity && (responseText.trim() || meta.model_diagnostic?.id)" class="bubble__actions">
        <button v-if="responseText.trim()" type="button" class="btn btn--icon btn--sm" aria-label="Copy response" @click="copy(responseText, 'Response')">
          <span class="material-icons" aria-hidden="true">content_copy</span><q-tooltip>Copy response</q-tooltip>
        </button>
        <button v-if="meta.model_diagnostic?.id" type="button" class="btn btn--sm bubble__diagnostic" @click="copy(meta.model_diagnostic.id, 'Diagnostic ID')">
          Copy diagnostic ID
        </button>
      </div>
      <div class="bubble__copy-status caption" aria-live="polite" aria-atomic="true">{{ copyStatus }}</div>
    </div>
    <span v-if="(time && preferences.showTimestamps) || deliveryState" class="msg__time caption">
      {{ preferences.showTimestamps ? time : '' }}
      <span v-if="deliveryState === 'sending'" class="msg__delivery" role="status">
        <span class="material-icons" aria-hidden="true">schedule</span>Sending
      </span>
      <span v-else-if="deliveryState === 'failed'" class="msg__delivery msg__delivery--failed" role="status">
        <span :title="deliveryError">Not sent</span>
        <button class="btn btn--icon" title="Retry message" aria-label="Retry message" @click="$emit('retry')">
          <span class="material-icons">refresh</span>
        </button>
        <button class="btn btn--icon" title="Discard message" aria-label="Discard message" @click="$emit('discard')">
          <span class="material-icons">close</span>
        </button>
      </span>
      <span v-else-if="showSent" class="material-icons msg__sent" title="Sent" aria-label="Sent">check</span>
    </span>
  </div>
</template>

<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import ToolCall from './ToolCall.vue'
import ToolCallGroup from './ToolCallGroup.vue'
import TurnActivity from './TurnActivity.vue'
import TurnStatus from './TurnStatus.vue'
import ChatAttachment from './ChatAttachment.vue'
import OutputRow from './OutputRow.vue'
import McpAppView from './McpAppView.vue'
import WorkflowCallCard from './WorkflowCallCard.vue'
import AgentAvatar from './AgentAvatar.vue'
import MessageOrigin from './MessageOrigin.vue'
import { messageOrigin } from '../message-origin'
import { store } from '../store'
import { groupChatActivity, groupToolCalls } from '../timeline'
import MarkdownBody from './MarkdownBody.vue'
import { useCopyStatus } from '../use-copy-status'
import { shortTime } from '../format'
import { preferences } from '../preferences'

const props = defineProps({
  role: { type: String, default: 'assistant' },
  chatId: { type: String, default: '' },
  content: { type: String, default: '' },
  meta: { type: Object, default: () => ({}) },
  createdAt: { type: Number, default: 0 },
  live: { type: Boolean, default: false },
  hideOrigin: { type: Boolean, default: false },
  status: { type: String, default: '' },
  launchLabel: { type: String, default: '' },
  deliveryState: { type: String, default: '' },
  deliveryError: { type: String, default: '' }
})
defineEmits(['retry', 'discard', 'open-output'])

// Use the saved sender's identity, never the chat's current selected agent.
const senderAgent = computed(() => {
  const sender = props.meta.sender_agent
  const profile = store.catalog.agents?.find(agent => agent.id === sender?.id)
  return { ...profile, ...sender, name: sender?.name || profile?.name || 'Agent' }
})

const showSent = ref(false)
let sentTimer
watch(() => [props.deliveryState, props.createdAt], () => {
  clearTimeout(sentTimer)
  showSent.value = props.role === 'user' && !props.deliveryState && Date.now() - props.createdAt * 1000 < 5000
  if (showSent.value) sentTimer = setTimeout(() => { showSent.value = false }, 3000)
}, { immediate: true })
onUnmounted(() => clearTimeout(sentTimer))

// Messages written before answers kept a timeline only remember the tool names.
const steps = computed(() => {
  const stored = props.meta?.steps
  if (Array.isArray(stored) && stored.length) return stored
  return (props.meta?.tools || []).map((name) => ({ kind: 'tool', name, args: null, ok: null, result: '' }))
})

const parts = computed(() => {
  if (!steps.value.length) return [{ kind: 'text', text: props.content }]
  const spoken = steps.value.some((step) => step.kind === 'text' && step.text.trim())
  return spoken ? steps.value : [...steps.value, { kind: 'text', text: props.content }]
})
const groupedParts = computed(() => props.meta.chat_activity ? groupChatActivity(parts.value) : groupToolCalls(parts.value))
const latestToolGroup = computed(() => groupedParts.value.findLast((part) => part.kind === 'tool-group'))
const latestActivity = computed(() => groupedParts.value.findLast(part => part.kind === 'activity'))
const recentCounts = computed(() => {
  const counts = new Map()
  let remaining = 2
  if (props.live) for (const part of groupedParts.value.toReversed()) {
    if (!remaining) break
    if (part.kind !== 'activity') continue
    const count = Math.min(remaining, part.steps.length)
    counts.set(part.id, count)
    remaining -= count
  }
  return counts
})
const phaseLabels = {
  model: 'Waiting for the model…',
  thinking: 'Thinking…',
  tool_input: 'Preparing a tool call…',
  reply: 'Starting the response…'
}
const statusItems = computed(() => {
  const starting = props.meta.chat_activity && !steps.value.length
  if (!starting) return props.status ? [{ label: props.status }] : []
  const phase = props.meta.timing?.active
  const worktrees = props.meta.timing?.worktrees
  const items = props.launchLabel ? [{ label: props.launchLabel, done: true }] : []
  if (worktrees === 'ready') items.push({ label: 'Project worktrees ready', done: true })
  const phaseLabel = worktrees === 'preparing' ? 'Preparing project worktrees…' : phaseLabels[phase] || 'Starting…'
  items.push({ label: props.status || phaseLabel })
  return items
})
// Copy the whole answer, including narration between tool groups, as Markdown.
// Tool arguments/results and UI status labels are not part of the answer.
const responseText = computed(() => [
  ...parts.value.filter((part) => part.kind === 'text').map((part) => part.text),
  error.value
].filter((text) => text.trim()).join('\n\n'))
const { copy, copyStatus } = useCopyStatus()

const hasTools = computed(() => steps.value.some((step) => step.kind === 'tool'))
const origin = computed(() => messageOrigin(props.meta, props.role))
const workflowAppResult = computed(() => !steps.value.length && props.meta.apps?.length > 0 && origin.value?.kind === 'workflow' && origin.value.relation === 'result')
// The backend folds a failure into the body too, so only add it when it is new.
const error = computed(() => {
  const detail = props.meta?.error || ''
  return detail && !props.content.includes(detail) ? detail : ''
})
const time = computed(() => shortTime(props.createdAt))
</script>

<style scoped>
.bubble__sender { display: flex; align-items: center; gap: 8px; min-width: 0; margin-bottom: 12px; color: var(--text-muted); font-size: 0.75rem; }
.bubble__sender-avatar { --agent-avatar-size: 24px; }
.bubble__sender-avatar :deep(.agent-avatar__initials) { white-space: nowrap; font-size: .57rem; }
.bubble__sender-name { min-width: 0; font-weight: 600; }
.bubble__sender-source { display: inline-flex; align-items: center; gap: 3px; flex: none; margin-left: 4px; color: var(--text-dim); font-size: 0.6875rem; text-decoration: none; }
.bubble__sender-source:hover { color: var(--accent); }
.bubble__sender-source .material-icons { font-size: 0.8125rem; }
.bubble__images { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 6px; }
.msg {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  margin-bottom: var(--space-5);
}

.msg--user {
  flex-direction: row-reverse;
}

.bubble {
  max-width: 86%;
  padding: var(--space-3) var(--space-4);
  font-size: var(--chat-font-size);
  border-radius: var(--radius-lg);
  overflow-wrap: anywhere;
}

.msg--user .bubble {
  max-width: min(86%, var(--measure-reading));
  background: var(--bubble-out);
  border-bottom-right-radius: var(--radius-xs);
  color: var(--bubble-text);
}

.msg--assistant {
  flex-direction: column;
  align-items: stretch;
  gap: 4px;
}

.msg--assistant .bubble {
  min-width: 0;
  max-width: 100%;
  padding: 9px 0;
  background: transparent;
  border: 0;
  border-radius: 0;
}

.msg--workflow-activity { margin-bottom: 18px; }
.msg--workflow-activity .bubble { padding-block: 4px; }
.msg--workflow-activity :deep(.message-origin) { margin-bottom: 6px; }
.bubble--wide {
  max-width: 92%;
}

.msg__time {
  flex: none;
  padding-bottom: 3px;
  color: var(--text-dim);
  font-size: 0.6875rem;
}

.msg__delivery {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  margin-left: 4px;
}

.msg__delivery .material-icons,
.msg__sent {
  font-size: 0.8125rem;
  vertical-align: middle;
}

.msg__sent {
  color: var(--accent);
}

.msg__delivery--failed {
  color: var(--danger);
}

.msg__delivery .btn {
  width: 22px;
  height: 22px;
  min-width: 22px;
  padding: 0;
}

.bubble__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.bubble__diagnostic { min-height: 32px; }

.bubble__actions .material-icons {
  font-size: 0.9375rem;
}

.bubble__copy-status:not(:empty) {
  margin-top: 4px;
  color: var(--text-muted);
}

.bubble__error {
  margin-top: 6px;
  color: var(--danger);
}

.bubble__recovery { margin: 8px 0; }
.bubble__recovery .material-icons { font-size: 0.875rem; }

.bubble__recovery--details {
  display: block;
  color: var(--text-muted);
}

.bubble__recovery-summary {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  width: fit-content;
  max-width: 100%;
  list-style: none;
  cursor: pointer;
}

.bubble__recovery-summary::-webkit-details-marker {
  display: none;
}

.bubble__recovery-summary:hover {
  color: var(--text);
}

.bubble__recovery-summary .material-icons {
  flex: none;
  margin-top: 2px;
}

.bubble__recovery-text {
  min-width: 0;
}

.bubble__recovery-chevron {
  transition: transform 0.15s ease;
}

.bubble__recovery--details[open] > .bubble__recovery-summary .bubble__recovery-chevron {
  transform: rotate(90deg);
}

.bubble__recovery-detail {
  margin: 6px 0 2px 20px;
  padding: 8px 10px;
  border-radius: var(--radius-xs);
  background: var(--surface-subtle, var(--surface-2, rgba(127, 127, 127, 0.08)));
  color: var(--text-muted);
  font-family: var(--font-mono, monospace);
  font-size: 0.75rem;
  line-height: 1.45;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.bubble__recovery:not(.bubble__recovery--details) {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--text-muted);
}

@media (max-width: 480px) {
  .msg--user {
    position: relative;
    display: block;
    margin-bottom: 28px;
    text-align: right;
  }

  .msg--user .bubble {
    display: inline-block;
    max-width: 86%;
    text-align: left;
  }

  .msg--user .msg__time {
    position: absolute;
    top: calc(100% + 3px);
    right: 0;
    padding: 0;
  }
}

</style>
