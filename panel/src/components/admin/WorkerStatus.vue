<script setup lang="ts">
import type { HealthWorker } from '../../api/health'

defineProps<{
  worker: HealthWorker
  ago: string
}>()
</script>

<template>
  <div
    class="flex items-center gap-4 px-4 py-2 rounded text-sm"
    style="background: var(--bg-1); border: 0.5px solid var(--border)"
  >
    <span class="font-mono" style="color: var(--txt-1)">{{ worker.id }}</span>
    <span
      class="flex items-center gap-1.5 text-xs"
      :style="{ color: worker.alive ? 'var(--neon)' : 'var(--red)' }"
    >
      <span
        class="w-1.5 h-1.5 rounded-full"
        :style="{ background: worker.alive ? 'var(--neon)' : 'var(--red)' }"
      ></span>
      {{ worker.alive ? 'alive' : 'dead' }}
    </span>
    <span class="text-xs" style="color: var(--txt-2)">
      last heartbeat: {{ ago }}
    </span>
    <span class="text-xs ml-auto" style="color: var(--txt-3)">
      TTL: {{ worker.ttl }}s
    </span>
  </div>
</template>
