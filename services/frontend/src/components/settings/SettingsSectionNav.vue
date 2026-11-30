<template>
  <div class="settings-section-nav" :class="{ 'settings-section-nav--vertical': vertical }">
    <label class="settings-section-nav__mobile" :for="id">{{ label }}
      <select :id="id" class="field" :value="modelValue" @change="$emit('update:modelValue', $event.target.value)">
        <option v-for="item in items" :key="item.key" :value="item.key">{{ item.label }}</option>
      </select>
    </label>
    <div class="settings-section-nav__tabs" role="tablist" :aria-label="label" :aria-orientation="vertical ? 'vertical' : 'horizontal'">
      <button v-for="item in items" :id="`${id}-${item.key}`" :key="item.key" type="button" role="tab"
        :aria-selected="modelValue === item.key" :aria-controls="item.panel || `${id}-panel-${item.key}`"
        :tabindex="modelValue === item.key ? 0 : -1" @click="$emit('update:modelValue', item.key)" @keydown="keys($event, item.key)">{{ item.label }}</button>
    </div>
  </div>
</template>
<script setup>
import { nextTick, useId } from 'vue'
const props = defineProps({ modelValue: String, items: { type: Array, required: true }, label: { type: String, default: 'Settings view' }, vertical: Boolean, navId: String })
const emit = defineEmits(['update:modelValue'])
const unique = useId(), id = props.navId || `settings-sections-${unique}`
async function keys (event, key) {
  const previous = props.vertical ? 'ArrowUp' : 'ArrowLeft', next = props.vertical ? 'ArrowDown' : 'ArrowRight'
  if (![previous, next, 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const keys = props.items.map(item => item.key), index = keys.indexOf(key)
  const target = event.key === 'Home' ? keys[0] : event.key === 'End' ? keys.at(-1) : keys[(index + (event.key === next ? 1 : -1) + keys.length) % keys.length]
  emit('update:modelValue', target)
  await nextTick()
  document.getElementById(`${id}-${target}`)?.focus()
}
</script>
<style scoped>
.settings-section-nav { margin: 20px 0 24px; min-width: 0; }
.settings-section-nav__tabs { display: flex; flex-wrap: wrap; gap: 6px; }
.settings-section-nav__tabs button { min-height: 44px; border: 0; border-radius: var(--radius-sm); padding: 10px 14px; background: transparent; color: var(--text-muted); font: inherit; font-size: .75rem; text-align: left; cursor: pointer; }
.settings-section-nav__tabs button[aria-selected=true] { background: var(--accent-soft); color: var(--accent); font-weight: 600; }
.settings-section-nav__tabs button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.settings-section-nav__tabs button:active { background: var(--surface-active); }
.settings-section-nav--vertical { margin: 0; }
.settings-section-nav--vertical .settings-section-nav__tabs { flex-direction: column; }
.settings-section-nav__mobile { display: none; }
@media (hover: hover) and (pointer: fine) { .settings-section-nav__tabs button:hover { background: var(--surface-hover); } }
@media (max-width: 760px) {
  .settings-section-nav__tabs { display: none; }
  .settings-section-nav__mobile { display: grid; gap: 6px; color: var(--text-muted); font-size: .75rem; }
  .settings-section-nav__mobile select { min-width: 0; width: 100%; min-height: 44px; font-size: max(16px, .875rem); }
}
</style>
