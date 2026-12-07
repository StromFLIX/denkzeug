<template>
  <header class="settings-page-header">
    <div class="settings-page-header__copy">
      <h1 class="settings__title" tabindex="-1" data-settings-heading>{{ title }}</h1>
      <p v-if="description" class="settings-page-header__description">{{ description }}</p>
      <p v-if="scopeLabel" class="settings-page-header__scope">{{ scopeLabel }}</p>
    </div>
    <div v-if="$slots.actions" class="settings-page-header__actions"><slot name="actions" /></div>
  </header>
</template>

<script setup>
import { computed } from 'vue'
import { useSettingsScope } from '../../settings-destination.js'

const props = defineProps({ title: String, description: String, scope: { type: [String, Boolean], default: undefined } })
const inheritedScope = useSettingsScope()
const scopeLabel = computed(() => props.scope === false ? '' : props.scope ?? inheritedScope.value)
</script>
