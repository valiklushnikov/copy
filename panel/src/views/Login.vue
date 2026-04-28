<script setup lang="ts">
import { ref, computed, onMounted, useTemplateRef } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'

const auth = useAuthStore()
const router = useRouter()

const email = ref('')
const password = ref('')
const error = ref('')
const loading = ref(false)
const emailInput = useTemplateRef<HTMLInputElement>('emailInput')

const canSubmit = computed(
  () => !!email.value && !!password.value && !loading.value,
)

async function handleLogin() {
  if (!canSubmit.value) return
  error.value = ''
  loading.value = true
  try {
    const data = await auth.login(email.value, password.value)
    if (data.role === 'admin') router.push('/dashboard')
    else if (data.role === 'trader') router.push('/terminal')
    else router.push('/')
  } catch (e: unknown) {
    const err = e as { response?: { data?: { detail?: string } } }
    error.value = err.response?.data?.detail || 'Ошибка входа'
  } finally {
    loading.value = false
  }
}

onMounted(() => emailInput.value?.focus())
</script>

<template>
  <div class="min-h-screen flex items-center justify-center px-4" style="background: var(--bg-0)">
    <div class="w-full max-w-[380px] p-7 rounded-lg" style="background: var(--bg-1); border: 0.5px solid var(--border)">
      <div class="text-center mb-7">
        <h1 class="text-2xl font-semibold tracking-wider mb-1" style="color: var(--neon)">CopyTrade</h1>
        <p class="text-xs" style="color: var(--txt-3)">Платформа копитрейдинга</p>
      </div>
      <form class="flex flex-col gap-3" @submit.prevent="handleLogin">
        <input ref="emailInput" v-model="email" type="email" autocomplete="username" placeholder="Электронная почта" class="w-full" :disabled="loading" />
        <input v-model="password" type="password" autocomplete="current-password" placeholder="Пароль" class="w-full" :disabled="loading" />
        <button type="submit" :disabled="!canSubmit" class="w-full mt-2 py-2.5 font-medium transition-colors" :style="canSubmit ? 'background: var(--neon); color: var(--bg-0)' : 'background: var(--neon-muted); color: var(--txt-3); cursor: not-allowed'">
          {{ loading ? 'Вход...' : 'Войти' }}
        </button>
        <p v-if="error" class="text-xs text-center mt-2" style="color: var(--red)">{{ error }}</p>
      </form>
    </div>
  </div>
</template>

<style scoped>
button[type='submit']:hover:not(:disabled) { background: var(--neon-dim) !important; }
</style>
