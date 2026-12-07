<template>
  <div v-if="showActions || status || progress || error" class="settings-savebar" :class="{ 'settings-savebar--active': showActions || error }">
    <p v-if="error" class="caption field-hint--bad" role="alert">{{ error }}</p>
    <div class="settings-savebar__line">
      <span class="settings-savebar__status caption" :class="{ 'settings-savebar__status--dirty': dirty && !saving && !progress }" role="status">{{ progress || (saving ? savingLabel : dirty ? 'Unsaved changes' : status) }}</span>
      <div v-if="showActions" class="settings-savebar__actions">
        <slot name="secondary" />
        <button v-if="discard" class="btn btn--outline" type="button" :disabled="saving || discardDisabled" @click="discard()">{{ discardLabel }}</button>
        <button v-if="saveLabel" class="btn btn--primary" :type="save ? 'button' : 'submit'"
          :disabled="saving || disabled || !(dirty || allowPristine)" @click="save?.()">{{ saveLabel }}</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  dirty: Boolean, saving: Boolean, savingLabel: { type: String, default: 'Saving…' }, progress: String, status: String, error: String, allowPristine: Boolean,
  disabled: Boolean, discardDisabled: Boolean, discard: Function, discardLabel: { type: String, default: 'Discard' },
  save: Function, saveLabel: String
})
const showActions = computed(() => props.dirty || props.saving || props.allowPristine)
</script>
