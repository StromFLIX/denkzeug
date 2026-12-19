<template>
  <SettingsPageHeader title="Device preferences" description="Changes save automatically on this device." :scope="false" />
  <details ref="jumps" class="settings-disclosure preference-jumps">
    <summary>On this page</summary>
    <nav class="settings-jumps" aria-label="Jump to a device preference section">
      <RouterLink v-for="group in WORKSPACE_GROUPS" :key="group" :to="{ hash: `#${groupId(group)}` }" @click="jumps.open = false">{{ group }}</RouterLink>
    </nav>
  </details>
  <section v-for="group in WORKSPACE_GROUPS" :id="groupId(group)" :key="group" class="setting">
    <h2 class="setting__group-title">{{ group }}</h2>
    <template v-for="field in fields.filter(item => item.group === group)" :key="field.key">
    <h3 v-if="field.key === 'chatTagAgent' && preferences.chatRowLayout === 'details'" class="preference-tag-heading caption muted">Show on the second line</h3>
    <div v-if="!field.chatTag || preferences.chatRowLayout === 'details'" :id="field.key" class="preference-row" :class="{ 'preference-row--tag': field.chatTag }">
      <div class="grow">
        <span v-if="field.type === 'segments'" :id="`preference-label-${field.key}`" class="setting__label">{{ field.label }}</span>
        <label v-else :for="`preference-${field.key}`" class="setting__label">{{ field.label }}</label>
        <p v-if="field.description && !field.chatTag" class="caption muted" :id="`preference-help-${field.key}`">{{ field.description }}</p>
      </div>
      <div v-if="field.type === 'segments'" role="group" :aria-labelledby="`preference-label-${field.key}`" :aria-describedby="`preference-help-${field.key}`" class="preference-segments">
        <button v-for="[value, label] in field.options" :key="value" type="button" :aria-pressed="preferences[field.key] === value" @click="setPreference(field.key, value)">{{ label }}</button>
      </div>
      <input v-else-if="field.type === 'boolean'" :id="`preference-${field.key}`" type="checkbox" role="switch"
        :aria-describedby="field.chatTag ? undefined : `preference-help-${field.key}`" :checked="preferences[field.key]" :aria-checked="preferences[field.key]" @change="setPreference(field.key, $event.target.checked)" />
      <select v-else-if="field.type === 'select'" :id="`preference-${field.key}`" class="field preference-row__control"
        :aria-describedby="`preference-help-${field.key}`" :value="field.options.some(([value]) => value === preferences[field.key]) ? preferences[field.key] : field.value" @change="selectValue(field, $event.target.value)">
        <option v-for="[value, label] in field.options" :key="value" :value="value">{{ label }}</option>
      </select>
      <div v-else class="row preference-row__control">
        <input :id="`preference-${field.key}`" class="field" type="number" :aria-describedby="`preference-help-${field.key}`" :value="preferences[field.key]"
          :min="field.min" :max="field.max" :step="field.step" @change="numberValue(field, $event)" />
        <span class="caption dim">{{ field.unit }}</span>
      </div>
    </div>
    </template>
  </section>
  <footer class="settings__footer">
    <span v-if="preferenceError" class="caption grow" role="alert">{{ preferenceError }}</span>
    <button class="btn btn--outline" @click="resetWorkspace">Restore device defaults</button>
  </footer>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { api } from '../../api'
import { account } from '../../auth-session.js'
import { preferences, preferenceError, resetWorkspace, setPreference } from '../../preferences'
import SettingsPageHeader from './SettingsPageHeader.vue'
import { WORKSPACE_GROUPS, WORKSPACE_SETTINGS } from '../../preferences-schema'

const jumps = ref(null)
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
.preference-jumps { margin: 0 0 var(--space-5); }
.preference-jumps .settings-jumps { border: 0; }
.preference-row { display: flex; align-items: center; gap: var(--space-5); padding-block: var(--space-4); border-top: 1px solid var(--border); }
.preference-row__control { flex: none; width: 10.5rem; min-height: 44px; }
.preference-row > input[type='checkbox'] { flex: none; margin: 0; cursor: pointer; }
.preference-row label { cursor: pointer; }
.preference-row__control input { width: 100%; min-height: 44px; }
.preference-tag-heading { border-top: 1px solid var(--border); padding-block-start: var(--space-4); margin: 0; font-weight: 600; }
.preference-row--tag { border: 0; padding-block: var(--space-3); min-height: 44px; }
.preference-segments { display: grid; grid-auto-columns: 1fr; grid-auto-flow: column; flex: none; width: 10.5rem; gap: 2px; padding: 3px; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--surface-app); }
.preference-segments button { color: var(--text-muted); background: transparent; border: 0; border-radius: var(--radius-sm); min-height: 38px; padding: 4px; font: inherit; font-size: .75rem; cursor: pointer; }
.preference-segments button[aria-pressed='true'] { color: var(--text); background: var(--accent-soft); font-weight: 600; }
.preference-segments button:hover { color: var(--text); }
@container settings-content (width < 30rem) {
  .preference-row { flex-wrap: wrap; gap: var(--space-3); }
  .preference-segments, .preference-row__control { flex-basis: 100%; width: 100%; }
  .preference-segments button { min-height: 44px; }
}
</style>
