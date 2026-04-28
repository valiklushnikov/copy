import { createRouter, createWebHistory } from 'vue-router'

const router = createRouter({
  history: createWebHistory('/panel/'),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('../views/Login.vue'),
    },
    {
      path: '/',
      component: () => import('../layouts/AdminLayout.vue'),
      meta: { requiresAuth: true, role: 'admin' },
      children: [
        { path: '', redirect: '/dashboard' },
        { path: '/dashboard', name: 'dashboard', component: () => import('../views/admin/Dashboard.vue') },
        { path: '/masters', name: 'masters', component: () => import('../views/admin/Masters.vue') },
        { path: '/instruments', name: 'instruments', component: () => import('../views/admin/Instruments.vue') },
        { path: '/terminals', name: 'terminals', component: () => import('../views/admin/Terminals.vue') },
        { path: '/terminals/:id/history', name: 'terminal-history', component: () => import('../views/admin/TerminalHistory.vue') },
        { path: '/trades', name: 'trades', component: () => import('../views/admin/Trades.vue') },
        { path: '/boxes', name: 'boxes', component: () => import('../views/admin/Boxes.vue') },
        { path: '/users', name: 'users', component: () => import('../views/admin/Users.vue') },
        { path: '/monitor', name: 'monitor', component: () => import('../views/admin/Monitor.vue') },
      ],
    },
    {
      path: '/',
      component: () => import('../layouts/TraderLayout.vue'),
      meta: { requiresAuth: true, role: 'trader' },
      children: [
        { path: '/terminal', name: 'terminal', component: () => import('../views/trader/Terminal.vue') },
        { path: '/positions', name: 'positions', component: () => import('../views/trader/Positions.vue') },
        { path: '/history', name: 'history', component: () => import('../views/trader/History.vue') },
      ],
    },
  ],
})

// Auth guard
router.beforeEach((to, _from, next) => {
  const token = localStorage.getItem('token')
  const role = localStorage.getItem('role')

  if (to.meta.requiresAuth && !token) {
    next('/login')
    return
  }

  if (to.meta.role && to.meta.role !== role) {
    if (role === 'admin') next('/dashboard')
    else if (role === 'trader') next('/terminal')
    else next('/login')
    return
  }

  next()
})

export default router
