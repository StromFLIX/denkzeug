<template>
  <SettingsPageHeader title="Workspace" description="Adjust navigation, chat and accessibility. Changes are saved automatically on this device." :scope="false" />
  <nav class="settings-jumps" aria-label="Jump to a workspace section">
    <RouterLink v-for="group in WORKSPACE_GROUPS" :key="group" :to="{ hash: `#${groupId(group)}` }">{{ group }}</RouterLink>
  </nav>
  <section v-for="group in WORKSPACE_GROUPS" :id="groupId(group)" :key="group" class="setting">
    <h2 class="setting__group-title">{{ group }}</h2>
    <div v-for="field in fields.filter(item => item.group === group)" :id="field.key" :key="field.key" class="preference-row">
      <div class="grow">
        <label :for="`preference-${field.key}`" class="setting__label">{{ field.label }}</label>
        <p v-if="field.description" class="caption muted">{{ field.description }}</p>
      </div>
      <input v-if="field.type === 'boolean'" :id="`preference-${field.key}`" type="checkbox" role="switch"
        :checked="preferences[field.key]" :aria-checked="preferences[field.key]" @change="setPreference(field.key, $event.target.checked)" />
      <select v-else-if="field.type === 'select'" :id="`preference-${field.key}`" class="field preference-row__control"
        :value="field.options.some(([value]) => value === preferences[field.key]) ? preferences[field.key] : field.value" @change="selectValue(field, $event.target.value)">
        <option v-for="[value, label] in field.options" :key="value" :value="value">{{ label }}</option>
      </select>
      <div v-else class="row preference-row__control">
        <input :id="`preference-${field.key}`" class="field" type="number" :value="preferences[field.key]"
          :min="field.min" :max="field.max" :step="field.step" @change="numberValue(field, $event)" />
        <span class="caption dim">{{ field.unit }}</span>
      </div>
    </div>
  </section>
  <footer class="settings__footer">
    <span class="caption muted grow" :role="preferenceError ? 'alert' : 'status'">{{ preferenceError || 'Saved automatically on this device' }}</span>
    <button class="btn btn--sm btn--outline" @click="resetWorkspace">Reset workspace</button>
  </footer>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { api } from '../../api'
import { account } from '../../auth-session.js'
import { preferences, preferenceError, resetWorkspace, setPreference } from '../../preferences'
import SettingsPageHeader from './SettingsPageHeader.vue'
import { WORKSPACE_GROUPS, WORKSPACE_SETTINGS } from '../../preferences-schema'

const languages = ref([])
watch(() => account.epoch, async (epoch) => {
  languages.value = []
  try {
    const speech = await api.speech()
    if (account.epoch === epoch) languages.value = speech.languages || []
  } catch { /* The appliance can be offline. */ }
}, { immediate: true })
const fields = computed(() => WORKSPACE_SETTINGS.map(field => field.key === 'dictationLanguage'
  ? { ...field, options: [...field.options, ...languages.value.map(code => [code, languageName(code)])] }
  : field))
function languageName (code) {
  try { return new Intl.DisplayNames(undefined, { type: 'language' }).of(code) || code } catch { return code }
}

const groupId = group => `workspace-${group.toLowerCase().replace(/[^a-z]+/g, '-')}`

function selectValue (field, value) {
  setPreference(field.key, field.options.find(([option]) => String(option) === value)?.[0])
}
function numberValue (field, event) {
  if (!event.target.reportValidity() || event.target.value === '') return
  setPreference(field.key, Number(event.target.value))
}
</script>

<style scoped>
.preference-row { display: flex; align-items: center; gap: 28px; padding: 18px 0; border-bottom: 1px solid var(--border); }
.preference-row:last-child { border-bottom: 0; }
.preference-row__control { flex: none; width: 210px; }
.preference-row > input[type='checkbox'] { flex: none; margin: 0 4px; cursor: pointer; }
.preference-row__control input { width: 100%; }
@container settings-content (width < 30rem) {
  .preference-row { flex-wrap: wrap; gap: 12px; }
  .preference-row__control { flex-basis: 100%; width: 100%; }
}
</style>
