<template>
  <h2 v-if="!editing && view !== 'providers'" class="settings__title">{{ view === 'providers' ? 'Model providers' : view === 'runtime' ? 'Runtime environments' : 'Agents & models' }}</h2>
  <p v-if="!editing && view !== 'providers'" class="settings__intro">{{ view === 'agents' ? 'Choose an agent to edit its reusable configuration. Provider connections and runtime details have their own views.' : view === 'providers' ? 'Manage model access separately from your saved agents.' : 'Advanced container environments and image readiness.' }}</p>
  <SettingsSectionNav v-show="!editing" :model-value="view" :items="views" label="Agents & models view" nav-id="agents-views" @update:model-value="selectView" />
  <section v-show="view === 'agents'" id="agents-views-panel-agents" role="tabpanel" aria-labelledby="agents-views-agents">
    <AgentProfiles ref="profiles" @editing="editing = $event" />
  </section>
  <section v-show="view === 'providers'" id="agents-views-panel-providers" role="tabpanel" aria-labelledby="agents-views-providers">
    <ModelIntegrations v-if="providersVisited" />
  </section>
  <section v-show="view === 'runtime'" id="agents-views-panel-runtime" role="tabpanel" aria-labelledby="agents-views-runtime">
    <p v-if="!store.catalogLoaded" class="caption muted" :role="store.catalogError ? 'alert' : 'status'">{{ store.catalogError || 'Loading environments…' }} <button v-if="store.catalogError" class="btn btn--sm" @click="actions.loadCatalog(true)">Retry environments</button></p>
    <details id="agent-sets" class="settings-disclosure" open>
      <summary><span class="grow">Container environments</span><span class="caption dim">Agent sets</span></summary>
      <div class="catalog-body">
        <p class="caption muted">Agents and new chats inherit the global environment unless overridden. This does not change running containers.</p>
        <p v-if="store.catalogLoaded && !store.catalog.agent_sets?.length" class="caption muted">No environments reported.</p>
        <div v-for="set in store.catalog.agent_sets || []" :key="set.name" class="line runtime-environment">
          <strong>{{ set.name }}</strong><span v-if="set.image" class="caption dim mono grow">{{ set.image }}</span>
          <span class="chip" :class="set.ready === true ? 'chip--success' : set.ready === false ? 'chip--warning' : ''">{{ set.ready === true ? 'Ready' : set.ready === false ? 'Not ready' : 'Readiness unknown' }}</span>
        </div>
      </div>
    </details>
  </section>
</template>
<script setup>
import { ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { actions, store } from '../../store'
import AgentProfiles from './AgentProfiles.vue'
import ModelIntegrations from './ModelIntegrations.vue'
import SettingsSectionNav from './SettingsSectionNav.vue'
const route = useRoute(), view = ref('agents'), editing = ref(false), providersVisited = ref(false), profiles = ref(null)
const views = [{ key: 'agents', label: 'Agents' }, { key: 'providers', label: 'Model providers' }, { key: 'runtime', label: 'Runtime' }]
function selectView (key) { view.value = key; if (key === 'providers') providersVisited.value = true }
function revealSetting (id) {
  if (['model-integrations', 'available-models'].includes(id)) selectView('providers')
  else if (id === 'agent-sets') selectView('runtime')
  else if (['agent-profiles', 'system-agent-settings'].includes(id) || /^(profile-|agent-config-|agent-dream|agent-extensions)/.test(id)) { selectView('agents'); profiles.value?.revealSetting?.(id) }
}
watch([() => route.hash, () => route.query.edit], ([hash, id]) => { if (typeof id === 'string') selectView('agents'); if (hash) revealSetting(hash.slice(1)) }, { immediate: true })
defineExpose({ revealSetting })
</script>
<style scoped>
.runtime-environment { flex-wrap: wrap; padding: 14px; }
.runtime-environment .mono { min-width: 0; overflow-wrap: anywhere; }
.catalog-body > p { margin: 12px 0 18px; line-height: 1.7; }
</style>
