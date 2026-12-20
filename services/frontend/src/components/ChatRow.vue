<template>
  <div class="chat-list-item" :class="{ 'chat-list-item--menu-open': menuOpen, 'chat-list-item--unread': unread, 'chat-list-item--left': preferences.chatStatusPosition === 'left', 'chat-list-item--details': preferences.chatRowLayout === 'details', 'chat-list-item--has-tags': tags.length }" :data-tree-depth="treeDepth">
    <RouterLink
      :to="chatLocation(chat.id)" :aria-label="chat.title" :aria-describedby="tags.length ? `${statusId} ${tagsId}` : statusId" aria-haspopup="menu" :aria-expanded="menuOpen"
      @click.capture="guardNavigation" @keydown="openContextMenu"
      class="row-item" :class="{
        'row-item--active': activeRouteId === chat.id,
        'row-item--running': active,
        'row-item--unread': unread
      }"
    >
      <span class="row-item__title truncate" :title="chat.title">{{ chat.title }}</span>
      <span v-if="tags.length" :id="tagsId" class="sr-only">{{ tags.map(tag => (tag.prefix || '') + tag.label).join(' · ') }}</span>
      <span v-if="tags.length" class="chat-list-item__tags" aria-hidden="true">
        <span v-for="tag in tags" :key="tag.key" class="chat-list-item__tag" :class="{ 'chat-list-item__tag--count': tag.key === 'workspace' }" :title="tag.title || ((tag.prefix || '') + tag.label)">
          <AgentAvatar v-if="tag.agent" :agent="tag.agent" />
          <span v-else class="material-icons" aria-hidden="true">{{ tag.icon }}</span>
          <span class="truncate">{{ tag.label }}</span>
        </span>
      </span>
      <q-menu ref="contextMenu" v-model="menuOpen" context-menu anchor="bottom right" self="top right" class="pick-menu">
        <ChatMenuItems :chat="chat" :unread="chat.unread" :read-busy="readBusy === chat.id"
          :title-busy="titleBusy" :has-messages="Boolean(chat.message_count)" :settings-busy="settingsBusy" :branch-busy="branchBusy" @branch="branch"
          @toggle-unread="$emit('toggle-unread', chat, $event)" @rename="rename" @regenerate-title="regenerateTitle"
          @toggle-timeout="save({ timeout_exempt: $event })" @delete="remove" />
      </q-menu>
    </RouterLink>
    <div class="chat-list-item__meta">
      <div class="chat-list-item__status">
        <button v-if="treeCount" type="button" class="chat-list-item__tree"
          :aria-label="`${treeOpen ? 'Collapse' : 'Expand'} agent chats for ${chat.title} (${treeCount})`"
          :aria-expanded="treeOpen" :aria-controls="treeOpen ? treeChildrenId : undefined"
          :aria-describedby="statusId" :title="`${treeCount} agent ${treeCount === 1 ? 'chat' : 'chats'} · ${statusLabel}`"
          @click="$emit('toggle-tree', chat.id)">
          <ChatStatus :id="statusId" :active="active" :unread="unread" lined :label="statusLabel" />
          <span class="chat-list-item__count" aria-hidden="true">{{ treeCount > 99 ? '99+' : treeCount }}</span>
        </button>
        <ChatStatus v-else :id="statusId" :active="active" :unread="unread" :label="statusLabel" />
      </div>
      <div class="chat-list-item__trailing">
        <span class="row-item__time" :title="activityAt ? `Last activity ${fullTime(activityAt)}` : undefined">{{ shortTime(activityAt) }}</span>
        <button
          type="button" class="btn btn--icon btn--sm chat-list-item__menu"
          :aria-label="`Options for ${chat.title}`" aria-haspopup="true" :aria-expanded="menuOpen"
          :title="activityAt ? `Last activity ${fullTime(activityAt)}` : undefined"
          @click="contextMenu.show($event)"
        >
          <span class="material-icons" aria-hidden="true">more_vert</span>
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, useId } from 'vue'
import { useQuasar } from 'quasar'
import { useRoute, useRouter } from 'vue-router'
import { fullTime, shortTime } from '../format'
import { chatActivityAt } from '../chat-order'
import { chatLocation } from '../router'
import { api } from '../api'
import { actions, store } from '../store'
import { preferences } from '../preferences'
import { chatRowTags } from '../chat-row-tags.js'
import AgentAvatar from './AgentAvatar.vue'
import { chatCache } from '../chat-cache'
import { chatDrafts } from '../chat-drafts'
import ChatMenuItems from './ChatMenuItems.vue'
import ChatStatus from './ChatStatus.vue'
import { useChatBranch } from '../chat-branch'

const props = defineProps({
  chat: { type: Object, required: true },
  activeRouteId: { type: String, default: '' },
  readBusy: { type: String, default: '' },
  treeDepth: { type: Number, default: 0 },
  treeAnswering: { type: Boolean, default: false },
  treeActivityAt: { type: Number, default: 0 },
  treeCount: { type: Number, default: 0 },
  treeOpen: { type: Boolean, default: false },
  treeChildrenId: { type: String, default: '' }
})
defineEmits(['toggle-unread', 'toggle-tree'])

const $q = useQuasar()
const route = useRoute()
const router = useRouter()
const menuOpen = ref(false)
const contextMenu = ref(null)

function guardNavigation (event) {
  // Touch release may synthesize a click after the hold opened the menu.
  if (!menuOpen.value) return
  event.preventDefault()
  event.stopImmediatePropagation()
}

function openContextMenu (event) {
  if (event.key !== 'ContextMenu' && !(event.key === 'F10' && event.shiftKey)) return
  event.preventDefault()
  contextMenu.value?.show(event)
}
const titleBusy = ref(false)
const settingsBusy = ref(false)
const { branch, branchBusy } = useChatBranch(() => props.chat)
const statusId = useId(), tagsId = useId()
const tags = computed(() => chatRowTags(props.chat, preferences, store.agentNavigation.agents, store.workflows))
const active = computed(() => props.chat.answering || props.treeAnswering)
const unread = computed(() => Boolean(props.chat.unread))
const statusLabel = computed(() => [
  props.chat.answering ? 'Active' : props.treeAnswering ? 'Agent chats active' : 'Inactive',
  unread.value ? 'Unread messages' : ''
].filter(Boolean).join(' · '))
const activityAt = computed(() => props.treeActivityAt || chatActivityAt(props.chat))

// List actions must not open the conversation or act on whichever chat is open.
async function save (fields) {
  const id = props.chat.id
  if (settingsBusy.value) return
  settingsBusy.value = true
  try {
    await api.updateChat(id, fields)
    await actions.loadChats()
  } catch (error) {
    $q.notify({ type: 'negative', message: error.message })
  } finally {
    settingsBusy.value = false
  }
}

function rename () {
  const { id, title } = props.chat
  $q.dialog({
    title: 'Rename chat',
    prompt: { model: title, type: 'text', outlined: true },
    cancel: true
  }).onOk(async (title) => {
    try {
      await api.updateChat(id, { title })
      await actions.loadChats()
    } catch (error) {
      $q.notify({ type: 'negative', message: error.message })
    }
  })
}

async function regenerateTitle () {
  if (titleBusy.value) return
  const id = props.chat.id
  titleBusy.value = true
  try {
    await api.regenerateChatTitle(id)
    await actions.loadChats()
    $q.notify({ type: 'positive', message: 'Chat title regenerated' })
  } catch (error) {
    $q.notify({ type: 'negative', message: error.message })
  } finally {
    titleBusy.value = false
  }
}

function remove () {
  const { id, title } = props.chat
  $q.dialog({ title: 'Delete chat', message: `Delete “${title}”?`, cancel: true })
    .onOk(async () => {
      try {
        await api.deleteChat(id)
        // Don't navigate away from another chat, including one opened while the
        // confirmation or request was pending.
        if (route.name === 'chats' && route.params.id === id) await router.push(chatLocation())
        await chatCache.remove(id)
        await chatDrafts.remove(id)
        await actions.loadChats()
      } catch (error) {
        $q.notify({ type: 'negative', message: error.message })
      }
    })
}
</script>

<style scoped>
/* Overlay sibling controls on a full-row link without nesting buttons inside it.
   Fixed metadata slots align tiles across rows, regardless of count or timestamp. */
.chat-list-item {
  --chat-menu-width: 2rem;
  --chat-target-height: 2rem;
  --chat-status-width: 1.75rem;
  --chat-base-title-height: max(2rem, calc(2 * var(--list-padding) * .6 + 1.25rem));
  --chat-title-line-height: var(--chat-base-title-height);
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  position: relative;
  width: 100%;
  min-width: 0;
}

.chat-list-item > .row-item {
  grid-area: 1 / 1 / 2 / 3;
  display: grid;
  grid-template-columns: subgrid;
  gap: 0;
  min-width: 0;
  max-width: 100%;
  min-height: 2rem;
  padding-block: calc(var(--list-padding) * 0.6);
}
.chat-list-item:hover > .row-item { background: var(--surface-hover); }
.row-item__title { grid-area: 1 / 1; align-self: center; margin-inline-end: 6px; }

.chat-list-item--left > .row-item {
  padding-inline-start: calc(var(--chat-status-width) + 10px);
}
.chat-list-item--left .chat-list-item__status {
  position: absolute;
  inset-inline-start: 5px;
  top: 0;
  height: var(--chat-title-line-height);
}
.chat-list-item--details {
  --chat-detail-icon: .7rem;
}
.chat-list-item--details .row-item__title { font-size: .8125rem; line-height: 1.35; }
.chat-list-item--details .chat-status { width: var(--chat-detail-icon); height: var(--chat-detail-icon); }
.chat-list-item--left.chat-list-item--details { --chat-status-width: 1.2rem; }

.chat-list-item--has-tags {
  --chat-title-line-height: var(--chat-detail-title-height);
}
.chat-list-item--has-tags > .row-item {
  grid-template-rows: var(--chat-title-line-height) auto;
  padding-block: 0 max(4px, calc(.35 * var(--list-padding)));
}
.chat-list-item--has-tags .chat-list-item__meta,
.chat-list-item--has-tags .chat-list-item__status { height: var(--chat-title-line-height); }

/* Keep the independent controls' hit areas without sizing the first text line to them. */
.chat-list-item--has-tags .chat-list-item__trailing { height: 100%; grid-template-rows: minmax(0, 1fr); }
.chat-list-item--has-tags .chat-list-item__menu,
.chat-list-item--has-tags .chat-list-item__tree {
  align-self: start;
  height: max(var(--chat-target-height), var(--chat-title-line-height));
  padding-block-end: max(0px, calc(var(--chat-target-height) - var(--chat-title-line-height)));
}
.chat-list-item--has-tags .chat-list-item__count { inset-block-start: calc(var(--chat-title-line-height) / 2 - .75rem); }
.chat-list-item--details .chat-list-item__trailing > .row-item__time { font-size: .6rem; }
.chat-list-item--left.chat-list-item--details .chat-list-item__tree {
  inset-inline-start: calc(var(--chat-status-width) + 5px - var(--chat-target-height));
  width: var(--chat-target-height);
  justify-items: start;
  padding-inline-start: calc(var(--chat-target-height) - 5px - (var(--chat-status-width) + var(--chat-detail-icon)) / 2);
}
.chat-list-item__tags {
  display: flex;
  grid-area: 2 / 1 / 3 / 3;
  align-items: center;
  gap: .35rem;
  min-width: 0;
  overflow: hidden;
  padding-block-end: 1px;
  color: var(--text-muted);
}
.chat-list-item__tag {
  display: flex;
  align-items: center;
  min-width: 0;
  flex: 0 1 auto;
  gap: .2rem;
  font-size: .625rem;
  line-height: 1.3;
  white-space: nowrap;
  --agent-avatar-size: var(--chat-detail-icon);
  --agent-avatar-initials-size: .44rem;
}
.chat-list-item__tag + .chat-list-item__tag::before {
  content: '';
  inline-size: .12rem;
  block-size: .12rem;
  border-radius: 50%;
  background: var(--text-dim);
  flex: none;
  margin-inline-end: .14rem;
}
.chat-list-item__tag--count { flex-shrink: 0; }
.chat-list-item__tag > .truncate { min-width: 0; }
.chat-list-item__tag > .material-icons { color: var(--text-dim); font-size: var(--chat-detail-icon); flex: none; }

.chat-list-item__meta {
  grid-area: 1 / 2;
  z-index: 1;
  display: flex;
  align-items: center;
  gap: 4px;
  margin-inline-end: 4px;
  pointer-events: none;
}

.chat-list-item__status {
  display: grid;
  place-items: center;
  flex: none;
  width: var(--chat-status-width);
}
.chat-list-item__tree {
  position: relative;
  display: grid;
  place-items: center;
  width: 100%;
  min-height: 2rem;
  padding: 0;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-dim);
  font: inherit;
  cursor: pointer;
  pointer-events: auto;
}
.chat-list-item__tree:hover { background: var(--accent-soft); color: var(--text); }
.chat-list-item__tree:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
/* A flat corner badge is outside the tile's pulse and never changes its width.
   Large families show 99+; accessible names and tooltips retain the exact count. */
.chat-list-item__count {
  position: absolute;
  inset-inline-end: 0;
  inset-block-start: calc(50% - .9rem);
  min-width: .75rem;
  max-width: 100%;
  box-sizing: border-box;
  padding-inline: 1px;
  border-radius: .2rem;
  background: var(--surface-panel);
  color: var(--text-muted);
  font-size: .5625rem;
  line-height: 1.25;
  text-align: center;
  font-variant-numeric: tabular-nums;
  pointer-events: none;
}

/* Time and options share one stable slot; revealing options never moves text. */
.chat-list-item__trailing {
  display: grid;
  align-items: center;
  justify-items: center;
  flex: none;
  width: max(var(--chat-menu-width), 5em);
  min-width: 0;
  font-size: .6875rem;
}
.chat-list-item__trailing > * { grid-area: 1 / 1; }
.row-item__time {
  width: 100%;
  min-width: 0;
  padding-inline: 0;
  box-sizing: border-box;
  overflow: hidden;
  text-overflow: ellipsis;
  text-align: end;
  white-space: nowrap;
  /* The bundled Sora has proportional digits but no tabular alternates. */
  font-family: system-ui, sans-serif;
  font-variant-numeric: tabular-nums;
}
.chat-list-item__menu {
  width: var(--chat-menu-width);
  color: var(--text-muted);
  justify-self: end;
  pointer-events: auto;
}

/* Keep touch rows and tree toggles at least 44px. The link owns Quasar's
   cancellable touch hold; tree toggles remain independent sibling controls. */
@media (max-width: 900px), (pointer: coarse) {
  .chat-list-item {
    --chat-menu-width: 44px;
    --chat-target-height: 44px;
    --chat-base-title-height: max(44px, calc(2 * var(--list-padding) * .6 + 1.25rem));
    --chat-status-width: max(1.75rem, 44px);
  }
  .chat-list-item > .row-item,
  .chat-list-item__menu { min-height: 44px; }
  .chat-list-item__tree { min-width: 44px; min-height: 44px; }
}
.row-item__time { visibility: hidden; }

@media (hover: hover) and (pointer: fine) {
  .row-item__time { visibility: visible; }
  .chat-list-item__menu { opacity: 0; pointer-events: none; }
  .chat-list-item:is(:hover, :focus-within, .chat-list-item--menu-open) .row-item__time { visibility: hidden; }
  .chat-list-item:is(:hover, :focus-within, .chat-list-item--menu-open) .chat-list-item__menu {
    opacity: 1;
    pointer-events: auto;
  }
}

@media (max-width: 900px), (pointer: coarse) {
  .chat-list-item > .row-item { -webkit-touch-callout: none; user-select: none; }
  .row-item__time,
  .chat-list-item:is(:hover, :focus-within, .chat-list-item--menu-open) .row-item__time { visibility: visible; }
  .chat-list-item__menu,
  .chat-list-item:is(:hover, :focus-within, .chat-list-item--menu-open) .chat-list-item__menu {
    opacity: 0;
    pointer-events: none;
  }
  /* Hidden visually, not from assistive technology or keyboard navigation. */
  .chat-list-item .chat-list-item__menu:focus-visible { opacity: 1; pointer-events: auto; }
  .chat-list-item__trailing:has(.chat-list-item__menu:focus-visible) .row-item__time { visibility: hidden; }
}
</style>
