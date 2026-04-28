<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { getTradePositions } from '../../api/trading'

const statusLabels: Record<string, string> = { open: 'Открытые', closed: 'Закрытые', all: 'Все' }
const status = ref('open')
const items = ref<any[]>([])
const loading = ref(true)

async function load() {
  loading.value = true
  try { items.value = (await getTradePositions(status.value)).items || [] } catch { /* */ }
  finally { loading.value = false }
}

function dirColor(d: string) { return d.startsWith('Open') ? 'var(--neon)' : d.startsWith('Close') ? 'var(--red)' : 'var(--txt-1)' }

onMounted(load)
</script>

<template>
  <div class="p-4 md:p-6">
    <div class="flex items-center justify-between mb-4 flex-wrap gap-2">
      <h1 class="text-xl font-semibold" style="color: var(--txt-1)">Позиции</h1>
      <div class="flex gap-1">
        <button v-for="s in ['open','closed','all']" :key="s" @click="status=s; load()" class="px-3 py-1.5 text-xs rounded" :style="status===s?'background:var(--neon);color:var(--bg-0)':'background:var(--bg-2);color:var(--txt-2)'">{{ statusLabels[s] }}</button>
      </div>
    </div>

    <p v-if="loading" class="text-sm" style="color: var(--txt-2)">Загрузка...</p>
    <p v-else-if="!items.length" class="text-sm" style="color: var(--txt-3)">Нет позиций</p>

    <div v-else class="flex flex-col gap-4">
      <div v-for="pos in items" :key="pos.position_group" class="rounded-lg p-4" style="background: var(--bg-1); border: 0.5px solid var(--border)">
        <div class="flex items-center gap-3 mb-3 flex-wrap">
          <span class="font-medium" style="color: var(--txt-1)">{{ pos.coin }}</span>
          <span class="text-xs px-2 py-0.5 rounded-full" :style="pos.side==='long'?'color:var(--neon);background:var(--neon-bg)':'color:var(--red);background:var(--red-bg)'">{{ pos.side }}</span>
          <span class="text-xs px-2 py-0.5 rounded-full" :style="pos.status==='open'?'color:var(--neon);background:var(--neon-bg)':'color:var(--txt-3);background:var(--bg-2)'">{{ pos.status === 'open' ? 'открыта' : 'закрыта' }}</span>
          <span v-if="pos.avg_entry" class="text-xs ml-auto" style="color: var(--txt-2)">ср. вход: {{ Number(pos.avg_entry).toLocaleString() }}</span>
        </div>
        <div class="flex flex-col gap-1 mb-3">
          <div v-for="f in pos.fills" :key="f.id" class="flex items-center gap-4 text-xs px-3 py-1.5 rounded flex-wrap" style="background: var(--bg-2)">
            <span :style="{ color: dirColor(f.direction) }">{{ f.direction }}</span>
            <span class="font-mono" style="color: var(--txt-2)">{{ f.size }} @ {{ Number(f.price).toLocaleString() }}</span>
            <span class="ml-auto" style="color: var(--neon)">{{ f.copies?.filled ?? 0 }}/{{ f.copies?.total ?? 0 }} копий</span>
          </div>
        </div>
        <div class="flex gap-4 text-xs flex-wrap" style="color: var(--txt-2)">
          <span>Размер: <b style="color: var(--txt-1)">{{ pos.total_size }}</b></span>
          <span>PnL: <b :style="{ color: Number(pos.realized_pnl) > 0 ? 'var(--neon)' : Number(pos.realized_pnl) < 0 ? 'var(--red)' : 'var(--txt-3)' }">{{ pos.realized_pnl }}</b></span>
          <span>PnL копий: <b style="color: var(--txt-1)">{{ pos.total_copies_pnl }}</b></span>
        </div>
      </div>
    </div>
  </div>
</template>
