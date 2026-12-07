<template>
  <div class="semantic-map" aria-label="Workflow step map">
    <div v-for="{ step, depth } in visible" :key="step.id" class="semantic-row" :style="{ '--depth': Math.min(depth, 4) }">
      <button v-if="parents.has(step.id)" class="btn btn--icon" :aria-label="`${closed.has(step.id) ? 'Expand' : 'Collapse'} ${step.title}`" :aria-expanded="!closed.has(step.id)" @click="toggle(step.id)"><span class="material-icons" aria-hidden="true">{{ closed.has(step.id) ? 'chevron_right' : 'expand_more' }}</span></button>
      <span v-else class="semantic-bullet" aria-hidden="true">•</span>
      <button class="semantic-step" :aria-pressed="selected === step.id" @click="$emit('select', step.id)">
        <span><strong>{{ step.title }}</strong><small>{{ step.branch || labels[step.kind] || step.kind }}<template v-if="step.after?.length > 1"> · {{ step.after.length }} dependencies</template></small></span>
        <span v-if="observations" class="caption muted">{{ summary(step) }}</span>
      </button>
    </div>
  </div>
</template>
<script setup>
import { computed, ref } from 'vue'
import { activeExecution, failedExecution } from '../run-timing'
import { branchStatus } from '../workspace-map'
const props = defineProps({ steps: { type: Array, required: true }, selected: String, observations: Map, incomplete: Boolean })
defineEmits(['select'])
const labels = { activity: 'Activity', agent: 'Agent call', group: 'Group', transform: 'Transform', decision: 'Decision', child: 'Child workflow', timer: 'Timer' }
const closed = ref(new Set())
const byId = computed(() => new Map(props.steps.map(step => [step.id, step])))
const parents = computed(() => new Set(props.steps.map(step => step.parent).filter(Boolean)))
const visible = computed(() => props.steps.flatMap(step => {
  let depth = 0, parent = step.parent
  while (parent && depth < props.steps.length) {
    if (closed.value.has(parent)) return []
    depth++
    parent = byId.value.get(parent)?.parent
  }
  return [{ step, depth }]
}))
function toggle (id) { const next = new Set(closed.value); if (next.has(id)) next.delete(id); else next.add(id); closed.value = next }
function summary (step) {
  const rows = props.observations.get(step.id) || []
  if (!rows.length) return branchStatus(step, props.observations) || (props.incomplete ? 'Unknown' : 'Not observed')
  const failures = rows.filter(row => failedExecution(row.node.status) || row.node.reported_outcome).length
  if (failures) return `${failures} of ${rows.length} need attention`
  if (rows.some(row => activeExecution(row.node.status))) return `${rows.length} recorded · active`
  return rows.length === 1 ? (rows[0].node.status || 'recorded').replaceAll('_', ' ') : `${rows.length} recorded`
}
</script>
<style scoped>
.semantic-map { padding: 10px; }
.semantic-row { display: flex; align-items: center; margin-inline-start: calc(var(--depth) * min(15px, 3vw)); border-bottom: 1px solid var(--border); }
.semantic-row > .btn, .semantic-bullet { flex: 0 0 38px; text-align: center; color: var(--text-muted); }
.semantic-step { width: 100%; text-align: start; display: flex; align-items: center; justify-content: space-between; gap: 8px; min-height: 48px; border: 0; background: none; color: var(--text); padding: 7px 9px; border-radius: var(--radius-sm); overflow-wrap: anywhere; }
.semantic-step:hover { background: var(--surface-hover); }
.semantic-step[aria-pressed=true] { background: var(--accent-soft); color: var(--accent); }
.semantic-step strong { font-size: .77rem; }
.semantic-step small { display: block; font-size: .63rem; color: var(--text-muted); }
.semantic-step > :last-child:not(:first-child) { text-align: end; }
</style>
