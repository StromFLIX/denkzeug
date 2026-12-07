<template>
  <SettingsPageHeader title="Git authorship" description="Attribution for new commits. Existing history and permissions stay unchanged." />

  <form v-if="loaded" @submit.prevent="save(false)">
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
    <SettingsSaveBar :dirty="dirty" :saving="saving" :status="status" :error="saveError">
      <template #actions>
      <button class="btn" type="button" :disabled="saving || !dirty" @click="Object.assign(form, baseline); status = ''; saveError = ''">Discard draft</button>
      <button class="btn" type="button" :disabled="saving" @click="save(true)">Restore and save defaults</button>
      <button class="btn btn--primary" type="submit" :disabled="saving || !dirty">{{ saving ? 'Saving…' : 'Save' }}</button>
      </template>
    </SettingsSaveBar>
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
const dirty = computed(() => baseline.value !== null && JSON.stringify(form) !== JSON.stringify(baseline.value))
guardManagementDrafts(dirty, '/settings/git')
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
  for (const key of Object.keys(form)) form[key] = data.settings[key]
  baseline.value = { ...form }
}

async function save (reset) {
  if (saving.value) return
  saving.value = true; status.value = ''; saveError.value = ''
  try {
    const payload = reset ? Object.fromEntries(Object.keys(form).map((key) => [key, null])) : { ...form }
    apply(await api.saveSettings(payload))
    status.value = reset ? 'Defaults restored and saved.' : 'Saved. Applies on the next agent call.'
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
