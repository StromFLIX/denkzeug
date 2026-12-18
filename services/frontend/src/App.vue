<template>
  <div class="app-frame" :class="{ 'app-frame--desktop-overlay': desktopOverlay }">
    <div v-if="desktopOverlay" class="desktop-titlebar" aria-hidden="true" />
    <EnvironmentBanner />
    <BackupBanner v-if="!gate" :key="account.user?.id" />
    <AccountGate v-if="showAccountGate" :fragment="authFragment" @done="authFragment = null" />
    <ReauthDialog />
    <main v-if="showShell && isPairing" :key="shellKey" class="shell__pairing">
      <RouterView />
    </main>
  <div v-else-if="showShell" :key="shellKey" class="shell" data-skin-part="shell" :style="{ '--side-width': `${sideWidth}px` }" :class="{ 'shell--detail': hasSelection, 'shell--full': fullPage, 'shell--settings-page': settingsPage, 'shell--settings': isSettings, 'shell--large-ui': preferences.interfaceSize >= 150, 'shell--collapsed': sideCollapsed }">
    <NavRail class="shell__rail" :mobile="mobile" :sidebar-collapsed="sideCollapsed" @open-sidebar="openSidebar" />
    <template v-if="!fullPage">
      <aside v-show="!sideCollapsed" data-skin-part="sidebar" id="shell-sidebar" class="shell__side pane-sidebar">
        <SidePanel :mobile="mobile" :is-chat-active="isChatActive">
          <template v-if="showAgentRail" #agents><AgentRail /></template>
        </SidePanel>
        <div
          class="shell__grip"
          :class="{ 'shell__grip--active': dragging }"
          role="separator" aria-label="Resize sidebar" aria-orientation="vertical"
          :aria-valuenow="sideWidth" :aria-valuemin="260" :aria-valuemax="560" tabindex="0"
          @pointerdown="startDrag" @keydown="resizeKeys"
          @dblclick="resetWidth"
        />
      </aside>
    </template>

    <main class="shell__main" data-skin-part="main">
      <RouterView />
    </main>

    <CommandPalette v-model="searchOpen" :entry="searchEntry" :mobile="mobile" />
    <McpLoginDialog />

  </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import EnvironmentBanner from './components/EnvironmentBanner.vue'
import BackupBanner from './components/BackupBanner.vue'
import NavRail from './components/NavRail.vue'
import AccountGate from './components/AccountGate.vue'
import ReauthDialog from './components/ReauthDialog.vue'
import { account, initialAuthFragment } from './auth-session.js'
import { accountApi, canOpenRoute } from './account.js'
import AgentRail from './components/AgentRail.vue'
import SidePanel from './components/SidePanel.vue'
import CommandPalette from './components/CommandPalette.vue'
import McpLoginDialog from './components/McpLoginDialog.vue'
import { actions } from './store'
import { currentTokens, preferences } from './preferences'
import { syncSystemBars } from './system-bars'
import { useChatActivity } from './chat-activity'
import { provideWorkspaceSearch } from './workspace-search.js'

const desktopOverlay = (globalThis.denkzeugDesktop || globalThis.nautionetteDesktop)?.windowControlsOverlay === true
const DEFAULT_WIDTH = 320
const route = useRoute()
const router = useRouter()
const selectedChatId = computed(() => route.name === 'chats' ? route.params.id || '' : '')
const isChatActive = useChatActivity(selectedChatId, preferences, () => route.fullPath)
const searchOpen = ref(false)
const searchEntry = ref({ scope: 'all' })
const sideWidth = computed({ get: () => preferences.sideWidth, set: value => { preferences.sideWidth = value } })
const dragging = ref(false)
const authFragment = ref(initialAuthFragment)
// While startup auth is still checking, keep the login gate hidden so returning
// users go straight into the chat composer without flashing workspace-login UI.
const startupAuth = computed(() => !account.ready && !authFragment.value)
const gate = computed(() => !account.ready || !account.user || account.user.must_change_password || Boolean(authFragment.value))
const showAccountGate = computed(() => gate.value && !startupAuth.value)
const showShell = computed(() => !gate.value || (startupAuth.value && welcomeOpen.value))
const shellKey = ref('session')
watch(() => account.user?.id, (next, prev) => {
  if (prev && next && prev !== next) shellKey.value = next
})

const welcomeOpen = computed(() => route.name === 'chats' && !route.params.id && route.query.welcome === '1')
const isPairing = computed(() => route.name === 'cli-pairing')
const hasSelection = computed(() => isPairing.value || Boolean(route.params.id || route.params.name) || welcomeOpen.value || (route.name === 'workflows' && route.query.view === 'runs'))
// Settings replaces the list, but keeps the main navigation in reach.
const isSettings = computed(() => route.name === 'settings')
const fullPage = computed(() => isSettings.value || isPairing.value)
const settingsPage = computed(() => isSettings.value && Boolean(route.params.tab))
const mobileMedia = window.matchMedia('(max-width: 900px)')
const mobile = ref(mobileMedia.matches)
const updateMobile = event => { mobile.value = event.matches }
// Keep the desktop preference without hiding the list on narrow screens.
const sideCollapsed = computed(() => !mobile.value && preferences.sideCollapsed)
const showAgentRail = computed(() => account.user?.role === 'admin' && route.name === 'chats' && route.query.archive !== '1')

function openSidebar () {
  if (!mobile.value) preferences.sideCollapsed = false
}

watch([() => preferences.theme, currentTokens, hasSelection, fullPage, mobile],
  ([theme, tokens, detail, full, narrow]) => syncSystemBars(theme, tokens, narrow && !detail && !full),
  { immediate: true, flush: 'post' })

let stopDrag = () => {}
watch([sideCollapsed, fullPage, mobile], ([collapsed, full, narrow]) => {
  if (collapsed || full || narrow) stopDrag()
})
function startDrag (event) {
  if (event.button !== 0) return
  event.preventDefault()
  stopDrag()
  dragging.value = true
  const origin = event.clientX
  const start = sideWidth.value
  const move = (moveEvent) => {
    sideWidth.value = Math.round(Math.min(560, Math.max(260, start + moveEvent.clientX - origin)))
  }
  stopDrag = () => {
    dragging.value = false
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', stopDrag)
    window.removeEventListener('pointercancel', stopDrag)
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', stopDrag)
  window.addEventListener('pointercancel', stopDrag)
}

function resetWidth () {
  sideWidth.value = DEFAULT_WIDTH
}

function resizeKeys (event) {
  if (!['ArrowLeft', 'ArrowRight', 'Home'].includes(event.key)) return
  event.preventDefault()
  if (event.key === 'Home') resetWidth()
  else sideWidth.value = Math.min(560, Math.max(260, sideWidth.value + (event.key === 'ArrowRight' ? 10 : -10)))
}

function openSearch (scope = 'all', options = {}) {
  if (gate.value) return
  searchEntry.value = { ...options, scope }
  searchOpen.value = true
}
provideWorkspaceSearch(openSearch)
watch([gate, () => account.epoch], () => { searchOpen.value = false })

function shortcuts (event) {
  if (isPairing.value || event.defaultPrevented || event.isComposing || event.keyCode === 229) return
  if (!gate.value && !searchOpen.value && route.name === 'settings' && event.key === '/' && !event.ctrlKey && !event.metaKey && !event.altKey &&
      !event.target.closest?.('input, textarea, select, [contenteditable], [role="dialog"]')) {
    event.preventDefault()
    if (!event.repeat) openSearch('settings')
  } else if ((event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'k' && !gate.value) {
    event.preventDefault()
    if (event.repeat) return
    if (searchOpen.value) searchOpen.value = false
    else openSearch()
  } else if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key === ',') {
    event.preventDefault()
    if (!gate.value) router.push('/settings')
  }
}

watch([gate, () => account.epoch], ([blocked]) => {
  actions.resetAccount()
  if (!blocked) { actions.connect(); actions.refreshAll().catch(() => {}) }
})
watch([() => route.fullPath, () => account.user?.role, gate], () => {
  if (!gate.value && !canOpenRoute(route)) router.replace('/chats')
}, { immediate: true })

onMounted(() => {
  mobileMedia.addEventListener('change', updateMobile)
  accountApi.initialize()
  window.addEventListener('keydown', shortcuts)
})
onUnmounted(() => {
  mobileMedia.removeEventListener('change', updateMobile)
  actions.disconnect()
  stopDrag()
  window.removeEventListener('keydown', shortcuts)
})
</script>

<style scoped>
.app-frame {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

/* This strip is outside scrollable/interactive content, including modal
   backdrops. Electron draws the native caption buttons above its right edge.
   Physical CSS pixels intentionally do not follow the app's font-size setting. */
.app-frame--desktop-overlay { padding-top: 32px; }
.desktop-titlebar {
  position: fixed;
  inset: 0 0 auto;
  height: 32px;
  z-index: 10000;
  background: #202020;
  -webkit-app-region: drag;
  app-region: drag;
  user-select: none;
}
:global(.desktop-fullscreen) .app-frame--desktop-overlay { padding-top: 0; }
:global(.desktop-fullscreen) .desktop-titlebar { display: none; }

.shell__pairing {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.shell {
  flex: 1;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  grid-template-rows: auto minmax(0, 1fr);
  height: 100%;
  min-width: 0;
  min-height: 0;
  background: var(--surface-app);
}

.shell--full,
.shell--collapsed {
  grid-template-columns: minmax(0, 1fr);
}

@media (width > 900px) {
  .shell__rail { grid-column: 1 / -1; }
  .shell:not(.shell--full, .shell--collapsed), .shell--settings { --article-offset: var(--side-width); }

  /* An open publication takes over the chat area, not the global navigation. */
  .shell:has(.workspace-explorer) { grid-template-columns: minmax(0, 1fr); --article-offset: 0px; }
  .shell:has(.workspace-explorer) > .shell__side { display: none; }
}
/* Match the compact Settings index: its category rail no longer takes a column. */
@media (900px < width <= 1024px) {
  .shell--settings.shell--large-ui { --article-offset: 0px; }
}

.shell__side {
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  inline-size: var(--side-width);
}

.shell__grip {
  position: absolute;
  top: 0;
  right: -3px;
  width: 7px;
  height: 100%;
  cursor: col-resize;
  z-index: 5;
}

.shell__grip::after {
  content: '';
  position: absolute;
  inset: 0 3px;
  background: transparent;
  transition: background var(--transition);
}

.shell__grip:hover::after,
.shell__grip--active::after {
  background: var(--accent);
}

.shell__main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
  background: var(--surface-app);
}

@media (max-width: 900px) {
  .shell {
    position: relative;
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr);
  }

  /* The dock belongs to indexes. Inside settings, the parent control is the exit. */
  .shell--full:not(.shell--settings-page) .shell__main {
    padding-bottom: calc(var(--mobile-nav-clearance) + 10px);
  }
  .shell--settings-page .shell__main { padding-bottom: env(safe-area-inset-bottom); }
  .shell--settings-page .shell__rail { display: none; }

  .shell__side {
    grid-row: 1;
    inline-size: 100%;
    border-inline-end: none;
  }

  .shell__grip {
    display: none;
  }

  .shell__main {
    display: none;
  }

  .shell--detail .shell__side {
    display: none;
  }

  .shell--detail .shell__main,
  .shell--full .shell__main {
    display: flex;
    grid-row: 1;
  }

  /* A detail view is the whole screen: its own back button is the way out. */
  .shell--detail:not(.shell--full) .shell__rail {
    display: none;
  }

  .shell__rail {
    position: absolute;
    z-index: 3;
    inset-inline: max(12px, env(safe-area-inset-left)) max(12px, env(safe-area-inset-right));
    inset-block-end: var(--mobile-nav-bottom);
    margin-inline: auto;
    max-inline-size: 15rem;
  }
}
</style>
