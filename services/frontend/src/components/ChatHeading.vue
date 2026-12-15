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
      <svg class="chat-heading__gauge" :class="{ 'chat-heading__gauge--hot': meter.percent > 80, 'chat-heading__gauge--unknown': meter.percent === null }" viewBox="0 0 88 4" aria-hidden="true">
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
        :id="detailsId" role="dialog" aria-label="Chat details" @hide="finishClose">
        <div class="chat-details">
          <div class="chat-details__head">
            <h2>{{ title }}</h2>
            <button type="button" class="btn btn--icon" aria-label="Close chat details" autofocus @click="open = false">
              <span class="material-icons" aria-hidden="true">close</span>
            </button>
          </div>
          <dl v-if="$slots.facts" class="chat-details__facts"><slot name="facts" /></dl>
          <div v-if="$slots.default" class="chat-details__notes"><slot /></div>
          <section class="chat-details__context" :aria-labelledby="detailsId + '-context'">
            <div class="chat-details__context-head">
              <h3 :id="detailsId + '-context'">Context window</h3>
              <span v-if="meter.percent !== null" class="chat-details__percent" :class="{ 'chat-details__percent--hot': meter.percent > 80 }">{{ meter.percent }}%</span>
            </div>
            <div v-if="meter.percent !== null" class="chat-details__bar" aria-hidden="true">
              <span :class="{ 'chat-details__bar--hot': meter.percent > 80 }" :style="{ inlineSize: meter.width + '%' }" />
            </div>
            <template v-if="meter.usage">
              <p>{{ meter.usage }}</p>
              <p v-if="!meter.limit" class="dim">Model limit is unknown.</p>
              <details class="chat-details__help">
                <summary>About usage</summary>
                <p>From the last model response. Includes system instructions, tools, cached input and output; excludes unsent text.</p>
                <p>Compaction keeps a summary and recent context. The original chat history stays available.</p>
              </details>
            </template>
            <template v-else>
              <p class="dim">{{ meter.limit ? `Model limit: ${meter.limit}` : 'Model limit is unknown.' }}</p>
              <p class="dim">Usage hasn’t been reported yet.</p>
            </template>
            <div v-if="canCompact || inserting" class="chat-details__compact">
              <button class="btn btn--outline btn--sm" type="button" @click="queueInsert">Insert /compact</button>
              <span class="dim">Doesn’t send</span>
            </div>
          </section>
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
.chat-heading__gauge--unknown { visibility: hidden; }
:global(.q-menu.chat-details-popup) {
  inline-size: min(19rem, calc(100vw - 24px));
  padding: 0;
  box-shadow: var(--shadow-sm);
}
.chat-details {
  padding: var(--space-3) var(--space-4);
  overflow-wrap: anywhere;
  font: var(--type-meta);
}
.chat-details__head { display: flex; justify-content: space-between; align-items: flex-start; gap: var(--space-2); }
.chat-details__head h2 { margin: 0; font: var(--type-label); }
.chat-details__head .btn { flex: none; width: 44px; height: 44px; margin: -10px -10px -4px 0; }
.chat-details__head .material-icons { font-size: 1rem; }
.chat-details__facts {
  display: grid;
  grid-template-columns: minmax(0, 5rem) minmax(0, 1fr);
  gap: var(--space-1) var(--space-2);
  margin: var(--space-2) 0 0;
}
.chat-details__facts :slotted(dt) { color: var(--text-muted); }
.chat-details__facts :slotted(dd) { margin: 0; }
.chat-details__notes:not(:empty) { display: grid; gap: var(--space-1); margin-top: var(--space-2); }
.chat-details__notes :slotted(p) { margin: 0; }
.chat-details__context {
  display: grid;
  gap: var(--space-1);
  margin-top: var(--space-3);
  padding-top: var(--space-3);
  border-top: 1px solid var(--border);
  font-variant-numeric: tabular-nums;
}
.chat-details__context-head { display: flex; justify-content: space-between; align-items: baseline; gap: var(--space-2); }
.chat-details h3 { margin: 0; font: var(--type-label); }
.chat-details p { margin: 0; }
.chat-details__percent { font-weight: 600; }
.chat-details__percent--hot { color: var(--warning); }
.chat-details__bar { height: 5px; margin-block: var(--space-1); overflow: hidden; border-radius: var(--radius-pill); background: var(--surface-raised); }
.chat-details__bar span { display: block; height: 100%; border-radius: inherit; background: var(--accent); }
.chat-details__bar .chat-details__bar--hot { background: var(--warning); }
.chat-details__help { color: var(--text-muted); }
.chat-details__help summary { display: list-item; width: fit-content; padding-block: var(--space-1); cursor: pointer; }
.chat-details__help summary:hover { color: var(--text); }
.chat-details__help p + p { margin-top: var(--space-1); }
.chat-details__compact { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); margin-top: var(--space-1); }
.chat-details__compact .btn { min-height: 44px; }
@media (prefers-reduced-motion: reduce) { .chat-heading__fill { transition: none; } }
</style>
