<script setup lang="ts">
import { ref } from 'vue'
import { useRoute } from 'vue-router'

const route = useRoute()
const open = ref(false)

const navItems = [
  { path: '/dashboard', label: 'Панель', icon: '◈' },
  { path: '/masters', label: 'Мастера', icon: '◉' },
  { path: '/instruments', label: 'Инструменты', icon: '◎' },
  { path: '/terminals', label: 'Терминалы', icon: '▣' },
  { path: '/trades', label: 'Сделки', icon: '⬡' },
  { path: '/boxes', label: 'Коробки', icon: '▤' },
  { path: '/users', label: 'Пользователи', icon: '◆' },
  { path: '/monitor', label: 'Монитор', icon: '◐' },
]
</script>

<template>
  <!-- Mobile burger -->
  <button class="md:hidden fixed top-3 left-3 z-50 px-2 py-1 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1)" @click="open=!open">&#9776;</button>

  <!-- Overlay on mobile -->
  <div v-if="open" class="md:hidden fixed inset-0 z-40" style="background: rgba(0,0,0,0.5)" @click="open=false"></div>

  <aside
    class="flex flex-col border-r z-40 transition-transform md:translate-x-0 md:relative fixed h-full"
    :class="open ? 'translate-x-0' : '-translate-x-full'"
    style="width: 13rem; background: var(--bg-1); border-color: var(--border)"
  >
    <div class="px-5 py-4 text-lg font-semibold tracking-wider" style="color: var(--neon)">CT</div>
    <nav class="flex-1 py-2">
      <router-link
        v-for="item in navItems" :key="item.path" :to="item.path"
        class="flex items-center gap-3 px-5 py-2.5 text-sm transition-colors"
        :class="route.path === item.path ? 'border-r-2' : 'hover:bg-[var(--bg-2)]'"
        :style="route.path === item.path ? 'color: var(--neon); background: var(--neon-bg); border-color: var(--neon)' : 'color: var(--txt-2)'"
        @click="open=false"
      >
        <span class="text-xs">{{ item.icon }}</span>
        {{ item.label }}
      </router-link>
    </nav>
  </aside>
</template>
