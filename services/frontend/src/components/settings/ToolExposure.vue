<template>
  <div class="exposure">
    <div class="exposure__default">
      <label for="agent-tool-exposure-default" class="setting__label">{{ agentName ? `Default for ${agentName}` : 'Agent default' }}</label>
      <select id="agent-tool-exposure-default" class="field exposure__select" :value="policy.default" :disabled="disabled"
        aria-describedby="agent-tool-exposure-help" @change="set('default', '', $event.target.value)">
        <option value="direct">Direct</option>
        <option value="searchable">Searchable</option>
      </select>
      <p id="agent-tool-exposure-help" class="caption muted">
        Direct tools are loaded in the first request.<br />
        Searchable tools are found and called via Codemode when needed.
      </p>
    </div>
    <div class="exposure__toolbar">
      <input v-model="query" class="field" type="search" aria-label="Find a group or tool" placeholder="Find a group or tool" />
      <p class="exposure__desktop-count caption muted" aria-hidden="true">{{ countLabel }}</p>
    </div>
    <div class="exposure__head">
      <h4>Allowed tools</h4>
      <span class="exposure__mobile-count caption muted" role="status">{{ countLabel }}</span>
      <span class="caption muted exposure__head-mode">Effective mode</span>
      <span class="caption muted exposure__head-control">Exposure setting</span>
    </div>
    <p v-if="catalogError" class="caption muted" role="status">Tool discovery could not refresh. Unlisted settings are kept.</p>
    <p v-if="!toolCount" class="exposure__empty caption muted">No tools are listed. Choose tools in Tool access or check your connections.</p>
    <p v-else-if="!matches.length" class="exposure__empty caption muted" role="status">No groups or tools match this search.</p>
    <div v-else class="exposure__table">
      <section v-for="(group, index) in matches" :key="group.name" :aria-label="group.label">
        <div class="exposure__row exposure__row--group" :class="{ 'exposure__row--open': open(group.name) }">
          <button type="button" class="exposure__group" :aria-expanded="open(group.name)"
            :aria-controls="`exposure-group-${index}`" :aria-label="`${group.label} tools`" @click="toggle(group.name)">
            <span class="material-icons exposure__chevron" aria-hidden="true">{{ open(group.name) ? 'expand_more' : 'chevron_right' }}</span>
            <span class="material-icons exposure__mark" aria-hidden="true">{{ group.icon }}</span>
            <span class="exposure__group-name">
              <strong>{{ group.label }}</strong>
              <span class="caption muted">{{ group.tools.length }} {{ group.tools.length === 1 ? 'tool' : 'tools' }}<template v-if="group.overrides"> · {{ group.overrides }} {{ group.overrides === 1 ? 'override' : 'overrides' }}</template><span v-else-if="!group.override" class="exposure__mobile-mode"> · {{ exposureLabel(group.mode) }}</span></span>
            </span>
          </button>
          <span v-if="!group.override" class="exposure__mode caption muted">{{ exposureLabel(group.mode) }} · inherited</span>
          <select class="field exposure__select" :class="{ 'exposure__select--searchable': group.override === 'searchable' }"
            :aria-label="`${group.label} group default`" :value="group.override" :disabled="disabled"
            @change="set('groups', group.name, $event.target.value)">
            <option value="">Agent default</option>
            <option value="direct">Direct</option>
            <option value="searchable">Searchable</option>
          </select>
        </div>
        <div v-show="open(group.name)" :id="`exposure-group-${index}`" class="exposure__children">
          <div v-for="tool in (needle || showAll.has(group.name) ? group.visible : group.visible.slice(0, 3))" :key="tool.name" class="exposure__row exposure__row--tool">
            <span class="exposure__tool-name" :class="{ 'exposure__tool-name--override': tool.override }" :title="tool.name">{{ tool.label }}</span>
            <span class="exposure__mode caption" :class="tool.override ? 'exposure__override' : 'muted'">
              <span class="exposure__desktop-mode">{{ exposureLabel(tool.mode) }} · {{ tool.override ? 'override' : 'inherited' }}</span>
              <span class="exposure__mobile-mode">{{ tool.override ? 'Override' : `Inherits ${exposureLabel(tool.mode)}` }}</span>
            </span>
            <select class="field exposure__select" :aria-label="`${tool.label} exposure`" :title="tool.name"
              :value="tool.override" :disabled="disabled" @change="set('tools', tool.name, $event.target.value)">
              <option value="">Group default</option>
              <option value="direct">Direct</option>
              <option value="searchable">Searchable</option>
            </select>
          </div>
          <button v-if="!needle && !showAll.has(group.name) && group.visible.length > 3" type="button" class="btn exposure__more" @click="expand(group.name, $event)">
            <span class="material-icons" aria-hidden="true">chevron_right</span>Show {{ group.visible.length - 3 }} more {{ group.label }} tools
          </button>
        </div>
      </section>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { copyToolExposure, exposureGroups, exposureLabel, setToolExposure } from '../../tool-exposure.js'

const props = defineProps({
  modelValue: { type: Object, default: null }, agentName: { type: String, default: '' },
  tools: { type: Array, required: true }, allowed: { type: Array, default: null },
  disabled: Boolean, catalogError: Boolean
})
const emit = defineEmits(['update:modelValue'])
const query = ref(''), opened = ref(new Set()), showAll = ref(new Set())
const needle = computed(() => query.value.trim().toLowerCase())
const policy = computed(() => copyToolExposure(props.modelValue))
const groups = computed(() => exposureGroups(props.tools, props.allowed, policy.value))
const toolCount = computed(() => groups.value.reduce((sum, group) => sum + group.tools.length, 0))
const directCount = computed(() => groups.value.reduce((sum, group) => sum + group.tools.filter(tool => tool.mode === 'direct').length, 0))
const countLabel = computed(() => `${directCount.value} direct / ${toolCount.value - directCount.value} searchable`)
const names = { signoz: 'SigNoz', github: 'GitHub', 'brave-search': 'Brave Search', coolify: 'Coolify', backend: 'Denkzeug backend', workflows: 'Workflows', other: 'Other tools' }
const icons = { signoz: 'bar_chart', github: 'code', 'brave-search': 'search', workflows: 'account_tree', Agents: 'groups' }
const humanize = name => name.replace(/[_-]+/g, ' ').replace(/^./, c => c.toUpperCase())
function toolLabel (tool, group) {
  const clean = tool.name.replace(/-/g, '_')
  const prefix = `${group.replace(/-/g, '_')}_`
  let label = clean
  while (prefix !== '_' && label.startsWith(prefix) && label.length > prefix.length) label = label.slice(prefix.length)
  return typeof tool.title === 'string' && tool.title.trim() ? tool.title : humanize(label)
}
const matches = computed(() => groups.value.map(group => {
  const label = Object.hasOwn(names, group.name) ? names[group.name] : humanize(group.name)
  const all = group.tools.map(tool => ({ ...tool, label: toolLabel(tool, group.name) }))
  const groupMatch = `${group.name} ${label}`.toLowerCase().includes(needle.value)
  const visible = groupMatch ? all : all.filter(tool => `${tool.label} ${tool.name} ${tool.description || ''}`.toLowerCase().includes(needle.value))
  return { ...group, label, icon: Object.hasOwn(icons, group.name) ? icons[group.name] : 'extension', visible }
}).filter(group => group.visible.length > 0))

const collapsedDuringSearch = ref(new Set())
watch(needle, () => collapsedDuringSearch.value.clear())
const open = name => needle.value ? !collapsedDuringSearch.value.has(name) : opened.value.has(name)
function toggle (name) {
  const set = needle.value ? collapsedDuringSearch.value : opened.value
  if (set.has(name)) set.delete(name)
  else set.add(name)
}
async function expand (name, event) {
  const list = event.currentTarget.parentElement
  showAll.value.add(name)
  await nextTick()
  list.querySelectorAll('select')[3]?.focus({ preventScroll: true })
}
function set (level, name, mode) {
  emit('update:modelValue', setToolExposure(props.modelValue, level, name, mode))
}
</script>

<style scoped>
.exposure { container-type: inline-size; }
.exposure__default, .exposure__toolbar {
  display: grid; grid-template-columns: minmax(0, 1fr) minmax(8rem, 11rem); gap: var(--space-2) var(--space-4); align-items: center;
}
.exposure__default { margin-block: var(--space-4); padding-block-end: var(--space-4); border-bottom: 1px solid var(--border); }
.exposure__default p { margin: 0; grid-column: 1 / -1; line-height: 1.65; }
.exposure__toolbar { margin-block-end: var(--space-3); }
.exposure__toolbar p { margin: 0; justify-self: end; text-align: end; }
.exposure__toolbar input { width: min(100%, 22rem); min-width: 0; }
.exposure__head, .exposure__row {
  display: grid; grid-template-columns: minmax(0, 1fr) minmax(9.25rem, .45fr) minmax(8.5rem, .5fr);
  column-gap: var(--space-3); align-items: center;
}
.exposure__head { position: relative; padding: 0 var(--space-3) var(--space-2); }
.exposure__head h4 { margin: 0; font-size: .85rem; font-weight: 600; }
.exposure__head-control { padding-inline-start: var(--space-2); }
.exposure__mobile-count { position: absolute; inline-size: 1px; block-size: 1px; clip-path: inset(50%); overflow: hidden; white-space: nowrap; }
.exposure__table { border: 1px solid var(--border); border-radius: var(--radius-md); background: var(--surface-panel); }
.exposure__table > section + section { border-top: 1px solid var(--border); }
.exposure__row { min-width: 0; padding: 6px var(--space-3); min-height: 56px; }
.exposure__row--open { background: var(--surface-hover); border-radius: var(--radius-md) var(--radius-md) 0 0; }
.exposure__group {
  grid-column: 1; display: flex; align-items: center; gap: var(--space-2); min-width: 0; min-height: 44px;
  padding: 0; border: 0; color: var(--text); background: none; font: inherit; text-align: start; cursor: pointer;
}
.exposure__group:hover strong { color: var(--accent); }
.exposure__chevron { color: var(--text-muted); font-size: .9rem; }
.exposure__mark {
  display: grid; place-items: center; flex: none; width: 30px; height: 30px; border-radius: var(--radius-sm);
  color: var(--accent); background: var(--accent-soft); font-size: .9rem;
}
.exposure__group-name { display: grid; min-width: 0; overflow-wrap: anywhere; }
.exposure__group-name strong, .exposure__tool-name { font-size: .8rem; }
.exposure__group-name strong, .exposure__tool-name--override { font-weight: 600; }
.exposure__select { grid-column: 3; width: 100%; min-width: 0; min-height: 44px; padding: 6px var(--space-2); font-size: .75rem; cursor: pointer; }
.exposure__default .exposure__select { grid-column: 2; }
.exposure__select--searchable { background: var(--accent-soft); color: var(--accent); }
.exposure__select:disabled { cursor: default; }
.exposure__children { border-top: 1px solid var(--border); }
.exposure__row--tool + .exposure__row--tool, .exposure__row--tool + .exposure__more { border-top: 1px solid var(--border); }
.exposure__tool-name { padding-inline-start: 2rem; }
.exposure__tool-name, .exposure__mode { overflow-wrap: anywhere; }
.exposure__mode { grid-column: 2; }
.exposure__override { color: var(--accent); font-weight: 600; }
.exposure__more.btn { display: flex; width: calc(100% - var(--space-4)); justify-content: flex-start; margin-inline-start: var(--space-4); padding-inline-start: var(--space-4); min-height: 44px; border-radius: 0; color: var(--accent); text-align: start; }
.exposure__more .material-icons { font-size: .9rem; }
.exposure__mobile-mode { display: none; }
.exposure__empty { padding: var(--space-3); border-block: 1px solid var(--border); }
@container (width < 32rem) {
  .exposure__default, .exposure__head, .exposure__row { grid-template-columns: minmax(0, 1fr) minmax(6.9rem, .8fr); gap: var(--space-2); }
  .exposure__head { grid-template-columns: auto minmax(0, 1fr); padding-inline: 0; }
  .exposure__head-control, .exposure__head-mode, .exposure__desktop-mode, .exposure__row--group .exposure__mode, .exposure__desktop-count { display: none; }
  .exposure__mobile-count { position: static; inline-size: auto; block-size: auto; clip-path: none; overflow: visible; white-space: normal; text-align: end; font-size: .64rem; }
  .exposure__mobile-mode { display: inline; }
  .exposure__row--tool { row-gap: 0; }
  .exposure__tool-name, .exposure__row--tool .exposure__mode { padding-inline-start: var(--space-2); }
  .exposure__row--tool .exposure__mode { grid-column: 1; grid-row: 2; }
  .exposure__row--tool .exposure__select { grid-row: 1 / 3; }
  .exposure__row .exposure__select { grid-column: 2; padding-inline: 7px; font-size: .7rem; }
  .exposure__toolbar { grid-template-columns: minmax(0, 1fr); }
  .exposure__toolbar input { width: 100%; }
  .exposure__group-name .caption { font-size: .66rem; }
  .exposure__mark { display: none; }
}
</style>
