<script setup lang="ts">
import { onMounted, onUnmounted } from 'vue'

const props = defineProps<{
  title: string
  show: boolean
  width?: string
}>()

const emit = defineEmits<{
  close: []
}>()

function handleKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && props.show) emit('close')
}

onMounted(() => window.addEventListener('keydown', handleKeydown))
onUnmounted(() => window.removeEventListener('keydown', handleKeydown))
</script>

<template>
  <Teleport to="body">
    <div v-if="show" class="fixed inset-0 flex items-center justify-center p-4" style="background: rgba(0,0,0,0.7); z-index: 50" @click="emit('close')">
      <div class="w-full rounded-lg overflow-auto" :style="`background: var(--bg-1); border: 0.5px solid var(--border); max-width: ${width || '480px'}; max-height: 90vh`" @click.stop>
        <div class="flex items-center justify-between px-5 py-4 border-b" style="border-color: var(--border)">
          <h2 class="text-base font-medium" style="color: var(--txt-1)">{{ title }}</h2>
          <button @click="emit('close')" class="text-lg leading-none" style="color: var(--txt-3); background: none; border: none; padding: 0">&times;</button>
        </div>
        <div class="p-5">
          <slot />
        </div>
      </div>
    </div>
  </Teleport>
</template>
