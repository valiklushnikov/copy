<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { getHealthDetailed, type HealthDetailed } from '../../api/health'
import {
  getTradesFeed,
  type TradeFeedItem,
  type TradeFeedCopies,
} from '../../api/trades'
import StatsCard from '../../components/admin/StatsCard.vue'
import WorkerStatus from '../../components/admin/WorkerStatus.vue'

const health = ref<HealthDetailed | null>(null)
const feed = ref<TradeFeedItem[]>([])
const loading = ref(true)
const error = ref('')
const now = ref(Date.now())

let healthTimer: ReturnType<typeof setInterval> | null = null
let feedTimer: ReturnType<typeof setInterval> | null = null
let nowTimer: ReturnType<typeof setInterval> | null = null

// ---------------------------------------------------------------------------
// Data loading
// ---------------------------------------------------------------------------

async function loadHealth() {
  try {
    health.value = await getHealthDetailed()
    error.value = ''
  } catch (e: unknown) {
    const err = e as {
      response?: { data?: { detail?: string } }
      message?: string
    }
    error.value =
      err.response?.data?.detail || err.message || 'Failed to load health'
  }
}

async function loadFeed() {
  try {
    const data = await getTradesFeed(20)
    feed.value = data.items || []
  } catch {
    // Non-fatal — leave health error alone.
  }
}

onMounted(async () => {
  await Promise.all([loadHealth(), loadFeed()])
  loading.value = false
  healthTimer = setInterval(loadHealth, 10_000)
  feedTimer = setInterval(loadFeed, 30_000)
  nowTimer = setInterval(() => {
    now.value = Date.now()
  }, 1000)
})

onUnmounted(() => {
  if (healthTimer) clearInterval(healthTimer)
  if (feedTimer) clearInterval(feedTimer)
  if (nowTimer) clearInterval(nowTimer)
})

// ---------------------------------------------------------------------------
// Derived stats
// ---------------------------------------------------------------------------

const terminalsActive = computed(() => health.value?.terminals?.active ?? 0)
const terminalsError = computed(() => health.value?.terminals?.error ?? 0)
const terminalsTotal = computed(() => health.value?.terminals?.total ?? 0)
const terminalsColor = computed(() => {
  if (terminalsTotal.value === 0) return 'var(--txt-3)'
  if (terminalsError.value > 0) return 'var(--amber)'
  return 'var(--neon)'
})

const workersTotal = computed(() => health.value?.workers.length ?? 0)
const workersAlive = computed(() => health.value?.workers_alive ?? 0)
const workersColor = computed(() =>
  workersTotal.value > 0 && workersAlive.value === workersTotal.value
    ? 'var(--neon)'
    : workersTotal.value === 0
      ? 'var(--txt-3)'
      : 'var(--red)',
)

const queueTasks = computed(
  () =>
    (health.value?.queues.tasks ?? 0) + (health.value?.queues.urgent ?? 0),
)
const queueResults = computed(() => health.value?.queues.results ?? 0)

function queueColor(n: number) {
  if (n === 0) return 'var(--neon)'
  if (n > 100) return 'var(--red)'
  return 'var(--amber)'
}

// ---------------------------------------------------------------------------
// Formatting helpers
// ---------------------------------------------------------------------------

function timeHHMMSS(iso: string | null | undefined) {
  if (!iso) return ''
  return new Date(iso).toLocaleTimeString('en-GB', { hour12: false })
}

function ago(heartbeatSec: number): string {
  const diff = Math.max(0, Math.floor(now.value / 1000) - heartbeatSec)
  if (diff < 60) return `${diff} сек назад`
  if (diff < 3600) return `${Math.floor(diff / 60)} мин назад`
  return `${Math.floor(diff / 3600)} ч назад`
}

function successRate(copies: TradeFeedCopies | undefined) {
  if (!copies || !copies.total) return 0
  return Math.round(((copies.success) / copies.total) * 100)
}

function copiesColor(rate: number) {
  if (rate >= 95) return 'var(--neon)'
  if (rate >= 80) return 'var(--amber)'
  return 'var(--red)'
}

function directionColor(dir: string) {
  if (dir.startsWith('Open')) return 'var(--neon)'
  if (dir.startsWith('Close')) return 'var(--red)'
  return 'var(--txt-1)'
}

function formatPnl(pnl: number | null | undefined) {
  if (pnl == null || pnl === 0) return '—'
  const sign = pnl > 0 ? '+' : ''
  return `${sign}$${Math.abs(pnl).toFixed(2).replace('-', '')}`
}

function pnlColor(pnl: number | null | undefined) {
  if (pnl == null || pnl === 0) return 'var(--txt-3)'
  return pnl > 0 ? 'var(--neon)' : 'var(--red)'
}

function fmtNum(n: number | string | null | undefined) {
  if (n == null) return '—'
  const v = typeof n === 'string' ? Number(n) : n
  if (!Number.isFinite(v)) return String(n)
  return v.toLocaleString('en-US')
}

function fmtFee(f: number | null | undefined) {
  if (f == null || f === 0) return '—'
  return '$' + Number(f).toFixed(4)
}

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
</script>

<template>
  <div>
    <h1 class="text-xl font-semibold" style="color: var(--txt-1)">Панель</h1>
    <p class="mt-1 text-xs" style="color: var(--txt-3)">
      Обзор системы
    </p>

    <p v-if="loading" class="mt-6 text-sm" style="color: var(--txt-2)">
      Загрузка...
    </p>

    <p
      v-else-if="error"
      class="mt-6 text-sm px-4 py-3 rounded"
      :style="`color: var(--red); background: var(--red-bg); border: 0.5px solid var(--red-muted)`"
    >
      {{ error }}
    </p>

    <template v-else>
      <!-- ================================================================= -->
      <!-- Section 1: Stats cards                                             -->
      <!-- ================================================================= -->
      <div class="mt-6 grid gap-4" style="grid-template-columns: repeat(auto-fit, minmax(180px, 1fr))">
        <StatsCard
          label="Воркеры"
          :value="`${workersAlive} / ${workersTotal}`"
          :color="workersColor"
        />
        <StatsCard
          label="Терминалы"
          :value="`${terminalsActive} / ${terminalsTotal}`"
          :color="terminalsColor"
          :subtitle="terminalsError > 0 ? `${terminalsError} с ошибкой` : 'активные / всего'"
        />
        <StatsCard
          label="Очередь"
          :value="queueTasks"
          :color="queueColor(queueTasks)"
          :subtitle="
            `tasks: ${health?.queues.tasks ?? 0} · urgent: ${health?.queues.urgent ?? 0}`
          "
        />
        <StatsCard
          label="Результаты"
          :value="queueResults"
          :color="queueColor(queueResults)"
          subtitle="ожидающие результаты"
        />
      </div>

      <!-- ================================================================= -->
      <!-- Section 2: System status                                           -->
      <!-- ================================================================= -->
      <div
        class="mt-5 flex items-center gap-6 px-5 py-3 rounded-lg"
        style="background: var(--bg-1); border: 0.5px solid var(--border)"
      >
        <div class="flex items-center gap-2 text-sm">
          <span
            class="w-2 h-2 rounded-full"
            :style="{
              background: health?.redis ? 'var(--neon)' : 'var(--red)',
            }"
          ></span>
          <span style="color: var(--txt-2)">Redis</span>
        </div>
        <div class="flex items-center gap-2 text-sm">
          <span
            class="w-2 h-2 rounded-full"
            :style="{
              background: health?.database ? 'var(--neon)' : 'var(--red)',
            }"
          ></span>
          <span style="color: var(--txt-2)">Database</span>
        </div>
        <div class="ml-auto text-xs" style="color: var(--txt-3)">
          status:
          <span
            :style="{
              color:
                health?.status === 'ok' ? 'var(--neon)' : 'var(--amber)',
            }"
          >
            {{ health?.status ?? 'unknown' }}
          </span>
        </div>
      </div>

      <!-- ================================================================= -->
      <!-- Section 3: Workers                                                 -->
      <!-- ================================================================= -->
      <div class="mt-6 rounded-lg p-4" style="background: var(--bg-1); border: 0.5px solid var(--border)">
        <div
          class="text-xs uppercase tracking-wider mb-2"
          style="color: var(--txt-3)"
        >
          Воркеры
        </div>
        <div v-if="!health?.workers?.length" class="text-sm" style="color: var(--txt-3)">
          Нет подключённых воркеров
        </div>
        <div v-else class="flex flex-col gap-2">
          <WorkerStatus
            v-for="w in health.workers"
            :key="w.id"
            :worker="w"
            :ago="ago(w.last_heartbeat)"
          />
        </div>
      </div>

      <!-- ================================================================= -->
      <!-- Section 4: Recent trades feed                                      -->
      <!-- ================================================================= -->
      <div class="mt-6">
        <div
          class="text-xs uppercase tracking-wider mb-2"
          style="color: var(--txt-3)"
        >
          Последние сделки
        </div>
        <div
          v-if="!feed.length"
          class="text-sm px-5 py-10 rounded-lg text-center"
          style="
            color: var(--txt-3);
            background: var(--bg-1);
            border: 0.5px solid var(--border);
          "
        >
          Пока нет сделок
        </div>
        <div
          v-else
          class="rounded-lg overflow-x-auto"
          style="background: var(--bg-1); border: 0.5px solid var(--border)"
        >
          <table class="w-full" style="min-width: 700px">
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
              <tr
                v-for="item in feed"
                :key="item.id"
                class="feed-row border-t"
                style="border-color: var(--border)"
              >
                <td class="px-5 py-3 tabular-nums" style="color: var(--txt-2)">
                  {{ timeHHMMSS(item.created_at) }}
                </td>
                <td class="py-3 font-medium" style="color: var(--txt-1)">
                  {{ item.coin }}
                </td>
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
                <td class="py-3 text-right tabular-nums" style="color: var(--txt-2)">
                  {{ item.size }}
                </td>
                <td class="py-3 text-right tabular-nums" style="color: var(--txt-2)">
                  ${{ fmtNum(item.price) }}
                </td>
                <td
                  class="py-3 text-right tabular-nums"
                  :style="{ color: copiesColor(successRate(item.copies)) }"
                >
                  {{ (item.copies?.success ?? 0) }}/{{ item.copies?.total ?? 0 }}
                  ({{ successRate(item.copies) }}%)
                </td>
                <td class="py-3 text-right tabular-nums" style="color: var(--txt-2)">
                  {{ item.avg_latency_ms != null ? `${item.avg_latency_ms}ms` : '—' }}
                </td>
                <td class="py-3 text-right tabular-nums" style="color: var(--txt-2)">
                  {{ fmtFee(item.total_fees) }}
                </td>
                <td class="px-5 py-3 text-right tabular-nums font-medium" :style="{ color: pnlColor(item.total_pnl) }">
                  {{ formatPnl(item.total_pnl) }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.feed-row { transition: background 0.15s; }
.feed-row:hover { background: rgba(30, 42, 58, 0.5); }
</style>
