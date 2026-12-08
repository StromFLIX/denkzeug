<template>
  <section class="run-call" :class="[`run-call--${appearance.kind}`, { 'run-call--live': call.state === 'Running' }]"
    :aria-label="`${call.name} ${call.kind}`">
    <div class="run-call__head">
      <span class="run-call__symbol material-icons" aria-hidden="true">{{ appearance.icon }}</span>
      <div class="run-call__identity">
        <strong>{{ appearance.label }}</strong>
        <span class="run-call__agent"><AgentAvatar :agent="agent" />{{ call.name }}</span>
      </div>
      <span class="chip run-call__status" :class="status.tone">
        <span class="material-icons" aria-hidden="true">{{ status.icon }}</span>{{ call.state }}
      </span>
    </div>
    <div class="run-call__body">
      <p>{{ call.summary }}</p>
      <RouterLink v-if="call.chat_id" class="run-call__link" :to="destination" :aria-label="`${call.kind === 'recall' ? 'Open existing' : 'Open'} ${call.name} chat`">
        {{ appearance.action }}<span class="material-icons" aria-hidden="true">chevron_right</span>
      </RouterLink>
    </div>
  </section>
</template>

<script setup>
import { computed } from 'vue'
import AgentAvatar from './AgentAvatar.vue'
import { store } from '../store'
const { call } = defineProps({ call: { type: Object, required: true } })
const destination = computed(() => ({
  path: `/chats/${encodeURIComponent(call.chat_id)}`,
  hash: call.turn_id ? `#message-${call.turn_id}` : ''
}))
const agent = computed(() => ({ ...store.catalog.agents?.find(agent => agent.id === call.agent_id), id: call.agent_id, name: call.name }))
const appearance = computed(() => ({
  repair: { kind: 'repair', icon: 'build', label: 'Self-healing', action: 'Open repair chat' },
  recall: { kind: 'recall', icon: 'history', label: 'Recall', action: 'Open existing chat' }
})[call.kind] || { kind: 'agent', icon: 'call_split', label: 'Agent call', action: 'Open agent chat' })
const status = computed(() => ({
  Running: { tone: 'chip--accent', icon: 'autorenew' },
  Completed: { tone: 'chip--success', icon: 'check_circle_outline' },
  Failed: { tone: 'chip--danger', icon: 'error_outline' },
  Queued: { tone: '', icon: 'schedule' }
})[call.state] || { tone: '', icon: 'info_outline' })
</script>

<style scoped>
.run-call {
  --call-color: var(--accent);
  --call-mark: color-mix(in srgb, var(--call-color) 64%, var(--border));
  --call-tint: color-mix(in srgb, var(--call-color) 8%, var(--surface-panel));
  max-width: 660px; margin: 9px 0 2px; overflow: hidden; font-size: .75rem;
  border: 1px solid var(--border); border-inline-start: 3px solid var(--call-mark);
  border-radius: var(--radius-md); background: var(--surface-panel);
}
.run-call--repair { --call-color: var(--warning); }
.run-call--recall { --call-color: var(--session-color); }
.run-call--live { --call-mark: var(--call-color); border-block-color: color-mix(in srgb, var(--call-color) 44%, var(--border)); border-inline-end-color: color-mix(in srgb, var(--call-color) 44%, var(--border)); }
.run-call__head { display: flex; gap: 11px; padding: 9px 13px; align-items: center; background: var(--call-tint); }
.run-call__symbol { display: grid; place-items: center; flex: none; width: 34px; height: 34px; border-radius: var(--radius-sm); font-size: 19px; color: var(--call-color); background: color-mix(in srgb, var(--call-color) 11%, var(--surface-panel)); }
.run-call__identity { flex: 1; min-width: 0; display: grid; gap: 3px; line-height: 1.2; }
.run-call__identity strong { font-size: .775rem; font-weight: 660; }
.run-call__agent { display: flex; align-items: center; gap: 5px; color: var(--text-muted); font-size: .625rem; line-height: 1.2; --agent-avatar-size: 17px; }
.run-call__agent :deep(.agent-avatar__initials) { white-space: nowrap; font-size: .425rem; }
.run-call__status { display: inline-flex; align-items: center; gap: 4px; flex: none; white-space: nowrap; font-size: .60rem; }
.run-call__status .material-icons { font-size: .73rem; }
.run-call--live .run-call__status .material-icons { animation: call-pulse 1.8s ease-in-out infinite; }
@keyframes call-pulse { 50% { opacity: .35; } }
:global(:root[data-tool-indicator-animation='false']) .run-call__status .material-icons { animation: none; }
@media (prefers-reduced-motion: reduce) { .run-call--live .run-call__status .material-icons { animation: none; } }
.run-call__body { display: flex; align-items: center; justify-content: space-between; gap: 4px 13px; padding: 5px 13px 5px 12px; }
.run-call__body p { margin: 0; color: var(--text); line-height: 1.5; }
.run-call__link { display: inline-flex; flex: none; align-items: center; gap: 3px; min-height: 33px; color: var(--accent); font-size: .65rem; font-weight: 650; text-decoration: none; white-space: nowrap; }
.run-call__link:hover { text-decoration: underline; }
.run-call__link:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.run-call__link .material-icons { font-size: .8rem; }
@media (max-width: 760px) {
  .run-call__head { gap: 8px; padding-inline: 9px; }
  .run-call__body { display: grid; gap: 0; padding: 8px 10px 0; }
  .run-call__link { justify-self: end; min-height: 44px; }
}
</style>
