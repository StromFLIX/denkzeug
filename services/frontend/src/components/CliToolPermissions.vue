<template>
  <section class="cli-tools" aria-labelledby="cli-remote-tools">
    <div class="cli-tools__header">
      <h3 id="cli-remote-tools">Remote tools <span class="optional">Optional</span></h3>
      <span class="cli-tools__count" role="status">{{ selected.size }} of {{ tools.length }} selected</span>
    </div>
    <p class="cli-tools__help">Choose tools for this device. Agent settings still apply.</p>
    <div v-if="unavailable" class="cli-tools__notice">
      <p class="cli-tools__help" role="status">Some connected tools couldn’t be loaded. Only tools shown here can be authorized.</p>
      <button type="button" class="btn clear-tools" :disabled="disabled" @click="$emit('retry')">Reload available tools</button>
    </div>
    <template v-if="tools.length">
      <div class="cli-tools__search">
        <span class="material-icons" aria-hidden="true">search</span>
        <input v-model="query" type="search" class="field" aria-label="Find an available tool"
          placeholder="Find an available tool…" :disabled="disabled" />
      </div>
      <div class="cli-tools__bulk">
        <label class="cli-tools__check cli-tools__bulk-check">
          <input type="checkbox" :checked="selected.size === tools.length"
            :indeterminate.prop="selected.size > 0 && selected.size < tools.length"
            :disabled="disabled" @change="select(tools, $event.target.checked)" />
          Select all tools
        </label>
        <button type="button" class="btn clear-tools" :disabled="disabled || !selected.size" @click="selected = new Set()">Clear selection</button>
      </div>
      <ul v-if="matches.length" class="cli-tools__groups">
        <li v-for="group in matches" :key="group.server">
          <div class="cli-tools__group" :class="{ 'cli-tools__group--open': open(group.server) }">
            <label class="cli-tools__check cli-tools__group-check">
              <input type="checkbox" :checked="group.count === group.tools.length"
                :indeterminate.prop="group.count > 0 && group.count < group.tools.length"
                :disabled="disabled" @change="select(group.tools, $event.target.checked)" />
              {{ group.label }}
            </label>
            <button type="button" class="btn cli-tools__expand" :aria-label="`${group.label} tools, ${group.count} of ${group.tools.length} selected`"
              :aria-expanded="open(group.server)" :aria-controls="`cli-tool-group-${group.id}`"
              @click="toggle(group.server)">
              <span>{{ group.count }} of {{ group.tools.length }}</span>
              <span class="material-icons" aria-hidden="true">{{ open(group.server) ? 'expand_more' : 'chevron_right' }}</span>
            </button>
          </div>
          <ul :id="`cli-tool-group-${group.id}`" :hidden="!open(group.server)" class="cli-tools__items">
            <template v-if="open(group.server)">
              <li v-for="tool in group.visible" :key="tool.name">
                <label class="cli-tools__check cli-tools__tool" :title="tool.name">
                  <input type="checkbox" :checked="selected.has(tool.name)" :disabled="disabled"
                    :aria-labelledby="`cli-tool-title-${tool.id}`"
                    :aria-describedby="tool.description ? `cli-tool-description-${tool.id}` : undefined"
                    @change="select([tool], $event.target.checked)" />
                  <span>
                    <strong :id="`cli-tool-title-${tool.id}`">{{ tool.label }}</strong>
                    <span v-if="tool.description" :id="`cli-tool-description-${tool.id}`" class="cli-tools__help">{{ tool.description }}</span>
                  </span>
                </label>
              </li>
            </template>
          </ul>
        </li>
      </ul>
      <p v-else class="cli-tools__help cli-tools__empty" role="status">No tools match your search.</p>
      <p class="cli-tools__note">Selection can include write tools. Review before authorizing.<br />Tools added later won’t be granted automatically.</p>
    </template>
    <p v-else class="cli-tools__help cli-tools__empty">No tools are available to authorize. You can still run agents and sync CLI chats.</p>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({ tools: { type: Array, required: true }, disabled: Boolean, unavailable: Boolean })
defineEmits(['retry'])
const selected = defineModel({ type: Set, required: true })
const query = ref(''), expanded = ref(new Set()), searchCollapsed = ref(new Set())
const needle = computed(() => query.value.trim().toLowerCase())
watch(needle, () => searchCollapsed.value.clear())

const groupLabels = new Map(Object.entries({
  github: 'GitHub', workflows: 'Denkzeug workflows', Workspace: 'Workspace', Agents: 'Hosted subagents',
  backend: 'Denkzeug backend', signoz: 'SigNoz', coolify: 'Coolify', 'brave-search': 'Brave Search'
}))
const firstPartyOrder = ['workflows', 'backend', 'Workspace', 'Agents']
const groupOrder = server => firstPartyOrder.indexOf(server)
const humanize = name => name.replace(/[_-]+/g, ' ').replace(/^./, c => c.toUpperCase())
function toolLabel (tool) {
  const prefix = `${tool.server}_`
  let name = tool.name
  while (name.startsWith(prefix) && name.length > prefix.length) name = name.slice(prefix.length)
  return tool.title || humanize(name)
}
const groups = computed(() => {
  const byServer = new Map()
  props.tools.forEach((tool, id) => {
    if (!byServer.has(tool.server)) {
      byServer.set(tool.server, { id, server: tool.server, label: groupLabels.get(tool.server) || humanize(tool.server), tools: [] })
    }
    byServer.get(tool.server).tools.push({ ...tool, id, label: toolLabel(tool) })
  })
  return [...byServer.values()].sort((a, b) => groupOrder(a.server) - groupOrder(b.server) || a.label.localeCompare(b.label))
})
const matches = computed(() => groups.value.map(group => ({
  ...group,
  count: group.tools.filter(tool => selected.value.has(tool.name)).length,
  visible: `${group.server} ${group.label}`.toLowerCase().includes(needle.value)
    ? group.tools
    : group.tools.filter(tool => `${tool.label} ${tool.name} ${tool.description}`.toLowerCase().includes(needle.value))
})).filter(group => group.visible.length))

function open (server) {
  return needle.value ? !searchCollapsed.value.has(server) : expanded.value.has(server)
}
function toggle (server) {
  const state = needle.value ? searchCollapsed.value : expanded.value
  if (state.has(server)) state.delete(server)
  else state.add(server)
}
function select (tools, checked) {
  const next = new Set(selected.value)
  for (const { name } of tools) {
    if (checked) next.add(name)
    else next.delete(name)
  }
  selected.value = next
}
</script>

<style scoped>
.cli-tools { border-top: 1px solid var(--border); padding-top: .65rem; }
.cli-tools__header { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: .15rem .6rem; }
h3 { margin: 0; font: inherit; font-weight: 650; }
.optional { display: inline-block; vertical-align: 1px; border-radius: 100px; padding: .14rem .42rem; background: var(--accent-soft); color: var(--accent-hover); font-size: .64rem; }
.cli-tools__count { color: var(--accent-hover); font-size: .75rem; font-weight: 650; font-variant-numeric: tabular-nums; }
.cli-tools__help, .cli-tools__note { font-size: .76rem; line-height: 1.45; color: var(--text-muted); }
p.cli-tools__help { margin: .2rem 0 .45rem; }
.cli-tools__notice { margin: .4rem 0; padding: .35rem .6rem 0; border-inline-start: 2px solid var(--warning); background: var(--surface-raised); }
.cli-tools__notice .clear-tools { padding-inline: 0; }
.cli-tools__notice p { margin-bottom: 0; }
.cli-tools__search { position: relative; }
.cli-tools__search .material-icons { position: absolute; inset-inline-start: .55rem; top: 50%; transform: translateY(-50%); pointer-events: none; color: var(--text-muted); font-size: 1rem; }
.cli-tools__search .field { font-size: max(16px, .75rem); width: 100%; padding-inline-start: 1.85rem; min-height: 42px; }
.cli-tools__bulk, .cli-tools__group { display: flex; align-items: stretch; justify-content: space-between; }
.cli-tools__bulk { margin: .35rem 0 .1rem; }
.cli-tools__check { display: flex; min-width: 0; align-items: center; gap: .62rem; cursor: pointer; font-weight: 600; overflow-wrap: anywhere; }
.cli-tools__check:has(:disabled) { cursor: default; }
.cli-tools__check input { flex: none; margin: 0; width: .9rem; height: .9rem; cursor: inherit; }
.cli-tools__bulk-check, .cli-tools__group-check { min-height: 44px; padding: .3rem .6rem; }
.cli-tools__group-check { flex: 1; }
.clear-tools { color: var(--accent-hover); font-size: .73rem; min-height: 44px; padding-inline: .5rem; border-radius: 0; }
.cli-tools__groups, .cli-tools__items { list-style: none; margin: 0; padding: 0; }
.cli-tools__groups { border: 1px solid var(--border); border-radius: .52rem; overflow: clip; }
.cli-tools__groups > li + li, .cli-tools__items > li { border-top: 1px solid var(--border); }
.cli-tools__group--open { background: var(--surface-raised); }
.cli-tools__expand { display: flex; gap: .2rem; min-height: 44px; flex: none; padding-inline: .5rem; border-radius: 0; color: var(--text-muted); font-size: .7rem; font-variant-numeric: tabular-nums; }
.cli-tools__expand .material-icons { font-size: 1rem; }
.cli-tools__expand:focus-visible { outline-offset: -3px; }
.cli-tools__tool { min-height: 44px; padding: .48rem .7rem .48rem 1.45rem; align-items: start; }
.cli-tools__tool input { margin-top: .15rem; }
.cli-tools__tool strong, .cli-tools__tool .cli-tools__help { display: block; }
.cli-tools__tool .cli-tools__help { font-weight: 400; }
.cli-tools__note { margin: .45rem 0 0; font-size: .7rem; }
p.cli-tools__empty { padding: .5rem 0 0; }
</style>
