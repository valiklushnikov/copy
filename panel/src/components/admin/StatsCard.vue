<script setup lang="ts">
defineProps<{
  label: string
  value: string | number
  color?: string
  subtitle?: string
}>()
</script>

<template>
  <div
    class="flex-1 rounded-lg px-5 py-4"
    style="background: var(--bg-1); border: 0.5px solid var(--border)"
  >
    <div
      class="text-xs uppercase tracking-wider"
      style="color: var(--txt-3)"
    >
      {{ label }}
    </div>
    <div
      class="text-2xl font-semibold mt-1"
      :style="{ color: color || 'var(--txt-1)' }"
    >
      {{ value }}
    </div>
    <div v-if="subtitle" class="text-xs mt-1" style="color: var(--txt-3)">
      {{ subtitle }}
    </div>
  </div>
</template>
