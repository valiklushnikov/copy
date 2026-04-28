<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { getTerminalOrders, type TerminalOrderItem } from '../../api/trades'
import Modal from '../../components/common/Modal.vue'

const route = useRoute()
const router = useRouter()

const terminalId = Number(route.params.id)
const items = ref<TerminalOrderItem[]>([])
const total = ref(0)
const page = ref(1)
const perPage = 50
const loading = ref(true)
const error = ref('')

const selectedItem = ref<TerminalOrderItem | null>(null)

const totalPages = computed(() => Math.max(1, Math.ceil(total.value / perPage)))

async function load() {
  loading.value = true
  try {
    const data = await getTerminalOrders(terminalId, page.value, perPage)
    items.value = data.items || []
    total.value = data.total || 0
    error.value = ''
  } catch (e: any) {
    error.value = e.response?.data?.detail || e.message || 'Ошибка'
  } finally {
    loading.value = false
  }
}

function setPage(p: number) {
  page.value = p
  load()
}

onMounted(load)

// ---------------------------------------------------------------------------
// Formatting helpers
// ---------------------------------------------------------------------------

function timeHHMMSS(iso: string | null | undefined) {
  if (!iso) return '—'
  return new Date(iso).toLocaleTimeString('en-GB', { hour12: false })
}

function dateFmt(iso: string | null | undefined) {
  if (!iso) return ''
  return new Date(iso).toLocaleDateString('ru-RU', { day: '2-digit', month: '2-digit' })
}

function fmtNum(n: string | number | null | undefined) {
  if (n == null) return '—'
  const v = typeof n === 'string' ? Number(n) : n
  if (!Number.isFinite(v)) return String(n)
  return v.toLocaleString('en-US')
}

function fmtFee(f: string | null | undefined) {
  if (f == null || Number(f) === 0) return '—'
  return '$' + Number(f).toFixed(4)
}

function fmtPnl(p: string | null | undefined) {
  if (p == null || Number(p) === 0) return '—'
  const v = Number(p)
  const sign = v > 0 ? '+' : ''
  return `${sign}$${Math.abs(v).toFixed(2)}`
}

function pnlColor(p: string | null | undefined) {
  if (p == null || Number(p) === 0) return 'var(--txt-3)'
  return Number(p) > 0 ? 'var(--neon)' : 'var(--red)'
}

function statusStyle(s: string) {
  if (s === 'filled') return 'background:rgba(0,255,136,0.08);color:var(--neon);border-color:rgba(0,255,136,0.3)'
  if (s === 'failed') return 'background:rgba(255,71,87,0.06);color:var(--red);border-color:rgba(255,71,87,0.3)'
  if (s === 'skipped') return 'background:rgba(139,149,165,0.08);color:var(--txt-3);border-color:rgba(139,149,165,0.2)'
  return 'background:rgba(245,166,35,0.08);color:var(--amber);border-color:rgba(245,166,35,0.3)'
}

function statusLabel(s: string) {
  if (s === 'filled') return 'FILLED'
  if (s === 'failed') return 'FAILED'
  if (s === 'skipped') return 'SKIP'
  if (s === 'placed') return 'PLACED'
  return s.toUpperCase()
}

function tradeSide(item: TerminalOrderItem): 'LONG' | 'SHORT' | null {
  if (item.direction?.includes('Long')) return 'LONG'
  if (item.direction?.includes('Short')) return 'SHORT'
  // limit / tp / sl orders store raw side: B = buy = long, A = sell = short
  if (item.side === 'B') return 'LONG'
  if (item.side === 'A') return 'SHORT'
  return null
}

function actionLabel(item: TerminalOrderItem): string | null {
  if (item.direction?.startsWith('Open')) return 'OPEN'
  if (item.direction?.startsWith('Close')) return 'CLOSE'
  if (item.direction === 'limit') return 'LIMIT'
  if (item.direction === 'tp') return 'TP'
  if (item.direction === 'sl') return 'SL'
  if (item.direction === 'cancel') {
    if (item.cancelled_direction === 'tp') return 'CANCEL TP'
    if (item.cancelled_direction === 'sl') return 'CANCEL SL'
    return 'CANCEL'
  }
  return null
}

function actionBadgeStyle(item: TerminalOrderItem): string {
  if (item.direction?.startsWith('Open')) return 'color:var(--neon);border-color:rgba(0,255,136,0.3);background:rgba(0,255,136,0.06)'
  if (item.direction?.startsWith('Close')) return 'color:var(--red);border-color:rgba(255,71,87,0.3);background:rgba(255,71,87,0.06)'
  if (item.direction === 'tp') return 'color:var(--neon);border-color:rgba(0,255,136,0.3);background:rgba(0,255,136,0.06)'
  if (item.direction === 'sl') return 'color:var(--red);border-color:rgba(255,71,87,0.3);background:rgba(255,71,87,0.06)'
  if (item.direction === 'limit') return 'color:#38bdf8;border-color:rgba(56,189,248,0.3);background:rgba(56,189,248,0.06)'
  if (item.direction === 'cancel') {
    if (item.cancelled_direction === 'tp') return 'color:var(--neon);border-color:rgba(0,255,136,0.15);background:rgba(0,255,136,0.04)'
    if (item.cancelled_direction === 'sl') return 'color:var(--red);border-color:rgba(255,71,87,0.15);background:rgba(255,71,87,0.04)'
  }
  return 'color:var(--txt-3);border-color:var(--border);background:transparent'
}

function displayPrice(item: TerminalOrderItem): string {
  // for cancel records use the original order's target price
  if (item.direction === 'cancel') {
    const p = item.cancelled_master_price
    if (!p) return '—'
    const n = Number(p)
    if (isNaN(n) || n === 0) return '—'
    return '$' + fmtNum(p)
  }
  // filled price first, then master_price (limit/trigger target price)
  const p = item.price ?? item.master_price
  if (!p) return '—'
  const n = Number(p)
  if (isNaN(n) || n === 0) return '—'
  return '$' + fmtNum(p)
}

function displaySize(item: TerminalOrderItem): string {
  if (item.direction === 'cancel') return item.cancelled_size ?? '—'
  return item.size ?? '—'
}

// Derive a canonical type string that includes cancel context
function effectiveType(item: TerminalOrderItem): string {
  if (item.direction === 'cancel') {
    if (item.cancelled_direction === 'tp') return 'cancelled_tp'
    if (item.cancelled_direction === 'sl') return 'cancelled_sl'
    return 'cancel'
  }
  return item.order_type ?? item.direction ?? ''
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
  if (t === 'cancelled_tp') return 'Cancel TP'
  if (t === 'cancelled_sl') return 'Cancel SL'
  if (t === 'cancel') return 'Cancel'
  return t ?? '—'
}
</script>

<template>
  <div>
    <div class="flex items-center gap-3 mb-1">
      <button
        @click="router.push('/terminals')"
        class="flex items-center gap-1.5 text-xs px-3 py-1.5 rounded"
        style="background: var(--bg-2); color: var(--txt-2); border: 0.5px solid var(--border)"
      >
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
          <path d="m15 18-6-6 6-6"/>
        </svg>
        Назад
      </button>
      <h1 class="text-lg font-medium" style="color: var(--txt-1)">
        История терминала <span class="font-mono" style="color: var(--txt-3)">#{{ terminalId }}</span>
      </h1>
    </div>
    <p class="mb-5 text-sm" style="color: var(--txt-3); padding-left: 56px">
      Скопированные ордера · всего {{ total }}
    </p>

    <p v-if="loading" class="text-sm" style="color: var(--txt-2)">Загрузка...</p>
    <p v-else-if="error" class="text-sm px-4 py-3 rounded" :style="`color: var(--red); background: var(--red-bg); border: 0.5px solid var(--red-muted)`">{{ error }}</p>

    <template v-else>
      <div
        v-if="!items.length"
        class="rounded-lg px-6 py-10 text-center text-sm"
        style="background: var(--bg-1); border: 0.5px solid var(--border); color: var(--txt-3)"
      >
        Нет ордеров
      </div>

      <div v-else class="rounded-lg overflow-x-auto" style="background: var(--bg-1); border: 0.5px solid var(--border)">
        <table class="w-full" style="min-width: 760px">
          <thead>
            <tr class="font-mono uppercase" style="font-size:12px;letter-spacing:0.18em;color:rgba(139,149,165,0.7)">
              <th class="text-left font-normal px-5 py-3">Время</th>
              <th class="text-left font-normal py-3">Пара</th>
              <th class="text-left font-normal py-3">Сторона</th>
              <th class="text-left font-normal py-3">Действие</th>
              <th class="text-left font-normal py-3">Тип</th>
              <th class="text-right font-normal py-3">Размер</th>
              <th class="text-right font-normal py-3">Цена</th>
              <th class="text-center font-normal py-3">Статус</th>
              <th class="text-right font-normal py-3">Задержка</th>
              <th class="text-right font-normal py-3">Fee</th>
              <th class="text-right font-normal px-5 py-3">PnL</th>
            </tr>
          </thead>
          <tbody class="font-mono text-sm">
            <tr
              v-for="item in items"
              :key="item.id"
              class="feed-row border-t"
              style="border-color: var(--border); cursor: pointer"
              @click="selectedItem = item"
            >
              <td class="px-5 py-3 tabular-nums">
                <span style="color: var(--txt-2)">{{ timeHHMMSS(item.created_at) }}</span>
                <span class="ml-1" style="color: var(--txt-3); font-size: 11px">{{ dateFmt(item.created_at) }}</span>
              </td>
              <td class="py-3 font-medium" style="color: var(--txt-1)">{{ item.coin }}</td>
              <td class="py-3">
                <span
                  v-if="tradeSide(item)"
                  class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded"
                  style="font-size:10px;letter-spacing:0.1em;border-width:1px;border-style:solid"
                  :style="tradeSide(item) === 'LONG'
                    ? 'color:var(--neon);border-color:rgba(0,255,136,0.3);background:rgba(0,255,136,0.05)'
                    : 'color:var(--red);border-color:rgba(255,71,87,0.3);background:rgba(255,71,87,0.05)'"
                >
                  <svg v-if="tradeSide(item) === 'LONG'" width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
                    <path d="m5 19 14-14"/><path d="M8 5h11v11"/>
                  </svg>
                  <svg v-else width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
                    <path d="m5 5 14 14"/><path d="M19 8v11H8"/>
                  </svg>
                  {{ tradeSide(item) }}
                </span>
                <span v-else style="color:var(--txt-3)">—</span>
              </td>
              <td class="py-3">
                <span
                  v-if="actionLabel(item)"
                  class="px-1.5 py-0.5 rounded"
                  style="font-size:10px;letter-spacing:0.08em;border-width:1px;border-style:solid"
                  :style="actionBadgeStyle(item)"
                >{{ actionLabel(item) }}</span>
                <span v-else style="color:var(--txt-3)">—</span>
              </td>
              <td class="py-3">
                <span
                  class="px-1.5 py-0.5 rounded"
                  style="font-size:10px;letter-spacing:0.07em;border-width:1px;border-style:solid"
                  :style="orderTypeBadgeStyle(effectiveType(item))"
                >{{ orderTypeLabel(effectiveType(item)) }}</span>
              </td>
              <td class="py-3 text-right tabular-nums" style="color: var(--txt-2)">{{ displaySize(item) }}</td>
              <td class="py-3 text-right tabular-nums" style="color: var(--txt-2)">
                {{ displayPrice(item) }}
              </td>
              <td class="py-3 text-center">
                <span
                  class="px-1.5 py-0.5 rounded"
                  style="font-size:10px;letter-spacing:0.08em;border-width:1px;border-style:solid"
                  :style="statusStyle(item.status)"
                >{{ statusLabel(item.status) }}</span>
              </td>
              <td class="py-3 text-right tabular-nums" style="color: var(--txt-2)">
                {{ item.latency_ms != null ? `${item.latency_ms}ms` : '—' }}
              </td>
              <td class="py-3 text-right tabular-nums" style="color: var(--txt-2)">
                {{ fmtFee(item.fee) }}
              </td>
              <td class="px-5 py-3 text-right tabular-nums font-medium" :style="{ color: pnlColor(item.closed_pnl) }">
                {{ fmtPnl(item.closed_pnl) }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div v-if="totalPages > 1" class="flex gap-2 mt-3">
        <button
          v-for="p in totalPages"
          :key="p"
          @click="setPage(p)"
          class="px-3 py-1 text-xs rounded"
          :style="p === page
            ? 'background: var(--neon); color: var(--bg-0)'
            : 'background: var(--bg-2); color: var(--txt-2)'"
        >{{ p }}</button>
      </div>
    </template>

    <!-- ===================================================================== -->
    <!-- Order detail modal                                                     -->
    <!-- ===================================================================== -->
    <Modal :show="!!selectedItem" title="Детали ордера" @close="selectedItem = null" width="480px">
      <div v-if="selectedItem" class="flex flex-col gap-3 text-sm">

        <!-- Status -->
        <div class="flex items-center justify-between">
          <span style="color: var(--txt-2)">Статус</span>
          <span
            class="px-2 py-0.5 rounded font-mono"
            style="font-size:11px;letter-spacing:0.08em;border-width:1px;border-style:solid"
            :style="statusStyle(selectedItem.status)"
          >{{ statusLabel(selectedItem.status) }}</span>
        </div>

        <!-- Error block -->
        <div
          v-if="selectedItem.error_message || selectedItem.error_code"
          class="rounded-lg px-4 py-3 flex flex-col gap-1"
          style="background: var(--red-bg); border: 0.5px solid var(--red-muted)"
        >
          <div v-if="selectedItem.error_code" class="flex items-center gap-2">
            <span class="text-xs font-mono" style="color: var(--txt-3)">Код:</span>
            <span class="text-xs font-mono" style="color: var(--red)">{{ selectedItem.error_code }}</span>
          </div>
          <p v-if="selectedItem.error_message" class="text-xs leading-relaxed" style="color: var(--red)">
            {{ selectedItem.error_message }}
          </p>
        </div>

        <div style="border-top: 0.5px solid var(--border)"></div>

        <!-- Order fields -->
        <div class="flex justify-between">
          <span style="color: var(--txt-2)">ID ордера</span>
          <span class="font-mono" style="color: var(--txt-1)">#{{ selectedItem.id }}</span>
        </div>
        <div class="flex justify-between">
          <span style="color: var(--txt-2)">Master order ID</span>
          <span class="font-mono" style="color: var(--txt-1)">#{{ selectedItem.master_order_id }}</span>
        </div>
        <div class="flex justify-between">
          <span style="color: var(--txt-2)">Время</span>
          <span class="font-mono" style="color: var(--txt-1)">
            {{ timeHHMMSS(selectedItem.created_at) }} {{ dateFmt(selectedItem.created_at) }}
          </span>
        </div>
        <div class="flex justify-between">
          <span style="color: var(--txt-2)">Пара</span>
          <span class="font-mono font-medium" style="color: var(--txt-1)">{{ selectedItem.coin }}</span>
        </div>
        <div class="flex justify-between items-center">
          <span style="color: var(--txt-2)">Сторона / Действие</span>
          <div class="flex items-center gap-1.5">
            <span
              v-if="tradeSide(selectedItem)"
              class="px-2 py-0.5 rounded font-mono"
              style="font-size:11px;letter-spacing:0.08em;border-width:1px;border-style:solid"
              :style="tradeSide(selectedItem) === 'LONG'
                ? 'color:var(--neon);border-color:rgba(0,255,136,0.3);background:rgba(0,255,136,0.05)'
                : 'color:var(--red);border-color:rgba(255,71,87,0.3);background:rgba(255,71,87,0.05)'"
            >{{ tradeSide(selectedItem) }}</span>
            <span
              v-if="actionLabel(selectedItem)"
              class="px-2 py-0.5 rounded font-mono"
              style="font-size:11px;letter-spacing:0.08em;border-width:1px;border-style:solid"
              :style="actionBadgeStyle(selectedItem)"
            >{{ actionLabel(selectedItem) }}</span>
          </div>
        </div>
        <div class="flex justify-between items-center">
          <span style="color: var(--txt-2)">Тип</span>
          <span
            class="px-2 py-0.5 rounded font-mono"
            style="font-size:11px;letter-spacing:0.08em;border-width:1px;border-style:solid"
            :style="orderTypeBadgeStyle(effectiveType(selectedItem))"
          >{{ orderTypeLabel(effectiveType(selectedItem)) }}</span>
        </div>
        <div class="flex justify-between">
          <span style="color: var(--txt-2)">Размер / Заполнено</span>
          <span class="font-mono" style="color: var(--txt-1)">
            {{ displaySize(selectedItem) }}
            <span v-if="selectedItem.filled_size" style="color: var(--txt-3)"> / {{ selectedItem.filled_size }}</span>
          </span>
        </div>
        <div class="flex justify-between">
          <span style="color: var(--txt-2)">Цена исполнения</span>
          <span class="font-mono" style="color: var(--txt-1)">
            {{ selectedItem.price ? '$' + fmtNum(selectedItem.price) : '—' }}
          </span>
        </div>
        <div v-if="selectedItem.direction === 'cancel' ? selectedItem.cancelled_master_price : selectedItem.master_price" class="flex justify-between">
          <span style="color: var(--txt-2)">Целевая цена</span>
          <span class="font-mono" style="color: var(--txt-2)">
            ${{ fmtNum(selectedItem.direction === 'cancel' ? selectedItem.cancelled_master_price : selectedItem.master_price) }}
          </span>
        </div>
        <div v-if="selectedItem.leverage" class="flex justify-between">
          <span style="color: var(--txt-2)">Плечо</span>
          <span class="font-mono" style="color: var(--txt-1)">{{ selectedItem.leverage }}x</span>
        </div>
        <div class="flex justify-between">
          <span style="color: var(--txt-2)">Задержка</span>
          <span class="font-mono" style="color: var(--txt-1)">
            {{ selectedItem.latency_ms != null ? `${selectedItem.latency_ms}ms` : '—' }}
          </span>
        </div>
        <div v-if="selectedItem.slippage_bps != null" class="flex justify-between">
          <span style="color: var(--txt-2)">Проскальзывание</span>
          <span class="font-mono" style="color: var(--txt-1)">{{ selectedItem.slippage_bps }} bps</span>
        </div>
        <div class="flex justify-between">
          <span style="color: var(--txt-2)">Fee</span>
          <span class="font-mono" style="color: var(--txt-1)">{{ fmtFee(selectedItem.fee) }}</span>
        </div>
        <div class="flex justify-between">
          <span style="color: var(--txt-2)">PnL</span>
          <span class="font-mono font-medium" :style="{ color: pnlColor(selectedItem.closed_pnl) }">
            {{ fmtPnl(selectedItem.closed_pnl) }}
          </span>
        </div>
        <div v-if="selectedItem.hl_order_id" class="flex justify-between">
          <span style="color: var(--txt-2)">HL Order ID</span>
          <span class="font-mono text-xs" style="color: var(--txt-3)">{{ selectedItem.hl_order_id }}</span>
        </div>
        <div v-if="selectedItem.hash" class="flex justify-between items-start gap-4">
          <span style="color: var(--txt-2); flex-shrink: 0">Hash</span>
          <span class="font-mono text-xs break-all text-right" style="color: var(--txt-3)">{{ selectedItem.hash }}</span>
        </div>

        <div class="pt-1">
          <button
            @click="selectedItem = null"
            class="w-full py-2 rounded text-sm"
            style="background: var(--bg-2); color: var(--txt-1)"
          >Закрыть</button>
        </div>
      </div>
    </Modal>
  </div>
</template>

<style scoped>
.feed-row { transition: background 0.15s; }
.feed-row:hover { background: rgba(30, 42, 58, 0.5); }
</style>
