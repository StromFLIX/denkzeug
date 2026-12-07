<template>
  <button ref="trigger" type="button" class="btn btn--icon settings-actions-trigger" :aria-label="label"
    :disabled="disabled" aria-haspopup="menu" :aria-expanded="open" :aria-controls="open ? id : undefined" @keydown="onTriggerKey">
    <span class="material-icons" aria-hidden="true">more_horiz</span>
    <q-menu ref="popup" v-model="open" class="settings-actions-menu" anchor="bottom right" self="top right" :offset="[0, 6]"
      @show="focusItem(startAt)" @keydown="onMenuKey">
      <q-list :id="id" role="menu" :aria-label="label"><slot /></q-list>
    </q-menu>
  </button>
</template>

<script setup>
import { nextTick, ref, useId } from 'vue'

defineProps({ label: { type: String, required: true }, disabled: Boolean })
const id = `settings-menu-${useId()}`
const popup = ref(null), trigger = ref(null), open = ref(false)
let startAt = 'first'
const options = () => [...(document.getElementById(id)?.querySelectorAll('[role="menuitem"]:not([aria-disabled="true"])') || [])]
function focusItem (position) {
  const items = options()
  ;(position === 'last' ? items.at(-1) : items[0])?.focus()
  startAt = 'first'
}
function onTriggerKey (event) {
  if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return
  event.preventDefault()
  startAt = event.key === 'ArrowUp' ? 'last' : 'first'
  if (open.value) focusItem(startAt)
  else popup.value?.show(event)
}
function onMenuKey (event) {
  const items = options()
  if (!items.length || !['ArrowUp', 'ArrowDown', 'Home', 'End', 'Tab'].includes(event.key)) return
  if (event.key === 'Tab') {
    // Return to the trigger before native Tab chooses the next or previous control.
    open.value = false
    trigger.value?.focus({ preventScroll: true })
    return
  }
  event.preventDefault()
  const current = items.indexOf(document.activeElement)
  const index = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1
    : current < 0 ? (event.key === 'ArrowUp' ? items.length - 1 : 0)
      : (current + (event.key === 'ArrowUp' ? -1 : 1) + items.length) % items.length
  nextTick(() => items[index]?.focus())
}
</script>
