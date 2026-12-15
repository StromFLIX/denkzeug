<template>
  <div class="chat-heading">
    <span :id="usageId" class="sr-only">{{ meter.label }}</span>
    <h1 class="pane-head__title" :aria-labelledby="titleId">
    <button class="chat-heading__trigger" type="button" aria-haspopup="dialog" :aria-expanded="open" :aria-controls="open ? detailsId : undefined"
      :aria-label="`${title} — chat details`" :aria-describedby="usageId">
      <span class="chat-heading__title-row">
        <span :id="titleId" class="chat-heading__title">{{ title }}</span>
        <svg class="chat-heading__caret" viewBox="0 0 16 16" aria-hidden="true">
          <path d="m5 7 3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </span>
      <svg class="chat-heading__gauge" :class="{ 'chat-heading__gauge--hot': meter.percent > 80 }" viewBox="0 0 88 4" aria-hidden="true">
        <defs>
          <clipPath :id="usageId + '-segments'">
            <rect v-for="i in 10" :key="i" :x="(i - 1) * 9" y="0" width="7" height="3" rx="1.5" />
          </clipPath>
        </defs>
        <g :clip-path="'url(#' + usageId + '-segments)'">
          <rect class="chat-heading__track" width="88" height="3" />
          <rect class="chat-heading__fill" width="88" height="3" :style="{ transform: 'scaleX(' + meter.width / 100 + ')' }" />
        </g>
      </svg>
      <q-menu v-model="open" anchor="bottom start" self="top start" :offset="[0, 4]" :transition-duration="0" class="chat-details-popup"
        :id="detailsId" role="dialog" :aria-labelledby="detailsId + '-title'" @hide="finishClose">
        <div class="chat-details">
          <div class="chat-details__head">
            <h2 :id="detailsId + '-title'">Chat details</h2>
            <button type="button" class="btn btn--icon" aria-label="Close chat details" autofocus @click="open = false">
              <span class="material-icons" aria-hidden="true">close</span>
            </button>
          </div>
          <p class="chat-details__title">{{ title }}</p>
          <slot />
          <h3>Context window</h3>
          <p class="chat-details__usage">{{ meter.label }}</p>
          <p class="caption dim">{{ meter.title }}</p>
          <div v-if="canCompact || inserting" class="chat-details__compact">
            <button class="btn btn--outline btn--sm" type="button" @click="queueInsert">Insert /compact</button>
            <span class="caption dim">Doesn’t send</span>
          </div>
        </div>
      </q-menu>
    </button>
    </h1>
  </div>
</template>

<script setup>
import { ref, useId } from 'vue'

defineProps({ title: String, meter: { type: Object, required: true }, canCompact: Boolean })
const emit = defineEmits(['insert-compact'])
const open = ref(false)
const inserting = ref(false)
const titleId = useId()
const usageId = useId()
const detailsId = useId()

function queueInsert () {
  inserting.value = true
  open.value = false
}
function finishClose () {
  if (inserting.value) {
    inserting.value = false
    emit('insert-compact')
  }
}
</script>

<style scoped>
.chat-heading { flex: 1 1 0; min-width: 0; }
.chat-heading h1 { margin: 0; font: var(--type-label); }
.chat-heading__trigger {
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: flex-start;
  gap: 3px;
  min-height: 44px;
  max-width: 100%;
  padding: 0 var(--space-1);
  border: 0;
  border-radius: var(--radius-sm);
  background: none;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.chat-heading__trigger:hover, .chat-heading__trigger[aria-expanded='true'] { background: var(--surface-hover); }
.chat-heading__title-row { display: flex; align-items: center; gap: 4px; max-width: 100%; }
.chat-heading__title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.chat-heading__caret { flex: none; width: .875em; height: .875em; color: var(--text-muted); }
.chat-heading__gauge { display: block; width: 88px; max-width: 100%; height: 4px; }
.chat-heading__track { fill: var(--border-strong); }
.chat-heading__fill { fill: var(--accent); transition: transform var(--transition), fill var(--transition); }
.chat-heading__gauge--hot .chat-heading__fill { fill: var(--warning); }
.chat-details { width: min(340px, calc(100vw - 24px)); padding: var(--space-2) var(--space-3) var(--space-3); overflow-wrap: anywhere; }
.chat-details__head { display: flex; justify-content: space-between; align-items: center; gap: var(--space-2); }
.chat-details__head h2 { margin: 0; font: var(--type-section); }
.chat-details__head .btn { flex: none; width: 44px; height: 44px; }
.chat-details__title { font: var(--type-label); }
.chat-details p { margin: 0 0 var(--space-2); }
.chat-details h3 { margin: var(--space-3) 0 var(--space-1); font: var(--type-label); }
.chat-details__usage { font: var(--type-label); font-variant-numeric: tabular-nums; }
.chat-details__compact { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); margin-top: var(--space-3); }
.chat-details__compact .btn { min-height: 44px; }
@media (prefers-reduced-motion: reduce) { .chat-heading__fill { transition: none; } }
</style>
