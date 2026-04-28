import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import client from '../api/client'

export const useAuthStore = defineStore('auth', () => {
  const token = ref(localStorage.getItem('token') || '')
  const role = ref(localStorage.getItem('role') || '')
  const user = ref<{ id: number; name: string | null; role: string } | null>(
    JSON.parse(localStorage.getItem('user') || 'null'),
  )

  const isAuthenticated = computed(() => !!token.value)
  const isAdmin = computed(() => role.value === 'admin')
  const isTrader = computed(() => role.value === 'trader')

  async function login(email: string, password: string) {
    const res = await client.post('/auth/login', { email, password })
    token.value = res.data.access_token
    role.value = res.data.role
    user.value = {
      id: res.data.user_id,
      name: res.data.name,
      role: res.data.role,
    }

    localStorage.setItem('token', token.value)
    localStorage.setItem('role', role.value)
    localStorage.setItem('user', JSON.stringify(user.value))

    return res.data
  }

  function logout() {
    token.value = ''
    role.value = ''
    user.value = null
    localStorage.removeItem('token')
    localStorage.removeItem('role')
    localStorage.removeItem('user')
  }

  return {
    token,
    role,
    user,
    isAuthenticated,
    isAdmin,
    isTrader,
    login,
    logout,
  }
})
