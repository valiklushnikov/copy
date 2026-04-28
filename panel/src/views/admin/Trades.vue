<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { getTradesFeed, getOrderCopies, type TradeFeedItem, type TradeFeedCopies } from '../../api/trades'
import client from '../../api/client'

type Tab = 'feed' | 'terminal' | 'master'
const tab = ref<Tab>('feed')

/* Feed */
const feed = ref<TradeFeedItem[]>([])
const feedLoading = ref(true)

/* Terminal orders */
const tOrders = ref<any[]>([])
const tTotal = ref(0)
const tPage = ref(1)
const tLoading = ref(false)
const tFilterStatus = ref('')
const tFilterCoin = ref('')

/* Master orders */
const mOrders = ref<any[]>([])
const mTotal = ref(0)
const mPage = ref(1)
const mLoading = ref(false)
const mFilterCoin = ref('')

/* Copies popup */
const copiesData = ref<any>(null)
const showCopies = ref(false)

async function loadFeed() {
  feedLoading.value = true
  try { feed.value = (await getTradesFeed(50)).items || [] } catch { /* */ }
  finally { feedLoading.value = false }
}

async function loadTerminalOrders() {
  tLoading.value = true
  try {
    const params: Record<string,string|number> = { page: tPage.value, per_page: 50 }
    if (tFilterStatus.value) params.status = tFilterStatus.value
    if (tFilterCoin.value) params.coin = tFilterCoin.value
    const data = (await client.get('/trades', { params })).data
    tOrders.value = data.items || []; tTotal.value = data.total || 0
  } catch { /* */ }
  finally { tLoading.value = false }
}

async function loadMasterOrders() {
  mLoading.value = true
  try {
    const params: Record<string,string|number> = { page: mPage.value, per_page: 50 }
    if (mFilterCoin.value) params.coin = mFilterCoin.value
    const data = (await client.get('/trades/master', { params })).data
    mOrders.value = data.items || []; mTotal.value = data.total || 0
  } catch { /* */ }
  finally { mLoading.value = false }
}

async function openCopies(orderId: number) {
  try { copiesData.value = await getOrderCopies(orderId); showCopies.value = true } catch { /* */ }
}

function switchTab(t: Tab) { tab.value = t; if(t==='terminal') loadTerminalOrders(); if(t==='master') loadMasterOrders() }

/* Helpers */
function dirColor(d: string) { return d.startsWith('Open')?'var(--neon)':d.startsWith('Close')?'var(--red)':'var(--txt-1)' }
function statusStyle(s: string) { if(s==='filled') return 'color:var(--neon);background:var(--neon-bg)'; if(s==='failed') return 'color:var(--red);background:var(--red-bg)'; return 'color:var(--amber);background:var(--amber-bg)' }
function rate(c: TradeFeedCopies|undefined) { if(!c||!c.total) return 0; return Math.round(((c.success) / c.total) * 100) }
function rateColor(r: number) { if(r>=95) return 'var(--neon)'; if(r>=80) return 'var(--amber)'; return 'var(--red)' }
function fmtTime(iso: string|null|undefined) { return iso ? new Date(iso).toLocaleTimeString('en-GB',{hour12:false}) : '' }
function fmtPnl(p: number|null|undefined) { if(p==null||p===0) return '—'; return (p>0?'+':'')+p.toFixed(2) }
function pnlColor(p: number|null|undefined) { if(p==null||p===0) return 'var(--txt-3)'; return p>0?'var(--neon)':'var(--red)' }
function fmtFee(f: number|null|undefined) { if(f==null||f===0) return '—'; return '$'+Number(f).toFixed(4) }
function feedSide(direction: string): 'LONG' | 'SHORT' | null {
  if (direction.includes('Long')) return 'LONG'
  if (direction.includes('Short')) return 'SHORT'
  return null
}

function orderTypeBadgeStyle(t: string | null | undefined): string {
  if (t === 'tp' || t === 'cancelled_tp') return 'color:var(--neon);border-color:rgba(0,255,136,0.3);background:rgba(0,255,136,0.06)'
  if (t === 'sl' || t === 'cancelled_sl') return 'color:var(--red);border-color:rgba(255,71,87,0.3);background:rgba(255,71,87,0.06)'
  if (t === 'limit' || t === 'cancelled') return 'color:#38bdf8;border-color:rgba(56,189,248,0.3);background:rgba(56,189,248,0.06)'
  if (t === 'market') return 'color:#f59e0b;border-color:rgba(245,158,11,0.3);background:rgba(245,158,11,0.06)'
  return 'color:var(--txt-3);border-color:var(--border);background:transparent'
}

function orderTypeLabel(t: string | null | undefined): string {
  if (t === 'tp') return 'Take Profit'
  if (t === 'sl') return 'Stop Loss'
  if (t === 'limit') return 'Limit'
  if (t === 'market') return 'Market'
  if (t === 'cancelled') return 'Limit'
  return t ?? '—'
}

onMounted(loadFeed)
</script>

<template>
  <div>
    <h1 class="text-xl font-semibold" style="color:var(--txt-1)">Сделки</h1>
    <p class="text-xs mt-1" style="color:var(--txt-3)">История сделок и аналитика</p>

    <!-- Tabs -->
    <div class="flex gap-1 mt-4 mb-4">
      <button v-for="t in (['feed','terminal','master'] as Tab[])" :key="t" @click="switchTab(t)" class="px-4 py-1.5 text-xs rounded" :style="tab===t?'background:var(--neon);color:var(--bg-0)':'background:var(--bg-2);color:var(--txt-2)'">
        {{ t==='feed'?'Лента':t==='terminal'?'Ордера терминалов':'Ордера мастера' }}
      </button>
    </div>

    <!-- FEED TAB -->
    <div v-if="tab==='feed'">
      <p v-if="feedLoading" class="text-sm" style="color:var(--txt-2)">Загрузка...</p>
      <div v-else-if="!feed.length" class="rounded-lg px-6 py-10 text-center text-sm" style="background:var(--bg-1);border:0.5px solid var(--border);color:var(--txt-3)">Пока нет сделок</div>
      <div v-else class="rounded-lg overflow-hidden" style="background:var(--bg-1);border:0.5px solid var(--border)">
        <table class="w-full">
          <thead>
            <tr class="font-mono uppercase" style="font-size:12px;letter-spacing:0.18em;color:rgba(139,149,165,0.7)">
              <th class="text-left font-normal px-5 py-3">Время</th>
              <th class="text-left font-normal py-3">Пара</th>
              <th class="text-left font-normal py-3">Сторона</th>
              <th class="text-left font-normal py-3">Действие</th>
              <th class="text-left font-normal py-3">Тип</th>
              <th class="text-right font-normal py-3">Размер</th>
              <th class="text-right font-normal py-3">Цена</th>
              <th class="text-right font-normal py-3">Копии</th>
              <th class="text-right font-normal py-3">Задержка</th>
              <th class="text-right font-normal py-3">Fee</th>
              <th class="text-right font-normal px-5 py-3">PnL</th>
            </tr>
          </thead>
          <tbody class="font-mono text-sm">
            <tr v-for="item in feed" :key="item.id" class="feed-row border-t cursor-pointer" style="border-color:var(--border)" @click="openCopies(item.id)">
              <td class="px-5 py-3 tabular-nums" style="color:var(--txt-2)">{{ fmtTime(item.created_at) }}</td>
              <td class="py-3 font-medium" style="color:var(--txt-1)">{{ item.coin }}</td>
              <td class="py-3">
                <span
                  v-if="feedSide(item.direction)"
                  class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded"
                  style="font-size:10px;letter-spacing:0.1em;border-width:1px;border-style:solid"
                  :style="feedSide(item.direction) === 'LONG'
                    ? 'color:var(--neon);border-color:rgba(0,255,136,0.3);background:rgba(0,255,136,0.05)'
                    : 'color:var(--red);border-color:rgba(255,71,87,0.3);background:rgba(255,71,87,0.05)'"
                >
                  <svg v-if="feedSide(item.direction) === 'LONG'" width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
                    <path d="m5 19 14-14"/><path d="M8 5h11v11"/>
                  </svg>
                  <svg v-else width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
                    <path d="m5 5 14 14"/><path d="M19 8v11H8"/>
                  </svg>
                  {{ feedSide(item.direction) }}
                </span>
                <span v-else style="color:var(--txt-3)">—</span>
              </td>
              <td class="py-3">
                <span
                  class="px-1.5 py-0.5 rounded"
                  style="font-size:10px;letter-spacing:0.08em;border-width:1px;border-style:solid"
                  :style="item.direction?.startsWith('Open')
                    ? 'color:var(--neon);border-color:rgba(0,255,136,0.3);background:rgba(0,255,136,0.06)'
                    : item.direction?.startsWith('Close')
                      ? 'color:var(--red);border-color:rgba(255,71,87,0.3);background:rgba(255,71,87,0.06)'
                      : 'color:var(--txt-3);border-color:var(--border);background:transparent'"
                >{{ item.direction?.startsWith('Open') ? 'OPEN' : item.direction?.startsWith('Close') ? 'CLOSE' : '—' }}</span>
              </td>
              <td class="py-3">
                <span class="inline-flex items-center gap-1.5">
                  <span
                    class="px-1.5 py-0.5 rounded"
                    style="font-size:10px;letter-spacing:0.07em;border-width:1px;border-style:solid"
                    :style="orderTypeBadgeStyle(item.order_type)"
                  >{{ orderTypeLabel(item.order_type) }}</span>
                  <span
                    v-if="item.order_type === 'cancelled'"
                    class="px-1.5 py-0.5 rounded"
                    style="font-size:10px;letter-spacing:0.12em;color:var(--neon);border:1px solid rgba(0,255,136,0.4);background:rgba(0,255,136,0.08)"
                  >CANCELLED</span>
                </span>
              </td>
              <td class="py-3 text-right tabular-nums" style="color:var(--txt-2)">{{ item.size }}</td>
              <td class="py-3 text-right tabular-nums" style="color:var(--txt-2)">${{ Number(item.price).toLocaleString() }}</td>
              <td class="py-3 text-right tabular-nums" :style="{color:rateColor(rate(item.copies))}">
                {{ (item.copies?.success ?? 0) }}/{{ item.copies?.total??0 }} ({{ rate(item.copies) }}%)
              </td>
              <td class="py-3 text-right tabular-nums" style="color:var(--txt-2)">{{ item.avg_latency_ms!=null?item.avg_latency_ms+'ms':'—' }}</td>
              <td class="py-3 text-right tabular-nums" style="color:var(--txt-2)">{{ fmtFee(item.total_fees) }}</td>
              <td class="px-5 py-3 text-right tabular-nums font-medium" :style="{color:pnlColor(item.total_pnl)}">{{ fmtPnl(item.total_pnl) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- TERMINAL ORDERS TAB -->
    <div v-if="tab==='terminal'">
      <div class="flex gap-3 mb-3">
        <select v-model="tFilterStatus" @change="tPage=1;loadTerminalOrders()" class="text-xs py-1.5 px-3" style="background:var(--bg-1)"><option value="">All</option><option value="filled">filled</option><option value="failed">failed</option><option value="skipped">skipped</option></select>
        <input v-model="tFilterCoin" placeholder="Coin" class="w-24 text-xs" @change="tPage=1;loadTerminalOrders()" />
      </div>
      <p v-if="tLoading" class="text-sm" style="color:var(--txt-2)">Загрузка...</p>
      <div v-else-if="!tOrders.length" class="rounded-lg px-6 py-10 text-center text-sm" style="background:var(--bg-1);border:0.5px solid var(--border);color:var(--txt-3)">Нет ордеров</div>
      <div v-else class="rounded-lg overflow-hidden" style="background:var(--bg-1);border:0.5px solid var(--border)">
        <table class="w-full text-sm">
          <thead><tr class="text-xs uppercase tracking-wider" style="color:var(--txt-3)">
            <th class="text-left px-4 py-2 font-normal">ID</th><th class="text-left px-4 py-2 font-normal">Terminal</th><th class="text-left px-4 py-2 font-normal">Coin</th><th class="text-left px-4 py-2 font-normal">Direction</th><th class="text-right px-4 py-2 font-normal">Size</th><th class="text-right px-4 py-2 font-normal">Price</th><th class="text-center px-4 py-2 font-normal">Status</th><th class="text-right px-4 py-2 font-normal">Latency</th>
          </tr></thead>
          <tbody>
            <tr v-for="o in tOrders" :key="o.id" class="border-t" style="border-color:var(--border)">
              <td class="px-4 py-2 font-mono text-xs" style="color:var(--txt-2)">{{ o.id }}</td>
              <td class="px-4 py-2 text-xs" style="color:var(--txt-2)">#{{ o.terminal_id }}</td>
              <td class="px-4 py-2" style="color:var(--txt-1)">{{ o.coin }}</td>
              <td class="px-4 py-2 text-xs" :style="{color:dirColor(o.direction)}">{{ o.direction }}</td>
              <td class="px-4 py-2 text-right font-mono text-xs" style="color:var(--txt-2)">{{ o.size||'—' }}</td>
              <td class="px-4 py-2 text-right font-mono text-xs" style="color:var(--txt-2)">{{ o.price||'—' }}</td>
              <td class="px-4 py-2 text-center"><span class="text-xs px-2 py-0.5 rounded-full" :style="statusStyle(o.status)">{{ o.status }}</span></td>
              <td class="px-4 py-2 text-right font-mono text-xs" style="color:var(--txt-2)">{{ o.latency_ms!=null?o.latency_ms+'ms':'—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="Math.ceil(tTotal/50)>1" class="flex gap-2 mt-3"><button v-for="p in Math.ceil(tTotal/50)" :key="p" @click="tPage=p;loadTerminalOrders()" class="px-3 py-1 text-xs rounded" :style="p===tPage?'background:var(--neon);color:var(--bg-0)':'background:var(--bg-2);color:var(--txt-2)'">{{ p }}</button></div>
    </div>

    <!-- MASTER ORDERS TAB -->
    <div v-if="tab==='master'">
      <div class="flex gap-3 mb-3">
        <input v-model="mFilterCoin" placeholder="Coin" class="w-24 text-xs" @change="mPage=1;loadMasterOrders()" />
      </div>
      <p v-if="mLoading" class="text-sm" style="color:var(--txt-2)">Загрузка...</p>
      <div v-else-if="!mOrders.length" class="rounded-lg px-6 py-10 text-center text-sm" style="background:var(--bg-1);border:0.5px solid var(--border);color:var(--txt-3)">Нет ордеров мастера</div>
      <div v-else class="rounded-lg overflow-hidden" style="background:var(--bg-1);border:0.5px solid var(--border)">
        <table class="w-full text-sm">
          <thead><tr class="text-xs uppercase tracking-wider" style="color:var(--txt-3)">
            <th class="text-left px-4 py-2 font-normal">ID</th><th class="text-left px-4 py-2 font-normal">Coin</th><th class="text-left px-4 py-2 font-normal">Direction</th><th class="text-left px-4 py-2 font-normal">Тип</th><th class="text-right px-4 py-2 font-normal">Size</th><th class="text-right px-4 py-2 font-normal">Price</th><th class="text-right px-4 py-2 font-normal">Leverage</th><th class="text-right px-4 py-2 font-normal">PnL</th>
          </tr></thead>
          <tbody>
            <tr v-for="o in mOrders" :key="o.id" class="border-t" style="border-color:var(--border)">
              <td class="px-4 py-2 font-mono text-xs" style="color:var(--txt-2)">{{ o.id }}</td>
              <td class="px-4 py-2" style="color:var(--txt-1)">{{ o.coin }}</td>
              <td class="px-4 py-2 text-xs" :style="{color:dirColor(o.direction)}">{{ o.direction }}</td>
              <td class="px-4 py-2">
                <span class="inline-flex items-center gap-1.5">
                  <span class="px-1.5 py-0.5 rounded" style="font-size:10px;letter-spacing:0.07em;border-width:1px;border-style:solid" :style="orderTypeBadgeStyle(o.order_type)">{{ orderTypeLabel(o.order_type) }}</span>
                  <span v-if="o.order_type === 'cancelled'" class="px-1.5 py-0.5 rounded" style="font-size:10px;letter-spacing:0.12em;color:var(--neon);border:1px solid rgba(0,255,136,0.4);background:rgba(0,255,136,0.08)">CANCELLED</span>
                </span>
              </td>
              <td class="px-4 py-2 text-right font-mono text-xs" style="color:var(--txt-2)">{{ o.size }}</td>
              <td class="px-4 py-2 text-right font-mono text-xs" style="color:var(--txt-2)">{{ Number(o.price).toLocaleString() }}</td>
              <td class="px-4 py-2 text-right text-xs" style="color:var(--txt-2)">{{ o.leverage }}x</td>
              <td class="px-4 py-2 text-right font-mono text-xs" :style="{color:pnlColor(Number(o.closed_pnl))}">{{ fmtPnl(Number(o.closed_pnl)) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="Math.ceil(mTotal/50)>1" class="flex gap-2 mt-3"><button v-for="p in Math.ceil(mTotal/50)" :key="p" @click="mPage=p;loadMasterOrders()" class="px-3 py-1 text-xs rounded" :style="p===mPage?'background:var(--neon);color:var(--bg-0)':'background:var(--bg-2);color:var(--txt-2)'">{{ p }}</button></div>
    </div>

    <!-- Copies popup -->
    <Teleport to="body">
      <div v-if="showCopies&&copiesData" class="fixed inset-0 z-50 flex items-center justify-center" style="background:rgba(0,0,0,0.65)" @click.self="showCopies=false">
        <div class="w-full rounded-lg overflow-hidden flex flex-col" style="max-width:560px;max-height:90vh;background:var(--bg-0);border:0.5px solid var(--border)" @click.stop>

          <!-- Header -->
          <div class="flex items-center justify-between px-5 py-4 shrink-0" style="background:var(--bg-1);border-bottom:0.5px solid var(--border)">
            <div class="flex items-center gap-3">
              <span class="font-mono text-xs uppercase tracking-widest" style="color:var(--txt-3)">Статистика копий</span>
              <span class="font-mono text-xs px-2 py-0.5 rounded" style="background:var(--bg-2);color:var(--txt-2)">#{{ copiesData.master_order_id }}</span>
            </div>
            <button @click="showCopies=false" class="w-7 h-7 flex items-center justify-center rounded text-sm" style="background:var(--bg-2);color:var(--txt-2)">✕</button>
          </div>

          <div class="overflow-auto flex-1 p-5 flex flex-col gap-4">

            <!-- Master order info -->
            <div class="rounded-lg p-4" style="background:var(--bg-1);border:0.5px solid var(--border)">
              <div class="text-xs mb-2 font-medium uppercase tracking-wider" style="color:var(--txt-3)">Ордер мастера</div>
              <div class="flex items-center gap-2 flex-wrap">
                <span class="font-semibold" style="color:var(--txt-1);font-size:15px">{{ copiesData.master_order?.coin }}</span>
                <span
                  class="px-2 py-0.5 rounded text-xs font-medium"
                  :style="copiesData.master_order?.direction?.includes('Long')
                    ? 'background:rgba(0,255,136,0.12);color:var(--neon)'
                    : 'background:rgba(255,71,87,0.12);color:var(--red)'"
                >{{ copiesData.master_order?.direction?.includes('Long') ? 'LONG' : 'SHORT' }}</span>
                <span
                  class="px-2 py-0.5 rounded text-xs"
                  :style="copiesData.master_order?.direction?.startsWith('Open')
                    ? 'background:rgba(0,255,136,0.08);color:var(--neon);border:0.5px solid rgba(0,255,136,0.3)'
                    : 'background:rgba(255,71,87,0.08);color:var(--red);border:0.5px solid rgba(255,71,87,0.3)'"
                >{{ copiesData.master_order?.direction?.startsWith('Open') ? 'OPEN' : 'CLOSE' }}</span>
              </div>
              <div class="grid grid-cols-3 gap-3 mt-3">
                <div>
                  <div class="text-xs mb-0.5" style="color:var(--txt-3)">Размер</div>
                  <div class="font-mono text-sm" style="color:var(--txt-1)">{{ copiesData.master_order?.size }}</div>
                </div>
                <div>
                  <div class="text-xs mb-0.5" style="color:var(--txt-3)">Цена</div>
                  <div class="font-mono text-sm" style="color:var(--txt-1)">${{ Number(copiesData.master_order?.price).toLocaleString() }}</div>
                </div>
                <div>
                  <div class="text-xs mb-0.5" style="color:var(--txt-3)">Плечо</div>
                  <div class="font-mono text-sm" style="color:var(--txt-1)">{{ copiesData.master_order?.leverage ?? '—' }}x</div>
                </div>
              </div>
            </div>

            <!-- Copy counts -->
            <div>
              <div class="text-xs mb-2 font-medium uppercase tracking-wider" style="color:var(--txt-3)">Копии</div>
              <div class="grid grid-cols-4 gap-2">
                <div class="rounded-lg p-3 text-center" style="background:var(--bg-1);border:0.5px solid var(--border)">
                  <div class="text-xs mb-1" style="color:var(--txt-3)">Всего</div>
                  <div class="text-xl font-semibold font-mono" style="color:var(--txt-1)">{{ copiesData.copies?.total }}</div>
                </div>
                <div class="rounded-lg p-3 text-center" style="background:rgba(0,255,136,0.06);border:0.5px solid rgba(0,255,136,0.2)">
                  <div class="text-xs mb-1" style="color:var(--neon);opacity:0.7">Filled</div>
                  <div class="text-xl font-semibold font-mono" style="color:var(--neon)">{{ copiesData.copies?.filled }}</div>
                </div>
                <div class="rounded-lg p-3 text-center" style="background:rgba(255,71,87,0.06);border:0.5px solid rgba(255,71,87,0.2)">
                  <div class="text-xs mb-1" style="color:var(--red);opacity:0.7">Failed</div>
                  <div class="text-xl font-semibold font-mono" style="color:var(--red)">{{ copiesData.copies?.failed }}</div>
                </div>
                <div class="rounded-lg p-3 text-center" style="background:rgba(245,158,11,0.06);border:0.5px solid rgba(245,158,11,0.2)">
                  <div class="text-xs mb-1" style="color:#f59e0b;opacity:0.7">Skipped</div>
                  <div class="text-xl font-semibold font-mono" style="color:#f59e0b">{{ copiesData.copies?.skipped }}</div>
                </div>
              </div>
              <!-- Success rate bar -->
              <div class="mt-3 rounded-lg p-3" style="background:var(--bg-1);border:0.5px solid var(--border)">
                <div class="flex items-center justify-between mb-1.5">
                  <span class="text-xs" style="color:var(--txt-3)">Успешность</span>
                  <span class="text-sm font-semibold font-mono" :style="{color:rateColor(copiesData.copies?.success_rate??0)}">{{ copiesData.copies?.success_rate }}%</span>
                </div>
                <div class="rounded-full overflow-hidden" style="height:6px;background:var(--bg-2)">
                  <div class="h-full rounded-full transition-all" :style="{width:(copiesData.copies?.success_rate??0)+'%',background:rateColor(copiesData.copies?.success_rate??0)}"></div>
                </div>
              </div>
            </div>

            <!-- Price -->
            <div>
              <div class="text-xs mb-2 font-medium uppercase tracking-wider" style="color:var(--txt-3)">Цены исполнения</div>
              <div class="grid grid-cols-4 gap-2">
                <div class="rounded-lg p-3" style="background:var(--bg-1);border:0.5px solid var(--border)">
                  <div class="text-xs mb-1" style="color:var(--txt-3)">Мастер</div>
                  <div class="font-mono text-xs" style="color:var(--txt-2)">{{ copiesData.price?.master ? '$'+Number(copiesData.price.master).toLocaleString() : '—' }}</div>
                </div>
                <div class="rounded-lg p-3" style="background:var(--bg-1);border:0.5px solid var(--border)">
                  <div class="text-xs mb-1" style="color:var(--txt-3)">Средняя</div>
                  <div class="font-mono text-xs" style="color:var(--txt-1)">{{ copiesData.price?.avg ? '$'+Number(copiesData.price.avg).toLocaleString() : '—' }}</div>
                </div>
                <div class="rounded-lg p-3" style="background:var(--bg-1);border:0.5px solid rgba(0,255,136,0.2)">
                  <div class="text-xs mb-1" style="color:var(--txt-3)">Лучшая</div>
                  <div class="font-mono text-xs" style="color:var(--neon)">{{ copiesData.price?.best ? '$'+Number(copiesData.price.best).toLocaleString() : '—' }}</div>
                </div>
                <div class="rounded-lg p-3" style="background:var(--bg-1);border:0.5px solid rgba(255,71,87,0.2)">
                  <div class="text-xs mb-1" style="color:var(--txt-3)">Худшая</div>
                  <div class="font-mono text-xs" style="color:var(--red)">{{ copiesData.price?.worst ? '$'+Number(copiesData.price.worst).toLocaleString() : '—' }}</div>
                </div>
              </div>
            </div>

            <!-- Slippage + Latency -->
            <div class="grid grid-cols-2 gap-3">
              <div class="rounded-lg p-4" style="background:var(--bg-1);border:0.5px solid var(--border)">
                <div class="text-xs mb-3 font-medium uppercase tracking-wider" style="color:var(--txt-3)">Проскальзывание</div>
                <div class="flex flex-col gap-1.5">
                  <div class="flex justify-between text-xs"><span style="color:var(--txt-3)">Среднее</span><span class="font-mono" style="color:var(--txt-1)">{{ copiesData.slippage_bps?.avg != null ? copiesData.slippage_bps.avg.toFixed(1)+' bps' : '—' }}</span></div>
                  <div class="flex justify-between text-xs"><span style="color:var(--txt-3)">Макс</span><span class="font-mono" style="color:var(--txt-1)">{{ copiesData.slippage_bps?.max != null ? copiesData.slippage_bps.max.toFixed(1)+' bps' : '—' }}</span></div>
                </div>
              </div>
              <div class="rounded-lg p-4" style="background:var(--bg-1);border:0.5px solid var(--border)">
                <div class="text-xs mb-3 font-medium uppercase tracking-wider" style="color:var(--txt-3)">Задержка</div>
                <div class="flex flex-col gap-1.5">
                  <div class="flex justify-between text-xs"><span style="color:var(--txt-3)">Среднее</span><span class="font-mono" style="color:var(--txt-1)">{{ copiesData.latency_ms?.avg != null ? copiesData.latency_ms.avg+'ms' : '—' }}</span></div>
                  <div class="flex justify-between text-xs"><span style="color:var(--txt-3)">Мин</span><span class="font-mono" style="color:var(--neon)">{{ copiesData.latency_ms?.min != null ? copiesData.latency_ms.min+'ms' : '—' }}</span></div>
                  <div class="flex justify-between text-xs"><span style="color:var(--txt-3)">Макс</span><span class="font-mono" style="color:var(--red)">{{ copiesData.latency_ms?.max != null ? copiesData.latency_ms.max+'ms' : '—' }}</span></div>
                </div>
              </div>
            </div>

            <!-- Volume / PnL / Fees -->
            <div class="grid grid-cols-3 gap-2">
              <div class="rounded-lg p-3" style="background:var(--bg-1);border:0.5px solid var(--border)">
                <div class="text-xs mb-1" style="color:var(--txt-3)">Объём</div>
                <div class="font-mono text-sm" style="color:var(--txt-1)">{{ copiesData.volume != null ? copiesData.volume.toFixed(5) : '—' }}</div>
              </div>
              <div class="rounded-lg p-3" style="background:var(--bg-1);border:0.5px solid var(--border)">
                <div class="text-xs mb-1" style="color:var(--txt-3)">PnL копий</div>
                <div class="font-mono text-sm" :style="{color:pnlColor(copiesData.total_pnl)}">{{ fmtPnl(copiesData.total_pnl) }}</div>
              </div>
              <div class="rounded-lg p-3" style="background:var(--bg-1);border:0.5px solid var(--border)">
                <div class="text-xs mb-1" style="color:var(--txt-3)">Комиссии</div>
                <div class="font-mono text-sm" style="color:var(--txt-2)">{{ fmtFee(copiesData.total_fees) }}</div>
              </div>
            </div>

          </div>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.feed-row { transition: background 0.15s; }
.feed-row:hover { background: rgba(30, 42, 58, 0.5); }
</style>
