<script setup lang="ts">
import { ref } from 'vue'
import { useAuthStore } from '../../stores/auth'
import { useRouter } from 'vue-router'

const auth = useAuthStore()
const router = useRouter()
const showLogout = ref(false)

function confirmLogout() {
  auth.logout()
  router.push('/login')
}
</script>

<template>
  <header class="h-12 flex items-center justify-between px-6 border-b" style="background: var(--bg-1); border-color: var(--border)">
    <div class="text-sm md:block hidden" style="color: var(--txt-2)">CopyTrade</div>
    <div class="md:hidden"></div>
    <div class="flex items-center gap-4">
      <span class="text-xs" style="color: var(--txt-3)">{{ auth.user?.name || auth.user?.role }}</span>
      <button @click="showLogout = true" class="text-xs px-3 py-1 rounded" style="color: var(--txt-2); background: var(--bg-2); border: 0.5px solid var(--border)">Выход</button>
    </div>
  </header>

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
