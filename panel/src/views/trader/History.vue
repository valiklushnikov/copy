<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { getTradesFeed, getOrderCopies } from '../../api/trading'

const feed = ref<any[]>([])
const loading = ref(true)
const limit = ref(50)
const copiesData = ref<any>(null)
const showCopies = ref(false)

async function load() { loading.value = true; try { feed.value = (await getTradesFeed(limit.value)).items || [] } catch { /* */ } finally { loading.value = false } }
async function openCopies(id: number) { try { copiesData.value = await getOrderCopies(id); showCopies.value = true } catch { /* */ } }
function loadMore() { limit.value += 50; load() }

function dirColor(d: string) { return d.startsWith('Open') ? 'var(--neon)' : d.startsWith('Close') ? 'var(--red)' : 'var(--txt-1)' }
function fmtPnl(p: number | null | undefined) { if (p == null || p === 0) return '—'; return (p > 0 ? '+' : '') + p.toFixed(2) }
function pnlColor(p: number | null | undefined) { if (p == null || p === 0) return 'var(--txt-3)'; return p > 0 ? 'var(--neon)' : 'var(--red)' }
function rate(c: any) { if (!c?.total) return 0; return Math.round(((c.filled ?? 0) + (c.placed ?? 0)) / c.total * 100) }
function rateColor(r: number) { if (r >= 95) return 'var(--neon)'; if (r >= 80) return 'var(--amber)'; return 'var(--red)' }

onMounted(load)
</script>

<template>
  <div class="p-4 md:p-6">
    <h1 class="text-xl font-semibold mb-4" style="color: var(--txt-1)">История сделок</h1>

    <p v-if="loading" class="text-sm" style="color: var(--txt-2)">Загрузка...</p>
    <p v-else-if="!feed.length" class="text-sm" style="color: var(--txt-3)">Пока нет сделок</p>

    <div v-else class="rounded-lg overflow-x-auto" style="background: var(--bg-1); border: 0.5px solid var(--border)">
      <table class="w-full text-sm" style="min-width: 600px">
        <thead><tr class="text-xs uppercase tracking-wider" style="color: var(--txt-3)">
          <th class="text-left px-4 py-2 font-normal">Время</th><th class="text-left px-4 py-2 font-normal">Пара</th><th class="text-left px-4 py-2 font-normal">Направление</th><th class="text-right px-4 py-2 font-normal">Размер</th><th class="text-right px-4 py-2 font-normal">Цена</th><th class="text-right px-4 py-2 font-normal">Копии</th><th class="text-right px-4 py-2 font-normal">PnL</th>
        </tr></thead>
        <tbody>
          <tr v-for="item in feed" :key="item.id" class="border-t cursor-pointer hover:bg-[var(--bg-2)]" style="border-color: var(--border)" @click="openCopies(item.id)">
            <td class="px-4 py-2 font-mono text-xs" style="color: var(--txt-2)">{{ item.created_at ? new Date(item.created_at).toLocaleTimeString('en-GB',{hour12:false}) : '' }}</td>
            <td class="px-4 py-2" style="color: var(--txt-1)">{{ item.coin }}</td>
            <td class="px-4 py-2 text-xs" :style="{ color: dirColor(item.direction) }">{{ item.direction }}</td>
            <td class="px-4 py-2 text-right font-mono text-xs" style="color: var(--txt-2)">{{ item.size }}</td>
            <td class="px-4 py-2 text-right font-mono text-xs" style="color: var(--txt-2)">{{ Number(item.price).toLocaleString() }}</td>
            <td class="px-4 py-2 text-right text-xs font-mono" :style="{ color: rateColor(rate(item.copies)) }">{{ (item.copies?.filled??0)+(item.copies?.placed??0) }}/{{ item.copies?.total??0 }} ({{ rate(item.copies) }}%)</td>
            <td class="px-4 py-2 text-right font-mono text-xs" :style="{ color: pnlColor(item.total_pnl) }">{{ fmtPnl(item.total_pnl) }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <button v-if="feed.length>=limit" @click="loadMore" class="mt-3 px-4 py-1.5 text-xs rounded" style="background: var(--bg-2); color: var(--txt-2)">Загрузить ещё</button>

    <Teleport to="body">
      <div v-if="showCopies&&copiesData" class="fixed inset-0 z-50 flex items-center justify-center" style="background:rgba(0,0,0,0.6)" @click.self="showCopies=false">
        <div class="w-full max-w-md p-6 rounded-lg mx-4" style="background:var(--bg-1);border:0.5px solid var(--border)" @click.stop>
          <div class="flex items-center justify-between mb-4">
            <h2 class="text-lg font-semibold" style="color:var(--txt-1)">Копии #{{ copiesData.master_order_id }}</h2>
            <button @click="showCopies=false" class="text-lg" style="color:var(--txt-3);background:none;padding:0">&times;</button>
          </div>
          <div class="text-xs flex flex-col gap-2" style="color:var(--txt-2)">
            <div>{{ copiesData.master_order?.coin }} {{ copiesData.master_order?.direction }} — {{ copiesData.master_order?.size }} @ {{ copiesData.master_order?.price }}</div>
            <div class="flex gap-4 mt-1 flex-wrap">
              <span>Всего: <b style="color:var(--txt-1)">{{ copiesData.copies?.total }}</b></span>
              <span style="color:var(--neon)">Исполнено: {{ copiesData.copies?.filled }}</span>
              <span style="color:var(--red)">Ошибки: {{ copiesData.copies?.failed }}</span>
            </div>
            <div>Успех: <b :style="{color:rateColor(copiesData.copies?.success_rate??0)}">{{ copiesData.copies?.success_rate }}%</b></div>
            <div>Ср. проскальзывание: {{ copiesData.slippage_bps?.avg?.toFixed(1) ?? '—' }} bps</div>
            <div>Задержка: ср. {{ copiesData.latency_ms?.avg ?? '—' }}мс / макс {{ copiesData.latency_ms?.max ?? '—' }}мс</div>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>
