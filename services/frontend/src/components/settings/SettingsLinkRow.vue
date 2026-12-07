<template>
  <RouterLink class="settings-link-row" :to="to" :aria-current="current ? 'page' : undefined" :data-settings-link="to">
    <span v-if="icon" class="settings-link-row__tile material-icons" aria-hidden="true">{{ icon }}</span>
    <span class="settings-link-row__copy"><strong>{{ label }}</strong><small v-if="description">{{ description }}</small></span>
    <span v-if="attention" class="settings-link-row__attention">{{ attention }}</span>
    <span class="settings-link-row__arrow material-icons" aria-hidden="true">chevron_right</span>
  </RouterLink>
</template>

<script setup>
defineProps({ to: String, icon: String, label: String, description: String, attention: String, current: Boolean })
</script>
