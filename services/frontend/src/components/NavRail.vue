<template>
  <nav class="rail" data-skin-part="navigation" aria-label="Main navigation">
    <div class="rail__start">
      <RouterLink v-if="!mobile" to="/chats" class="rail__brand" :aria-label="brand.name" :title="brand.name" @click="$emit('open-sidebar')">
        <BrandMark />
      </RouterLink>
      <div class="rail__nav">
        <RouterLink
          v-for="item in items" :key="item.name" class="rail__item"
          :to="item.name !== 'settings' && sidebarCollapsed && active === item.name ? route.fullPath : item.to"
          :class="{ 'rail__item--active': active === item.name, 'rail__settings': item.name === 'settings' }"
          :aria-current="active === item.name ? 'page' : undefined"
          :title="item.title" @click="item.name !== 'settings' && $emit('open-sidebar')"
        >
          <svg v-if="mobile && item.name === 'workflows'" class="rail__icon" viewBox="0 -960 960 960" aria-hidden="true" focusable="false">
            <path fill="currentColor" d="M600-120v-120H440v-400h-80v120H80v-320h280v120h240v-120h280v320H600v-120h-80v320h80v-120h280v320H600ZM160-760v160-160Zm520 400v160-160Zm0-400v160-160Zm0 160h120v-160H680v160Zm0 400h120v-160H680v160ZM160-600h120v-160H160v160Z" />
          </svg>
          <span v-else class="material-icons" aria-hidden="true">{{ item.icon }}</span>
          <span class="rail__label">{{ item.label }}</span>
          <span v-if="item.badge" class="rail__badge">{{ item.badge }}</span>
          <span v-if="item.name === 'settings' && health !== 'ok'" class="dot rail__settings-dot" :class="{ 'dot--bad': health === 'degraded' }" aria-hidden="true" />
        </RouterLink>
      </div>
      <ConnectionStatus v-if="!chatHeader" compact @retry="actions.connect()" />
    </div>

    <WorkspaceSearchButton v-if="!mobile" class="rail__search" label="Search workspace" scope="all" :shortcut="searchShortcut"
      aria-keyshortcuts="Meta+K Control+K" />
    <button v-if="!mobile" type="button" class="btn rail__new" :class="active === 'chats' && !chatHeader && route.query.archive !== '1' ? 'btn--primary' : 'btn--outline'" aria-label="New chat" title="New chat" :disabled="active === 'chats' && route.query.welcome === '1'"
      @click="router.push(newChatTargetLocation())">
      <span class="material-icons" aria-hidden="true">add</span><span class="rail__label">New chat</span>
    </button>
  </nav>
</template>

<script setup>
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { actions, draftCount, health, store } from '../store'
import ConnectionStatus from './ConnectionStatus.vue'
import BrandMark from './BrandMark.vue'
import WorkspaceSearchButton from './WorkspaceSearchButton.vue'
import { account } from '../auth-session.js'
import { brand } from '../brand'
import { chatLocation, newChatTargetLocation } from '../router'

// Reopening the current list should not leave its detail view or discard a draft.
const props = defineProps({ mobile: Boolean, sidebarCollapsed: Boolean })
defineEmits(['open-sidebar'])

const searchShortcut = /Mac|iPhone|iPad/.test(navigator.platform) ? '⌘K' : 'Ctrl K'
const route = useRoute()
const router = useRouter()
const active = computed(() => route.meta.section || route.name)
const chatHeader = computed(() => route.name === 'chats' && Boolean(route.params.id))
const items = computed(() => {
  const admin = account.user?.role === 'admin'
  const settings = { name: 'settings', label: 'Settings', icon: 'settings',
    to: '/settings',
    title: health.value === 'degraded' ? 'Settings — something needs attention' : 'Settings' }
  const workspace = [{ name: 'chats', label: 'Chats', icon: 'chat_bubble_outline', to: route.query.archive === '1' ? chatLocation('', null) : chatLocation() }]
  if (admin || store.workflows.length || store.runs.length) {
    workspace.push({ name: 'workflows', label: 'Workflows', icon: 'account_tree', to: '/workflows', badge: draftCount.value || 0 })
  }
  return [...workspace, settings]
})
</script>

<style scoped>
.rail {
  display: grid;
  /* Reserve the same space as the pane's sidebar and article gutters below. */
  --rail-offset: var(--article-offset, 0px);
  --rail-article-margin: calc((100% - var(--rail-offset) - var(--article-width)) / 2);
  grid-template-columns: calc(var(--rail-offset) + max(var(--pane-min-start), var(--rail-article-margin))) minmax(0, 1fr) max(var(--pane-min-end), var(--rail-article-margin));
  align-items: center;
  min-width: 0;
  padding-block: 8px;
  background: var(--surface-panel);
  border-bottom: 1px solid var(--border);
}
.rail__start, .rail__nav { display: flex; align-items: center; gap: 4px; }
.rail__start { gap: 10px; margin-inline-start: var(--pane-min-start); }
.rail__search { grid-column: 2; }
.rail__new { justify-self: end; gap: 6px; white-space: nowrap; margin-inline-end: var(--pane-min-end); }

/* Give search its own row when the gutters can't also hold the navigation. */
@media (900px < width <= 2400px) {
  .rail { row-gap: var(--space-2); }
  .rail__start { grid-column: 1 / -1; grid-row: 1; justify-self: start; }
  .rail__new { grid-column: 1 / -1; grid-row: 1; }
  .rail__search { grid-row: 2; }
}
.rail__brand { display: grid; place-items: center; flex: none; width: 40px; height: 40px; border-radius: var(--radius-md); }
.rail__brand :deep(.brand-mark) { width: 30px; height: 30px; }

.rail__item {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 44px;
  padding-inline: 10px;
  white-space: nowrap;
  border: none;
  border-radius: var(--radius-md);
  background: transparent;
  color: var(--text-dim);
  font: inherit;
  cursor: pointer;
  text-decoration: none;
  transition: background var(--transition), color var(--transition);
}
.rail__item:hover { background: var(--surface-hover); color: var(--text); }
.rail__item--active { background: var(--accent-soft); color: var(--accent); }
.rail__settings-dot { position: absolute; top: 4px; right: 3px; border: 2px solid var(--surface-panel); }
.rail__label { font-size: 0.75rem; font-weight: 500; }
.rail__badge {
  min-width: 1rem;
  height: 1rem;
  text-align: center;
  padding: 0 4px;
  border-radius: var(--radius-pill);
  background: var(--warning);
  color: var(--warning-text);
  font-size: 0.625rem;
  font-weight: 700;
  line-height: 1rem;
}

@media (900px < width <= 1040px) {
  .rail__start { gap: 6px; }
  .rail__item { padding-inline: 7px; }
  .rail__item > .material-icons { display: none; }
}
@media (max-width: 900px) {
  .rail {
    display: flex;
    align-items: stretch;
    gap: 0;
    height: var(--mobile-nav-height);
    padding: 3px;
    background: var(--surface-raised);
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-pill);
    box-shadow: var(--shadow-md);
  }
  .rail__start { flex: 1; min-width: 0; align-items: stretch; gap: 0; margin-inline-start: 0; }
  /* Connection feedback must not reserve a fourth, empty tab while healthy. */
  .rail__start > :deep(.connection-slot) {
    position: absolute;
    inset-block-end: calc(100% + 8px);
    inset-inline-start: calc(50% - 22px);
  }
  .rail__start :deep(.connection-status) {
    background: var(--surface-raised);
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-pill);
  }
  .rail__nav {
    display: grid;
    flex: 1;
    grid-auto-flow: column;
    grid-auto-columns: minmax(0, 1fr);
    align-items: stretch;
    gap: 2px;
    min-width: 0;
  }
  .rail__item {
    flex-direction: column;
    gap: 4px;
    min-width: 0;
    min-height: 44px;
    padding-inline: 0;
    border-radius: var(--radius-pill);
    color: var(--text-muted);
    touch-action: manipulation;
  }
  .rail__item--active { color: var(--text); background: transparent; }
  .rail__item--active .rail__label { font-weight: 600; }
  .rail__item > .material-icons, .rail__icon { font-size: 1.05rem; width: 1em; height: 1em; }
  .rail__label { font-size: 0.625rem; line-height: 1.2; }
  .rail__badge { position: absolute; top: 4px; right: max(8px, calc(50% - 24px)); }
  .rail__settings-dot { top: 4px; right: calc(50% - 19px); border-color: var(--surface-raised); }
  .rail__item:active { background: var(--surface-active); }
  @media (hover: none) {
    .rail__item:hover:not(:active) { background: transparent; }
    .rail__item:not(.rail__item--active):hover:not(:active) { color: var(--text-muted); }
  }
}
</style>
