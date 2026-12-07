<template>
  <div class="workspace-editor">
    <div class="workspace-editor__map">
      <div class="workspace-editor__toolbar"><p class="caption muted">Definition · Revision {{ workspace.revision.slice(0, 8) }}</p><button v-if="wide" class="btn btn--outline btn--sm" @click="canvas = !canvas">{{ canvas ? 'Steps list' : 'Show map' }}</button></div>
      <WorkflowGraph v-if="wide && canvas" :graph="mapGraph" :inspection-selection="selectedId" @inspect="select" />
      <WorkflowStepMap v-else :steps="workspace.steps" :selected="selectedId" @select="select" />
    </div>
    <section v-if="selected" class="workspace-editor__fields" aria-label="Step settings">
      <h2>{{ selected.title }}</h2>
      <p v-if="!Object.keys(selected.fields).length" class="caption muted">No editable settings. This step is controlled by the workflow code.</p>
      <p v-else-if="!editable" class="caption muted">Edit workflow settings on desktop with an administrator account.</p>
      <template v-else>
        <p class="caption muted">These settings apply to future runs. Existing run snapshots are unchanged.</p>
        <fieldset :disabled="busy" v-for="(field, key) in selected.fields" :key="`${selected.id}/${key}`">
          <legend>{{ field.title }}</legend>
          <p v-if="field.description" class="caption muted">{{ field.description }}</p>
          <label>Value source<select class="field" :aria-label="`${field.title} source`" :value="binding(key).source" @change="changeSource(key, field, $event.target.value)">
            <option value="default">Workflow code{{ field.default == null ? '' : ` (${field.default})` }}</option><option value="literal">Fixed value</option>
            <option v-if="inputsFor(field).length" value="input">Workflow input</option><option v-if="dependencies.length" value="output">Earlier step output</option>
          </select></label>
          <template v-if="binding(key).source === 'literal'">
            <label v-if="field.type === 'agent'">Saved agent<select class="field" :value="binding(key).value" @change="set(key, { source: 'literal', value: $event.target.value })"><option value="">Choose an agent</option><option v-for="agent in agents" :key="agent.id" :value="agent.id">{{ agent.name }}</option></select></label>
            <label v-else-if="field.type === 'integer'">{{ field.title }}<input class="field" type="number" step="1" :min="field.minimum" :max="field.maximum" :value="binding(key).value" @input="set(key, { source: 'literal', value: $event.target.value === '' ? null : Number($event.target.value) })" /></label>
            <label v-else-if="field.type === 'boolean'"><input type="checkbox" :checked="binding(key).value" @change="set(key, { source: 'literal', value: $event.target.checked })" /> {{ field.title }}</label>
            <label v-else>{{ field.title }}<textarea class="field" :rows="field.type === 'string' ? 4 : 6" :value="raw[key] ?? (field.type === 'string' ? binding(key).value : JSON.stringify(binding(key).value, null, 2))" @input="literal(key, field, $event.target.value)" /></label>
          </template>
          <label v-else-if="binding(key).source === 'input'">Workflow input<select class="field" :value="binding(key).key" @change="set(key, { source: 'input', key: $event.target.value })"><option v-for="[name, input] in inputsFor(field)" :key="name" :value="name">{{ input.title || name }}</option></select></label>
          <template v-else-if="binding(key).source === 'output'">
            <label>Earlier step<select class="field" :value="binding(key).step" @change="set(key, { ...binding(key), step: $event.target.value })"><option v-for="step in dependencies" :key="step.id" :value="step.id">{{ step.title }}</option></select></label>
            <label>Output path (optional, e.g. output.summary)<input class="field" :value="(binding(key).path || []).join('.')" @input="set(key, { ...binding(key), path: $event.target.value.split('.').filter(Boolean).map(part => /^\d+$/.test(part) ? Number(part) : part) })" /></label>
          </template>
          <p v-if="invalid[key]" class="caption" role="alert">Enter valid JSON.</p>
        </fieldset>
        <p v-if="error" class="caption" role="alert">{{ error }}</p>
        <div v-if="preview !== null" class="workspace-editor__review"><h3>Review changes</h3><pre class="code">{{ preview || 'No changes' }}</pre></div>
        <button v-if="changed && preview === null" class="btn btn--primary" :disabled="busy || invalidCount > 0" @click="submit(false)">Review changes</button>
        <button v-else-if="preview" class="btn btn--primary" :disabled="busy" @click="submit(true)">Publish revision</button>
      </template>
    </section>
  </div>
</template>
<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from '../api'
import WorkflowStepMap from './WorkflowStepMap.vue'
import WorkflowGraph from './WorkflowGraph.vue'
import { workspaceCanvas } from '../workspace-map'
const props = defineProps({ workspace: { type: Object, required: true }, workflow: String, inputs: Object, admin: Boolean })
const emit = defineEmits(['published'])
const selectedId = ref(props.workspace.steps.find(step => Object.keys(step.fields).length)?.id || props.workspace.steps[0]?.id)
const selected = computed(() => props.workspace.steps.find(step => step.id === selectedId.value))
const canvas = ref(false)
const mapGraph = computed(() => workspaceCanvas(props.workspace.steps))
function select (id) { if (!busy.value) selectedId.value = id }
const overrides = ref(JSON.parse(JSON.stringify(props.workspace.overrides || {})))
const preview = ref(null), error = ref(''), busy = ref(false), raw = ref({}), invalid = ref({}), agents = ref([])
const desktop = window.matchMedia('(min-width: 751px)')
const wide = ref(desktop.matches)
function resize () { wide.value = desktop.matches }
onMounted(() => desktop.addEventListener('change', resize))
onUnmounted(() => desktop.removeEventListener('change', resize))
const editable = computed(() => wide.value && props.admin)
const changed = computed(() => JSON.stringify(overrides.value) !== JSON.stringify(props.workspace.overrides || {}))
const invalidCount = computed(() => Object.keys(invalid.value).length)
const binding = key => overrides.value[selectedId.value]?.[key] || { source: 'default' }
const inputsFor = field => Object.entries(props.inputs?.properties || {}).filter(([, spec]) => spec.type === (field.type === 'agent' ? 'string' : field.type))
const dependencies = computed(() => {
  const ids = new Set(), pending = [...(selected.value?.after || [])]
  while (pending.length) { const id = pending.pop(); if (ids.has(id)) continue; ids.add(id); pending.push(...(props.workspace.steps.find(step => step.id === id)?.after || [])) }
  return props.workspace.steps.filter(step => ids.has(step.id))
})
watch(editable, async value => { if (value) try { agents.value = (await api.agents()).agents || [] } catch { agents.value = [] } }, { immediate: true })
watch(selectedId, () => { raw.value = {}; invalid.value = {} })
function set (key, value) {
  const fields = { ...overrides.value[selectedId.value] }
  if (value.source === 'default') delete fields[key]; else fields[key] = value
  if (Object.keys(fields).length) overrides.value[selectedId.value] = fields; else delete overrides.value[selectedId.value]
  preview.value = null; error.value = ''
}
function changeSource (key, field, source) {
  delete raw.value[key]; delete invalid.value[key]
  const fallback = { string: '', agent: '', integer: field.minimum ?? 1, boolean: false, object: {}, array: [] }
  const value = source === 'literal' ? { source, value: field.default ?? fallback[field.type] } : source === 'input' ? { source, key: inputsFor(field)[0][0] } : source === 'output' ? { source, step: dependencies.value[0].id, path: [] } : { source }
  set(key, value)
}
function literal (key, field, value) {
  raw.value[key] = value
  try { set(key, { source: 'literal', value: field.type === 'string' ? value : JSON.parse(value) }); delete invalid.value[key] } catch { invalid.value[key] = true; preview.value = null }
}
async function submit (publish) {
  busy.value = true; error.value = ''
  try {
    const result = await api.editWorkflowWorkspace(props.workflow, { revision: props.workspace.revision, values: overrides.value, publish })
    if (!publish) preview.value = result.diff
    else if (result.ready) emit('published')
    else { preview.value = null; error.value = 'Revision saved, but workers are not ready. Reload to review deployment status.' }
  } catch (failure) { error.value = failure.message } finally { busy.value = false }
}
</script>
<style scoped>
.workspace-editor { display: grid; grid-template-columns: minmax(0,1fr) minmax(260px,1fr); flex: 1; min-height: 0; overflow: auto; }
.workspace-editor__map, .workspace-editor__fields { padding: 14px; min-width: 0; }
.workspace-editor__toolbar { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.workspace-editor__map :deep(.flow) { height: min(64vh, 700px); border: 1px solid var(--border); }
.workspace-editor__fields { border-inline-start: 1px solid var(--border); background: var(--surface-panel); }
.workspace-editor h2 { margin: 0; font-size: 1.03rem; }
.workspace-editor fieldset { margin: 15px 0; padding: 10px; border: 1px solid var(--border); border-radius: var(--radius-sm); min-width: 0; }
.workspace-editor legend, .workspace-editor label { font-size: .76rem; }
.workspace-editor label { display: block; margin: 7px 0; }
.workspace-editor .field { display: block; width: 100%; margin-top: 4px; }
.workspace-editor .code { max-height: 280px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
@media (max-width: 750px) { .workspace-editor { display: block; } .workspace-editor__fields { border: 0; } }
</style>
