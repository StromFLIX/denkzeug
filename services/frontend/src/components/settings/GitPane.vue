<template>
  <SettingsPageHeader title="Git authorship" description="Attribution for new commits. Existing history and permissions stay unchanged." />

  <form v-if="loaded" @submit.prevent="save">
    <div class="setting">
      <label for="git-mode" class="setting__label">Attribution</label>
      <select id="git-mode" v-model="form.git_authorship_mode" class="field" :disabled="saving">
        <option value="automation">Automation only (current default)</option>
        <option value="human_author">You as author · automation as committer</option>
        <option value="human_author_bot_coauthor">You as author · automation as co-author (recommended)</option>
        <option value="bot_author_human_coauthor">Automation as author · you as co-author</option>
      </select>
      <p class="caption dim">The committer records who created the commit. Co-authors appear in the commit message.</p>
    </div>

    <div class="setting">
      <label for="git-human-name" class="setting__label">Your name</label>
      <input id="git-human-name" v-model="form.git_human_name" class="field" :disabled="saving" autocomplete="name"
        :required="needsHuman" maxlength="200" placeholder="Your name" />
    </div>
    <div class="setting">
      <label for="git-human-email" class="setting__label">Your Git email</label>
      <input id="git-human-email" v-model="form.git_human_email" class="field" :disabled="saving" type="email"
        :required="needsHuman" maxlength="254" placeholder="Your GitHub-associated email" />
      <p class="caption dim">
        Commit emails are visible in repository history. For privacy, use the exact noreply address from
        your GitHub email settings. Only attribute someone who contributed or directed the work.
      </p>
    </div>
    <div class="setting">
      <label for="git-bot-name" class="setting__label">Automation name</label>
      <input id="git-bot-name" v-model="form.git_automation_name" class="field" :disabled="saving" required maxlength="200" />
    </div>
    <div class="setting">
      <label for="git-bot-email" class="setting__label">Automation Git email</label>
      <input id="git-bot-email" v-model="form.git_automation_email" class="field" :disabled="saving" type="email" required maxlength="254" />
      <p class="caption dim">
        GitHub links authors and co-authors to profiles only when their email matches a GitHub account.
        The default automation email is a label, not a guarantee of a linked bot profile.
      </p>
    </div>

    <div id="commit-preview" class="setting">
      <div class="setting__label">Commit preview</div>
      <pre class="git-preview">{{ preview }}</pre>
    </div>
    <button class="btn btn--outline" type="button" :disabled="saving" @click="restoreDefaults">Restore defaults</button>
    <SettingsSaveBar save-label="Save changes" :discard="discard" :dirty="dirty" :saving="saving" :status="status" :error="saveError" />
  </form>
  <p v-else class="caption dim">{{ loadError || 'Loading…' }}</p>
</template>

<script setup>
import SettingsSaveBar from './SettingsSaveBar.vue'
import SettingsPageHeader from './SettingsPageHeader.vue'
import { computed, onMounted, reactive, ref } from 'vue'
import { guardManagementDrafts } from './destination-pane-drafts.js'
import { api } from '../../api'
import { gitAuthorshipPreview } from '../../git-authorship'
import { brand } from '../../brand'

const loaded = ref(false)
const loadError = ref('')
const saving = ref(false), baseline = ref(null), status = ref(''), saveError = ref('')
const defaults = ref({})
const dirty = computed(() => baseline.value !== null && JSON.stringify(form) !== JSON.stringify(baseline.value))
guardManagementDrafts(dirty, '/settings/git', saving)
const form = reactive({
  git_authorship_mode: 'automation',
  git_human_name: '',
  git_human_email: '',
  git_automation_name: brand.name,
  git_automation_email: 'nautionette@users.noreply.github.com'
})
const needsHuman = computed(() => form.git_authorship_mode !== 'automation')
const preview = computed(() => gitAuthorshipPreview(form))

function apply (data) {
  const keys = Object.keys(form)
  defaults.value = Object.fromEntries(keys.map(key => [key, data.defaults?.[key] ?? defaults.value[key] ?? form[key]]))
  for (const key of keys) form[key] = data.settings[key]
  baseline.value = { ...form }
}

function restoreDefaults () {
  Object.assign(form, defaults.value)
  status.value = dirty.value ? '' : 'Already using defaults.'
  saveError.value = ''
}
function discard () {
  Object.assign(form, baseline.value)
  status.value = 'Draft discarded.'; saveError.value = ''
}
async function save () {
  if (saving.value || !dirty.value) return
  saving.value = true; status.value = ''; saveError.value = ''
  try {
    const payload = Object.fromEntries(Object.keys(form)
      .filter(key => form[key] !== baseline.value[key])
      .map(key => [key, form[key] === defaults.value[key] ? null : form[key]]))
    apply(await api.saveSettings(payload))
    status.value = 'Saved. Applies on the next agent call.'
  } catch (error) {
    saveError.value = error.message
  } finally {
    saving.value = false
  }
}

onMounted(async () => {
  try {
    apply(await api.settings())
    loaded.value = true
  } catch (error) {
    loadError.value = error.message
  }
})
</script>

<style scoped>
.git-preview {
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 8px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  font-size: 0.75rem;
}
</style>
