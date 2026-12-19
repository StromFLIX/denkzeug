<template>
  <span class="agent-activity" :class="{ 'agent-activity--paired': counts?.unread && counts?.queued }">
    <span :id="descriptionId" class="sr-only">{{ activityLabel(counts) }}</span>
    <span v-if="counts?.running" class="agent-activity__badge agent-activity__badge--running" aria-hidden="true">
      {{ compact(counts.running) }}
    </span>
    <span v-if="counts?.unread" class="agent-activity__badge agent-activity__badge--unread" aria-hidden="true">
      {{ compact(counts.unread) }}
    </span>
    <span v-if="counts?.queued" class="agent-activity__badge agent-activity__badge--queued" aria-hidden="true">
      {{ compact(counts.queued) }}
    </span>
  </span>
</template>

<script setup>
import { activityLabel } from '../agent-activity'

defineProps({ counts: { type: Object, default: null }, descriptionId: { type: String, required: true } })
const compact = count => count > 99 ? '99+' : count
</script>

<style scoped>
.agent-activity { position: absolute; inset: 0; pointer-events: none; }
.agent-activity__badge { position: absolute; right: 2px; display: grid; place-items: center; min-width: 16px; height: 16px; padding: 0 4px; border-radius: var(--radius-xs); font-size: 0.625rem; line-height: 1; font-weight: 600; font-variant-numeric: tabular-nums; box-shadow: 0 0 0 2px var(--surface-panel); }
.agent-activity__badge--running { bottom: 2px; background: var(--accent); color: var(--accent-text); }
.agent-activity__badge--queued { top: 2px; background: var(--surface-raised); color: var(--text-muted); }
.agent-activity__badge--unread { top: 2px; left: 2px; right: auto; background: var(--text); color: var(--surface-panel); }
/* Two top badges share the avatar width, even when both display 99+. */
.agent-activity--paired :is(.agent-activity__badge--unread, .agent-activity__badge--queued) {
  padding-inline: 0;
  /* Avatars stay fixed when the interface text size changes. */
  font-size: 9px;
  letter-spacing: -0.02em;
  box-shadow: 0 0 0 1px var(--surface-panel);
}
.agent-activity--paired .agent-activity__badge--unread { left: 1px; }
.agent-activity--paired .agent-activity__badge--queued { right: 1px; }
</style>
