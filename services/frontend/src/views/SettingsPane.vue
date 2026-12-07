<template>
  <div class="settings" :class="{ 'settings--large-ui': preferences.interfaceSize >= 150, 'settings--editor': editorBack }" data-skin-part="settings">
    <header class="settings__compact-head">
      <button v-if="section" type="button" class="btn settings__parent" :aria-label="`Back to ${parentLabel}`" @click="goUp">
        <span class="material-icons" aria-hidden="true">arrow_back</span><span>{{ parentLabel }}</span>
      </button>
      <div v-else class="settings__brand"><BrandMark />{{ brand.name }}</div>
      <WorkspaceSearchButton v-if="section" class="settings__compact-search" label="Search settings" aria-label="Search settings" scope="settings" />
    </header>

    <aside class="settings__rail" aria-label="Settings sidebar">
      <RouterLink class="settings__rail-title" to="/settings" aria-label="Settings index">Categories</RouterLink>
      <WorkspaceSearchButton class="settings__rail-search" label="Search settings" scope="settings" shortcut="/" />
      <nav ref="tree" class="settings__tree scroll-y" aria-label="Settings categories">
        <section v-for="group in groups" :key="group" class="settings__group">
          <h2>{{ group }}</h2>
          <ul class="settings__nav-list">
            <li v-for="item in sectionsIn(group)" :key="item.key">
              <RouterLink :to="settingsPath(item.key)" class="settings__category" :class="{ 'settings__category--branch': item.key === category }"
                :aria-current="item.key === category && !destination ? 'page' : undefined">
                <span class="material-icons" aria-hidden="true">{{ item.icon }}</span><span>{{ item.label }}</span>
                <span v-if="item.key === 'system' && health === 'degraded'" class="settings__attention" aria-label="Needs attention" role="img" />
              </RouterLink>
              <ul v-if="item.key === category && destination && item.destinations" class="settings__nav-list settings__branch" :aria-label="item.label">
                <li v-for="child in item.destinations" :key="child.key">
                  <RouterLink :to="settingsPath(item.key, child.key)" class="settings__child" :aria-current="child.key === destination ? 'page' : undefined">{{ child.label }}</RouterLink>
                </li>
              </ul>
            </li>
          </ul>
        </section>
      </nav>
    </aside>

    <div ref="body" class="settings__body scroll-y" tabindex="-1" @scroll.passive="rememberScroll">
      <div class="settings__inner" :class="{ 'settings__inner--wide': wide }">
        <nav v-if="section && !editorBack" class="settings__breadcrumbs" aria-label="Settings path">
          <RouterLink to="/settings">Settings</RouterLink>
          <template v-if="destination">
            <span class="material-icons" aria-hidden="true">chevron_right</span><RouterLink :to="settingsPath(category)">{{ section.label }}</RouterLink>
          </template>
        </nav>
        <div v-if="store.refreshError" class="settings-state settings-state--warning" role="status">{{ store.refreshError }} <button class="btn btn--sm" type="button" @click="actions.refreshAll()">Retry workspace data</button></div>

        <template v-if="!section">
          <SettingsPageHeader title="Settings" :scope="false" />
          <p class="settings__desktop-intro muted">Choose a category in the sidebar, or search for a setting.</p>
          <WorkspaceSearchButton class="settings__index-search" label="Find a setting" aria-label="Search settings" scope="settings" />
          <RouterLink v-if="health === 'degraded' && isAdmin" class="settings-state settings-state--warning settings__health" to="/settings/system">
            <span class="material-icons" aria-hidden="true">warning_amber</span><span>System needs attention</span><span class="material-icons" aria-hidden="true">chevron_right</span>
          </RouterLink>
          <nav class="settings__index" aria-label="All settings">
            <section v-for="group in groups" :key="group" class="settings__index-group">
              <h2 class="setting__group-title">{{ group }}</h2>
              <SettingsLinkRow v-for="item in sectionsIn(group)" :key="item.key" :to="settingsPath(item.key)" :icon="item.icon" :label="item.label" />
            </section>
          </nav>
          <footer class="settings__footer"><span class="caption muted">Build information</span><BuildVersionPill :client-system="clientBuildInfo" :server-system="store.system" /></footer>
        </template>

        <template v-if="hub">
          <div class="settings__hub-tile material-icons" aria-hidden="true">{{ section.icon }}</div>
          <SettingsPageHeader :title="section.label" :description="section.description" />
          <nav class="settings__destination-list" :aria-label="`${section.label} pages`">
            <SettingsLinkRow v-for="child in section.destinations" :key="child.key" :to="settingsPath(category, child.key)" :icon="child.icon" :label="child.label" :description="child.description" />
          </nav>
        </template>
        <!-- Keep a category's drafts mounted as it moves between its hub and child pages. -->
        <div v-if="section && hasVisited" v-show="!hub || section.hubContent" class="settings__pane" :key="category">
          <component :is="panes[category]" ref="pane" v-bind="section.hubContent ? { hub } : {}" />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { actions, health, store } from '../store'
import { SETTINGS_SECTIONS, settingsPath, settingsTargetId } from '../settings-registry.js'
import { provideSettingsContext } from '../settings-destination.js'
import { preferences } from '../preferences.js'
import { account } from '../auth-session.js'
import { brand } from '../brand.js'
import WorkspaceSearchButton from '../components/WorkspaceSearchButton.vue'
import { useWorkspaceSearch } from '../workspace-search.js'
import BuildVersionPill from '../components/BuildVersionPill.vue'
import BrandMark from '../components/BrandMark.vue'
import SettingsPageHeader from '../components/settings/SettingsPageHeader.vue'
import SettingsLinkRow from '../components/settings/SettingsLinkRow.vue'
import SettingsPaneFallback from '../components/settings/SettingsPaneFallback.vue'
import { backTo } from '../router.js'

const clientBuildInfo = __CLIENT_BUILD_INFO__
const route = useRoute(), router = useRouter(), openSearch = useWorkspaceSearch()
const body = ref(null), tree = ref(null), pane = ref(null)
const isAdmin = computed(() => account.user?.role === 'admin')
const allowed = computed(() => SETTINGS_SECTIONS.filter(section => isAdmin.value || section.member))
const groups = computed(() => [...new Set(allowed.value.map(section => section.group))])
const sectionsIn = group => allowed.value.filter(item => item.group === group)
const section = computed(() => allowed.value.find(item => item.key === route.params.tab))
const category = computed(() => section.value?.key || '')
const destination = computed(() => section.value?.destinations?.find(item => item.key === route.params.destination)?.key || '')
const hub = computed(() => Boolean(section.value?.destinations && !destination.value))
const editorBack = shallowRef(null)
const parentLabel = computed(() => editorBack.value?.label || (destination.value ? section.value.label : 'Settings'))
const wide = computed(() => ['usage', 'apps', 'api-keys'].includes(category.value) || destination.value === 'providers' || (category.value === 'model-tiers' && destination.value === 'overview'))
const lastLeafCategory = ref('')
const hasVisited = computed(() => Boolean(!hub.value || section.value?.hubContent || lastLeafCategory.value === category.value))
watch([category, hub], ([key, isHub], [previous] = []) => {
  if (key !== previous) lastLeafCategory.value = ''
  if (key && !isHub) lastLeafCategory.value = key
}, { immediate: true, flush: 'sync' })
provideSettingsContext({ section, destination, editorBack })
const panes = Object.fromEntries(SETTINGS_SECTIONS.map(item => [item.key, defineAsyncComponent({
  loader: item.load, loadingComponent: SettingsPaneFallback, errorComponent: SettingsPaneFallback, delay: 120, timeout: 20000
})]))

function goUp () {
  if (editorBack.value) return editorBack.value.close()
  const parent = destination.value ? settingsPath(category.value) : '/settings'
  // Assigning location.hash can create a native entry before Vue Router
  // canonicalizes it. Its recorded predecessor may not be the actual parent.
  return window.history.state?.settingsRedirectedAnchor ? router.push(parent) : backTo(parent)
}

const positions = new Map()
let revealed = '', scrollKey = route.path, pendingHeading = false, observer, navObserver, render = 0, scrollPending = false
const visible = element => Boolean(element?.getClientRects?.().length)
const isList = () => !section.value || hub.value
function rememberScroll () {
  if (!scrollPending && scrollKey === route.path && isList() && body.value) positions.set(scrollKey, body.value.scrollTop)
}
function settleView () {
  if (!body.value) return
  const id = settingsTargetId(route.hash)
  const key = `${route.path}#${id}`
  if (id && revealed !== key && !hub.value) {
    pane.value?.revealSetting?.(id)
    const target = document.getElementById(id)
    if (target && body.value.contains(target)) {
      for (let current = target; current && current !== body.value; current = current.parentElement) {
        if (current.tagName === 'DETAILS') current.open = true
      }
      if (visible(target)) {
        body.value.querySelector('.settings__target')?.classList.remove('settings__target')
        const headingTarget = target.querySelector('[data-settings-heading]')
        const focus = headingTarget || (target.tagName === 'DETAILS' ? target.querySelector('summary') || target : target)
        if (!focus.matches('input, select, textarea, button, a, summary')) focus.setAttribute('tabindex', '-1')
        focus.classList.add('settings__target')
        focus.focus({ preventScroll: true })
        focus.scrollIntoView({ block: headingTarget ? 'nearest' : 'center', behavior: 'instant' })
        revealed = key
        pendingHeading = false
        return
      }
    }
  }
  if (pendingHeading) {
    const heading = [...body.value.querySelectorAll('[data-settings-heading]')].find(visible)
    if (!heading) return
    heading.focus({ preventScroll: true })
    pendingHeading = false
  }
}
function revealRail () {
  const current = tree.value?.querySelector('[aria-current="page"]')
  if (visible(current)) current.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' })
}
watch([() => route.path, () => route.hash], async ([path, hash], [previous, oldHash]) => {
  if (route.name !== 'settings') return
  const turn = ++render
  const moved = path !== previous
  pendingHeading = moved || (oldHash && !hash)
  scrollPending = true
  revealed = ''
  await nextTick()
  if (turn !== render || !body.value) return
  body.value.querySelector('.settings__target')?.classList.remove('settings__target')
  if (moved) {
    scrollKey = path
    body.value.scrollTop = isList() ? positions.get(path) || 0 : 0
    const backRow = isList() && previous?.startsWith(`${path}/`) && [...body.value.querySelectorAll('[data-settings-link]')]
      .find(link => previous === link.dataset.settingsLink || previous.startsWith(`${link.dataset.settingsLink}/`))
    if (visible(backRow)) {
      backRow.focus({ preventScroll: true })
      backRow.scrollIntoView({ block: 'nearest', behavior: 'instant' })
      pendingHeading = false
    }
    revealRail()
  }
  scrollPending = false
  settleView()
})
function openLinkedSearch (query) {
  if (typeof query === 'string' && query.trim()) openSearch('settings', { query })
}
watch(() => route.query.q, openLinkedSearch)
onMounted(() => {
  observer = new MutationObserver(settleView)
  observer.observe(body.value, { childList: true, subtree: true, attributes: true, attributeFilter: ['style', 'hidden', 'open'] })
  navObserver = new ResizeObserver(revealRail)
  if (tree.value) navObserver.observe(tree.value)
  settleView()
  openLinkedSearch(route.query.q)
})
onBeforeUnmount(() => { observer?.disconnect(); navObserver?.disconnect() })
</script>
