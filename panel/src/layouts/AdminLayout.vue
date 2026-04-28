<script setup lang="ts">
import Sidebar from '../components/common/Sidebar.vue'
import Header from '../components/common/Header.vue'
</script>

<template>
  <div class="flex h-screen" style="background: var(--bg-0)">
    <Sidebar />
    <div class="flex-1 flex flex-col overflow-hidden">
      <Header />
      <main class="flex-1 overflow-auto p-6">
        <RouterView />
      </main>
    </div>
  </div>
</template>
