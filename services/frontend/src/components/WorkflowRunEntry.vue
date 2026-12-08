<template>
  <article class="chat-run" :class="{ 'chat-run--live': run.live, 'chat-run--failed': failed }" :aria-label="`${title} activity`">
    <details ref="activity" :open="expanded" @toggle="rememberToggle">
      <summary :id="run.attempts[0].startMessage && `message-${run.attempts[0].startMessage.id}`" class="chat-run__head">
        <span class="chat-run__icon material-icons" aria-hidden="true">account_tree</span>
        <span class="chat-run__identity">
          <strong>{{ title }}</strong>
          <span class="chat-run__timing">{{ timing }}</span>
        </span>
        <span class="chat-run__status" :class="`chat-run__status--${failed ? 'failed' : run.status}`" role="status">
          <span class="chat-run__dot" aria-hidden="true"></span>{{ label }}
        </span>
        <span class="chat-run__chevron material-icons" aria-hidden="true">chevron_right</span>
      </summary>
      <div class="chat-run__body">
        <section v-if="failed" class="chat-run__outcome" aria-label="Final outcome">
          <strong>{{ terminalLabel }}</strong>
          <p>{{ failureSummary(run.latest.result) || 'No final output was delivered. See the run history for details.' }}</p>
        </section>
        <div v-else-if="run.live" class="chat-run__progress">
          <p v-if="run.latest.draft && !run.latest.result && run.status !== 'healing'" class="caption dim">Partial output · Not final</p>
          <MarkdownBody v-if="run.latest.draft && !run.latest.result && run.status !== 'healing'" :id="`message-${run.latest.draft.id}`" tabindex="-1" :text="run.latest.draft.content" />
          <p v-else class="caption dim">{{ liveSummary }}</p>
        </div>
        <ol class="chat-run__attempts" aria-label="Run attempts">
          <li v-for="attempt in run.attempts" :key="attempt.id">
            <div class="chat-run__attempt" :id="attempt.startMessage && attempt !== run.attempts[0] ? `message-${attempt.startMessage.id}` : undefined" tabindex="-1">
              <strong>Attempt {{ attempt.number }}<template v-if="attempt.status && !['running', 'started'].includes(attempt.status)"> · {{ readable(attempt.status) }}</template></strong>
              <span v-if="timeRange(attempt.startedAt, attempt.endedAt)" class="caption dim">{{ timeRange(attempt.startedAt, attempt.endedAt) }}</span>
              <RouterLink :to="runLink(attempt.id, 'Timings')" :aria-label="`Attempt ${attempt.number} history`">History ↗</RouterLink>
            </div>
            <template v-for="item in attempt.timeline" :key="item.message.id">
              <details v-if="item.kind === 'error'" :id="`message-${item.message.id}`" class="chat-run__diagnostics" tabindex="-1">
                <summary>Error details</summary>
                <MarkdownBody :text="item.message.content" />
              </details>
              <div v-else :id="`message-${item.message.id}`" class="chat-run__call" tabindex="-1">
                <WorkflowCallCard :call="item.message.meta.workflow_call" />
              </div>
            </template>
          </li>
        </ol>
        <footer class="chat-run__footer">
          <span class="caption dim">{{ counts }}</span>
          <RouterLink :to="runLink(run.latest.id, 'Flow')">Run graph ↗</RouterLink>
        </footer>
      </div>
    </details>
  </article>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { failureSummary } from '../workflow-chat'
import MarkdownBody from './MarkdownBody.vue'
import WorkflowCallCard from './WorkflowCallCard.vue'

const props = defineProps({ run: { type: Object, required: true } })
const activity = ref(null)
const expanded = ref(false)
const failed = computed(() => ['failed', 'timed_out', 'terminated', 'canceled', 'cancelled'].includes(props.run.status))
// Reset on lifecycle boundaries and retry admission, not on each streaming update.
watch([() => props.run.live, failed, () => props.run.latest.id], ([live, hasFailure]) => {
  if (!live && !hasFailure && activity.value?.contains(document.activeElement)) {
    activity.value.firstElementChild?.focus({ preventScroll: true })
  }
  expanded.value = live || hasFailure
}, { immediate: true })
function rememberToggle () { expanded.value = Boolean(activity.value?.open) }

const readable = value => value.replaceAll('_', ' ')
const terminalLabel = computed(() => `Run ${readable(props.run.status)}`)
const label = computed(() => {
  const { status, latest } = props.run
  if (status === 'running' && latest.number > 1) return 'Retrying'
  if (status === 'healing') return 'Self-healing'
  const text = readable(status)
  return text[0].toUpperCase() + text.slice(1)
})
const title = computed(() => ({ schedule: 'Scheduled run', manual: 'Manual run', agent: 'Agent-started run', webhook: 'Webhook run' })[props.run.trigger] || 'Workflow run')
const clock = seconds => Number.isFinite(seconds) ? new Date(seconds * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : ''
const timeRange = (start, end) => [clock(start), clock(end)].filter(Boolean).join(' – ')
const day = seconds => Number.isFinite(seconds) ? new Date(seconds * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' }) : ''
const timing = computed(() => {
  const { live, startedAt, endedAt, workflow } = props.run
  if (!startedAt) return workflow
  const start = `${day(startedAt)}, ${clock(startedAt)}`
  if (live) return `Started ${start}`
  if (!endedAt) return start
  const end = day(startedAt) === day(endedAt) ? clock(endedAt) : `${day(endedAt)}, ${clock(endedAt)}`
  return `${start} – ${end}`
})
const liveSummary = computed(() => {
  const { status, latest } = props.run
  if (status === 'healing') return 'The last attempt failed. Self-healing is in progress.'
  if (status === 'finishing') return 'Saving the workflow result…'
  const calls = latest.calls.filter(message => ['Running', 'Queued'].includes(message.meta.workflow_call.state))
  if (calls.length === 1) {
    const call = calls[0].meta.workflow_call
    return call.state === 'Queued' ? `${call.name} is queued.` : `${call.name} is working.`
  }
  if (calls.length > 1) return `${calls.length} agent calls are in progress.`
  return latest.number > 1 ? 'The workflow is retrying after self-healing.' : 'The workflow is running.'
})
const counts = computed(() => {
  const n = props.run.attempts.length
  const repairs = props.run.attempts.flatMap(a => a.calls).filter(m => m.meta.workflow_call.kind === 'repair').length
  return `${n} ${n === 1 ? 'attempt' : 'attempts'}${repairs ? `, ${repairs} ${repairs === 1 ? 'repair' : 'repairs'}` : ''}`
})
const runLink = (id, tab) => ({ path: `/runs/${encodeURIComponent(id)}`, query: { tab } })
</script>

<style scoped>
.chat-run { margin: 0 0 10px; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-panel); }
.chat-run--live { border-color: color-mix(in srgb, var(--accent) 42%, var(--border)); }
.chat-run__head { list-style: none; cursor: pointer; display: flex; gap: 10px; align-items: center; padding: 9px 12px; min-height: 48px; border-radius: var(--radius-md); }
.chat-run__head::-webkit-details-marker { display: none; }
.chat-run__head:hover { background: var(--surface-hover); }
.chat-run__identity { min-width: 0; flex: 1; display: grid; gap: 2px; font-size: .79rem; overflow-wrap: anywhere; }
.chat-run__timing { color: var(--text-muted); font-size: .65rem; font-variant-numeric: tabular-nums; }
.chat-run__icon { background: var(--warning-soft); color: var(--workflow-color); border-radius: var(--radius-sm); width: 30px; height: 30px; display: grid; place-items: center; flex: none; font-size: 17px; }
.chat-run__chevron { color: var(--text-muted); font-size: 17px; flex: none; }
details[open] > summary .chat-run__chevron { transform: rotate(90deg); }
.chat-run__status { display: inline-flex; gap: 6px; align-items: center; padding: 3px 8px; border-radius: var(--radius-pill); color: var(--accent); background: var(--accent-soft); font-size: .62rem; font-weight: 650; flex: none; }
.chat-run__status--completed { color: var(--success); background: var(--success-soft); }
.chat-run__status--failed { color: var(--danger); background: var(--danger-soft); }
.chat-run__status--healing { color: var(--warning); background: var(--warning-soft); }
.chat-run__dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; position: relative; }
.chat-run--live .chat-run__dot::after { content: ''; position: absolute; inset: -3px; border: 1px solid currentColor; border-radius: 50%; animation: run-pulse 1.8s ease-in-out infinite; }
@keyframes run-pulse { 0%, 100% { opacity: .8; transform: scale(.8); } 50% { opacity: .2; transform: scale(1.35); } }
:global(:root[data-tool-indicator-animation='false']) .chat-run__dot::after { animation: none; }
@media (prefers-reduced-motion: reduce) { .chat-run--live .chat-run__dot::after { animation: none; } }
.chat-run__body { padding: 0 12px; }
.chat-run__outcome, .chat-run__progress { border-radius: var(--radius-sm); padding: 9px 11px; margin: 2px 0 12px; background: var(--accent-soft); }
.chat-run__outcome { background: var(--danger-soft); font-size: .75rem; overflow-wrap: anywhere; }
.chat-run__outcome strong { color: var(--danger); }
.chat-run__outcome p, .chat-run__progress p { margin: 2px 0 0; }
.chat-run__attempts { list-style: none; margin: 0 0 4px 8px; padding: 0 0 0 14px; border-inline-start: 1px solid var(--border); }
.chat-run__attempts > li { position: relative; padding-block: 4px 8px; }
.chat-run__attempts > li::before { content: ''; position: absolute; inset-inline-start: -18px; top: 13px; width: 7px; height: 7px; border: 1px solid var(--accent); border-radius: 50%; background: var(--surface-panel); }
.chat-run__attempt { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 9px; font-size: .74rem; }
.chat-run__attempt a { margin-inline-start: auto; }
.chat-run__footer { display: flex; justify-content: space-between; gap: 8px; align-items: center; border-top: 1px solid var(--border); min-height: 38px; }
.chat-run__attempt a, .chat-run__footer a { color: var(--accent); font-size: .66rem; font-weight: 650; }
.chat-run__diagnostics { font-size: .72rem; color: var(--text-muted); margin: 4px 0; overflow-wrap: anywhere; }
.chat-run__diagnostics summary { cursor: pointer; width: fit-content; }
.chat-run__call :deep(.run-call) { max-width: none; }
@media (max-width: 480px) {
  .chat-run__head { gap: 6px; padding-inline: 8px; }
  .chat-run__body { padding-inline: 8px; }
  .chat-run__attempt a, .chat-run__footer a { display: inline-flex; align-items: center; min-height: 36px; }
}
</style>
