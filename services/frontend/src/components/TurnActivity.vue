<template>
  <div v-if="rows.length || phase" class="turn-activity">
    <component :is="rows.length ? 'button' : 'div'" ref="heading" class="turn-activity__heading"
      :type="rows.length ? 'button' : undefined" :role="rows.length ? undefined : 'status'"
      :aria-expanded="rows.length ? open : undefined" :aria-controls="rows.length ? historyId : undefined"
      @click="toggle">
      <svg class="turn-activity__indicator" viewBox="0 0 24 24" aria-hidden="true">
        <rect x="3" y="3" width="18" height="18" rx="5" fill="none" stroke="currentColor" stroke-width="2" />
        <circle v-if="live && (current || pending)" cx="12" cy="12" r="4" fill="currentColor" />
      </svg>
      <span>{{ label }}</span>
      <span v-if="failed" class="turn-activity__failure">{{ failed }} failed</span>
      <span v-if="rows.length" class="material-icons turn-activity__chevron" aria-hidden="true">{{ open ? 'expand_more' : 'chevron_right' }}</span>
    </component>
    <div :id="historyId" ref="history" v-show="open">
      <template v-if="open">
        <ActivityTiming v-if="timing" :timing="timing" :live="live" />
        <template v-for="(row, index) in rows" :key="keys[index]">
          <ToolCall v-if="row.kind === 'tool'" :step="row" :live="live" />
          <details v-else class="turn-activity__note-card">
            <summary>
              <span class="material-icons turn-activity__chevron" aria-hidden="true">chevron_right</span>
              <span><span v-if="notes[index].title" class="sr-only">Model notes: </span>{{ notes[index].title || 'Model notes' }}</span>
            </summary>
            <p>{{ notes[index].body }}</p>
          </details>
        </template>
      </template>
    </div>
    <div v-if="live && !open && recent.length" ref="preview" class="turn-activity__recent" aria-label="Latest activity">
      <div v-for="index in recent" :key="keys[index]" :data-activity-key="keys[index]">
        <ToolCall v-if="rows[index].kind === 'tool'" :step="rows[index]" live compact />
        <p v-else class="turn-activity__note-stream"><span class="turn-activity__note-label">Model notes</span>{{ notes[index].body }}</p>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, ref, useId, watch } from 'vue'
import { isToolPending, splitModelNote } from '../timeline'
import ActivityTiming from './ActivityTiming.vue'
import ToolCall from './ToolCall.vue'

const props = defineProps({
  rows: { type: Array, required: true },
  timing: { type: Object, default: null },
  live: Boolean,
  current: Boolean,
  recentCount: { type: Number, default: 0 },
  phase: { type: String, default: '' }
})
const open = ref(false)
const heading = ref(null)
const history = ref(null)
const preview = ref(null)
const historyId = useId()
const keys = computed(() => props.rows.map((row, index) => `${row.kind}-${row.id || index}`))
const notes = computed(() => props.rows.map(row => row.kind === 'model-note' ? splitModelNote(row.text) : null))
const pending = computed(() => props.rows.some(isToolPending))
const failed = computed(() => props.rows.filter(row => row.kind === 'tool' && row.ok === false).length)
const recent = computed(() => Array.from({ length: props.recentCount }, (_, index) => props.rows.length - props.recentCount + index))
const earlier = computed(() => props.rows.length - recent.value.length)
const label = computed(() => {
  const count = props.rows.length
  if (!count) return props.phase
  if (props.live && recent.value.length) return earlier.value ? `Activity (${earlier.value} earlier)` : 'Activity'
  return `Activity · ${count} ${count === 1 ? 'step' : 'steps'}`
})
function toggle () {
  if (props.rows.length) open.value = !open.value
}

// A streaming update can fold away the row being inspected with the keyboard.
watch(() => [props.live, recent.value.map(index => keys.value[index])], ([live, visible]) => {
  const focused = document.activeElement
  const key = preview.value?.contains(focused) && focused.closest('[data-activity-key]')?.dataset.activityKey
  const losingFocus = (!live && history.value?.contains(focused)) || (key && (!live || !visible.includes(key)))
  if (!live) open.value = false
  if (losingFocus) nextTick(() => heading.value?.focus())
}, { flush: 'pre' })
</script>

<style scoped>
.turn-activity { margin: 6px 0; min-width: 0; }
.turn-activity__heading {
  display: flex; align-items: flex-start; gap: 6px; min-height: 34px; max-width: 100%; padding: 6px 0;
  border: 0; border-radius: var(--radius-xs); background: transparent; color: var(--text-muted);
  font: inherit; font-size: .8125rem; line-height: 1.21875rem; text-align: left;
}
button.turn-activity__heading { cursor: pointer; }
button.turn-activity__heading:hover { color: var(--text); }
.turn-activity__indicator { flex: none; width: .75rem; height: .75rem; margin-top: calc((1lh - .75rem) / 2); color: var(--accent-hover); }
.turn-activity__indicator rect { opacity: .55; }
.turn-activity__indicator circle { animation: turn-pulse 1.25s ease-in-out infinite; }
:global(:root[data-tool-indicator-animation='false']) .turn-activity__indicator circle { animation: none; }
@keyframes turn-pulse { 50% { opacity: .25; } }
.turn-activity__chevron { display: grid; place-items: center; flex: none; width: 1rem; height: 1lh; font-size: 1rem; line-height: inherit; }
.turn-activity__failure { color: var(--danger); flex: none; }
.turn-activity__note-stream { margin: 3px 0 6px; white-space: pre-wrap; overflow-wrap: anywhere; color: var(--session-color, var(--text-muted)); line-height: 1.55; font-size: .875em; }
.turn-activity__note-label { margin-right: 8px; font-size: .78em; font-weight: 600; white-space: nowrap; }
.turn-activity__note-card { margin: 6px 0; border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-panel); }
.turn-activity__note-card summary {
  display: flex; gap: 6px; padding: 8px 10px; list-style: none; cursor: pointer;
  border-radius: inherit; font-size: .8125rem; color: var(--session-color, var(--text-muted)); overflow-wrap: anywhere;
}
.turn-activity__note-card summary::-webkit-details-marker { display: none; }
.turn-activity__note-card summary:hover { background: var(--surface-hover); }
.turn-activity__note-card[open] .turn-activity__chevron { transform: rotate(90deg); }
.turn-activity__note-card p { margin: 0; padding: 0 12px 10px 32px; white-space: pre-wrap; overflow-wrap: anywhere; font-size: .8125rem; color: var(--text-muted); }
@media (prefers-reduced-motion: reduce) { .turn-activity__indicator circle { animation: none; } }
</style>
