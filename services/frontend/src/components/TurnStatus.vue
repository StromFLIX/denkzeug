<template>
  <div class="turn-status" role="status">
    <ul v-if="items.length" class="turn-status__list" role="list" aria-label="Chat progress">
      <li v-for="item in items" :key="item.label" class="turn-status__row">
        <svg class="turn-status__marker" viewBox="0 0 24 24" aria-hidden="true">
          <rect x="3" y="3" width="18" height="18" rx="5" fill="none" stroke="currentColor" stroke-width="2" />
          <path v-if="item.done" d="m7.5 12 3 3 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
          <circle v-else cx="12" cy="12" r="4" fill="currentColor" />
        </svg>
        <span>{{ item.label }}<span v-if="item.done" class="sr-only"> (complete)</span></span>
      </li>
    </ul>
  </div>
</template>

<script setup>
defineProps({ items: { type: Array, required: true } })
</script>

<style scoped>
.turn-status:empty { position: absolute; }
.turn-status__list { display: grid; gap: 2px; margin: 6px 0; padding: 0; list-style: none; }
.turn-status__row {
  display: flex; align-items: flex-start; gap: 6px; color: var(--text-muted);
  font-size: .8125rem; line-height: 1.21875rem; overflow-wrap: anywhere;
}
.turn-status__marker { flex: none; width: .75rem; height: .75rem; margin-top: calc((1lh - .75rem) / 2); color: var(--accent-hover); }
.turn-status__marker rect { opacity: .55; }
</style>
