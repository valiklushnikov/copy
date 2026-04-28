<script setup lang="ts">
import { ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
const showLogout = ref(false)

const tabs = [
  { path: '/terminal', label: 'Терминал' },
  { path: '/positions', label: 'Позиции' },
  { path: '/history', label: 'История' },
]

function confirmLogout() {
  auth.logout()
  router.push('/login')
}
</script>

<template>
  <div class="flex flex-col h-screen" style="background: var(--bg-0)">
    <header class="h-12 flex items-center justify-between px-4 md:px-6 border-b" style="background: var(--bg-1); border-color: var(--border)">
      <div class="flex items-center gap-4 md:gap-6">
        <span class="text-sm font-semibold tracking-wider" style="color: var(--neon)">CT</span>
        <nav class="flex gap-1">
          <router-link v-for="tab in tabs" :key="tab.path" :to="tab.path" class="px-3 py-1.5 text-xs rounded transition-colors" :style="route.path === tab.path ? 'background: var(--neon-bg); color: var(--neon)' : 'color: var(--txt-2)'">{{ tab.label }}</router-link>
        </nav>
      </div>
      <div class="flex items-center gap-4">
        <span class="text-xs hidden md:inline" style="color: var(--txt-3)">{{ auth.user?.name || 'Трейдер' }}</span>
        <button @click="showLogout = true" class="text-xs px-3 py-1 rounded" style="color: var(--txt-2); background: var(--bg-2); border: 0.5px solid var(--border)">Выход</button>
      </div>
    </header>
    <main class="flex-1 overflow-auto"><RouterView /></main>
  </div>

  <Teleport to="body">
    <div v-if="showLogout" class="fixed inset-0 z-50 flex items-center justify-center" style="background: rgba(0,0,0,0.6)" @click.self="showLogout = false">
      <div class="w-full max-w-xs p-6 rounded-lg" style="background: var(--bg-1); border: 0.5px solid var(--border)" @click.stop>
        <div class="text-sm font-semibold mb-2" style="color: var(--txt-1)">Выход из аккаунта</div>
        <p class="text-xs mb-5" style="color: var(--txt-2)">Вы уверены, что хотите выйти?</p>
        <div class="flex gap-2">
          <button @click="showLogout = false" class="flex-1 py-2 text-xs font-medium rounded" style="background: var(--bg-3); color: var(--txt-2)">Отмена</button>
          <button @click="confirmLogout" class="flex-1 py-2 text-xs font-medium rounded" style="background: var(--red); color: white">Выйти</button>
        </div>
      </div>
    </div>
  </Teleport>
</template>
