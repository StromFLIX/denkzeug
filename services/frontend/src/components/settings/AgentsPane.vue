<template>
  <AgentProfiles v-if="destination === 'saved-agents'" />
  <ModelIntegrations v-else-if="isAdmin && destination === 'providers'" />
  <section v-else-if="isAdmin && destination === 'runtime'" id="agent-sets">
    <SettingsPageHeader title="Runtime environments" description="Inspect container image readiness. Changing the default environment does not change running containers." />
    <p v-if="!store.catalogLoaded" class="caption muted" :role="store.catalogError ? 'alert' : 'status'">{{ store.catalogError || 'Loading environments…' }} <button v-if="store.catalogError" class="btn btn--sm" @click="actions.loadCatalog(true)">Retry environments</button></p>
    <div class="setting">
        <p v-if="store.catalogLoaded && !store.catalog.agent_sets?.length" class="caption muted">No environments reported.</p>
        <div v-for="set in store.catalog.agent_sets || []" :key="set.name" class="line runtime-environment">
          <strong>{{ set.name }}</strong><span v-if="set.image" class="caption dim mono grow">{{ set.image }}</span>
          <span class="chip" :class="set.ready === true ? 'chip--success' : set.ready === false ? 'chip--warning' : ''">{{ set.ready === true ? 'Ready' : set.ready === false ? 'Not ready' : 'Readiness unknown' }}</span>
        </div>
    </div>
  </section>
</template>
<script setup>
import { computed } from 'vue'
import { account } from '../../auth-session.js'
import { actions, store } from '../../store'
import { useSettingsDestination } from '../../settings-destination.js'
import AgentProfiles from './AgentProfiles.vue'
import ModelIntegrations from './ModelIntegrations.vue'
import SettingsPageHeader from './SettingsPageHeader.vue'
const destination = useSettingsDestination()
const isAdmin = computed(() => account.user?.role === 'admin')
</script>
<style scoped>
.runtime-environment { flex-wrap: wrap; padding: 14px; }
.runtime-environment .mono { min-width: 0; overflow-wrap: anywhere; }
</style>
