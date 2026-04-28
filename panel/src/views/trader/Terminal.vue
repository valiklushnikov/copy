<script setup lang="ts">
import { ref, onMounted, onUnmounted, watch, nextTick, computed } from 'vue'
import { createChart, CandlestickSeries, ColorType, LineStyle, type IChartApi, type ISeriesApi, type CandlestickData, type Time, type IPriceLine } from 'lightweight-charts'
import {
  getBalance, getInstruments, placeOrder, closePosition, setLeverage, getCandles, getTradesFeed, getTradesFeedPaged, getActiveTrades, cancelOrder, setTpsl, type ActiveTrade, type OpenOrder,
} from '../../api/trading'

/* ------------------------------------------------------------------ */
/* State                                                               */
/* ------------------------------------------------------------------ */

interface Instrument { coin: string; asset_index: number; sz_decimals: number; max_leverage: number }

const instruments = ref<Instrument[]>([])
const selectedCoin = ref('BTC')
const balance = ref<{ account_value: string; total_margin_used: string; withdrawable: string } | null>(null)
const activeTrades = ref<ActiveTrade[]>([])
const feed = ref<any[]>([])

// Order form
const side = ref<'buy' | 'sell'>('buy')
const size = ref(0.001)
const orderType = ref<'market' | 'limit'>('market')
const price = ref<number | undefined>(undefined)
const orderLoading = ref(false)
const orderResult = ref<{ ok: boolean; msg: string } | null>(null)

// TP / SL (market orders only)
const tp = ref<number | undefined>(undefined)
const sl = ref<number | undefined>(undefined)

const hasOpenPosition = computed(() =>
  activeTrades.value.some(
    t => t.coin === selectedCoin.value &&
         t.position &&
         t.side === (side.value === 'buy' ? 'long' : 'short')
  )
)

watch(hasOpenPosition, (has) => {
  if (has) {
    tp.value = undefined
    sl.value = undefined
  }
})

// Leverage
const leverageVal = ref(5)
const showLevModal = ref(false)
const levInput = ref(5)

// Partial close modal
interface CloseTarget { coin: string; size: string; side: 'long' | 'short' }
const closeTarget = ref<CloseTarget | null>(null)
const closePercent = ref<25 | 50 | 75 | 100>(100)
const closeLoading = ref(false)
const closeError = ref<string | null>(null)

const cancelledOids = ref<number[]>([])

const priceLines = new Map<number, IPriceLine>()

// Chart
const chartRef = ref<HTMLDivElement | null>(null)
let chart: IChartApi | null = null
let candleSeries: ISeriesApi<'Candlestick'> | null = null
const interval = ref('15m')

const loading = ref(true)
let balanceTimer: ReturnType<typeof setInterval> | null = null
let feedTimer: ReturnType<typeof setInterval> | null = null

// All trades modal
const showAllTrades = ref(false)
const allFeedItems = ref<any[]>([])
const allFeedTotal = ref(0)
const allFeedPage = ref(1)
const allFeedLoading = ref(false)
const allFeedCoin = ref('')
const ALL_FEED_PER_PAGE = 50

async function loadAllFeed(page = 1) {
  allFeedLoading.value = true
  allFeedPage.value = page
  try {
    const data = await getTradesFeedPaged(page, ALL_FEED_PER_PAGE, allFeedCoin.value.toUpperCase() || undefined)
    allFeedItems.value = data.items || []
    allFeedTotal.value = data.total || 0
  } catch { /* */ }
  finally { allFeedLoading.value = false }
}

function openAllTrades() {
  showAllTrades.value = true
  allFeedCoin.value = ''
  loadAllFeed(1)
}

function allFeedTotalPages() { return Math.max(1, Math.ceil(allFeedTotal.value / ALL_FEED_PER_PAGE)) }

/* ------------------------------------------------------------------ */
/* Data loaders                                                        */
/* ------------------------------------------------------------------ */

async function loadInstruments() {
  try { instruments.value = await getInstruments(); if (instruments.value.length && !instruments.value.find(i => i.coin === selectedCoin.value)) selectedCoin.value = instruments.value[0].coin } catch { /* */ }
}
async function loadBalance() { try { balance.value = await getBalance() } catch { /* */ } }
async function loadActiveTrades() {
  try { activeTrades.value = await getActiveTrades() } catch { /* */ }
  updateChartLines()
}
async function loadFeed() { try { feed.value = (await getTradesFeed(10)).items || [] } catch { /* */ } }

async function loadCandles() {
  try {
    const data: CandlestickData<Time>[] = await getCandles(selectedCoin.value, interval.value)
    if (candleSeries && data.length) candleSeries.setData(data)
  } catch { /* */ }
}

function updateChartLines() {
  if (!candleSeries) return
  for (const line of priceLines.values()) candleSeries.removePriceLine(line)
  priceLines.clear()
  const allOrders = activeTrades.value.flatMap(t => t.orders)
  for (const order of allOrders) {
    if (order.coin !== selectedCoin.value) continue
    const price = parseFloat(order.price)
    if (isNaN(price) || price <= 0) continue
    const color = order.order_type === 'tp' ? '#00ff88' : order.order_type === 'sl' ? '#ff4757' : '#7b8fa1'
    const title = order.order_type === 'tp' ? 'TP' : order.order_type === 'sl' ? 'SL' : 'Limit'
    const line = candleSeries.createPriceLine({
      price,
      color,
      lineWidth: 1,
      lineStyle: LineStyle.Dashed,
      axisLabelVisible: true,
      title,
    })
    priceLines.set(order.oid, line)
  }
}

/* ------------------------------------------------------------------ */
/* Chart setup                                                         */
/* ------------------------------------------------------------------ */

function initChart() {
  if (!chartRef.value || chart) return
  chart = createChart(chartRef.value, {
    width: chartRef.value.clientWidth,
    height: 400,
    layout: { background: { type: ColorType.Solid, color: '#111820' }, textColor: '#8b95a5' },
    grid: { vertLines: { color: '#1e2a3a' }, horzLines: { color: '#1e2a3a' } },
    crosshair: {
      vertLine: { color: '#00ff88', width: 1, style: 3, labelBackgroundColor: '#00ff88' },
      horzLine: { color: '#00ff88', width: 1, style: 3, labelBackgroundColor: '#00ff88' },
    },
    timeScale: { borderColor: '#1e2a3a', timeVisible: true },
    rightPriceScale: { borderColor: '#1e2a3a' },
  })
  candleSeries = chart.addSeries(CandlestickSeries, {
    upColor: '#00ff88', downColor: '#ff4757',
    borderUpColor: '#00ff88', borderDownColor: '#ff4757',
    wickUpColor: '#00ff88', wickDownColor: '#ff4757',
  })
  updateChartLines()
  const ro = new ResizeObserver(() => { if (chart && chartRef.value) chart.applyOptions({ width: chartRef.value.clientWidth }) })
  ro.observe(chartRef.value)
}

/* ------------------------------------------------------------------ */
/* Actions                                                             */
/* ------------------------------------------------------------------ */

function toNum(v: number | string | undefined): number | undefined {
  if (v === '' || v == null) return undefined
  const n = Number(v)
  return isNaN(n) ? undefined : n
}

async function handleOrder() {
  orderLoading.value = true; orderResult.value = null
  try {
    const res = await placeOrder({
      coin: selectedCoin.value,
      side: side.value,
      size: size.value,
      price: orderType.value === 'limit' ? toNum(price.value) : undefined,
      order_type: orderType.value,
      tp: orderType.value === 'market' ? toNum(tp.value) : undefined,
      sl: orderType.value === 'market' ? toNum(sl.value) : undefined,
    })
    orderResult.value = { ok: res.status === 'ok', msg: res.status === 'ok' ? 'Order placed' : JSON.stringify(res) }
    await loadBalance(); await loadActiveTrades()
  } catch (e: unknown) {
    const err = e as { response?: { data?: { detail?: unknown } } }
    const detail = err.response?.data?.detail
    const msg = Array.isArray(detail)
      ? (detail as Array<{ loc?: string[]; msg?: string }>)
          .map(d => d.msg || JSON.stringify(d)).join('; ')
      : (typeof detail === 'string' ? detail : 'Order failed')
    orderResult.value = { ok: false, msg }
  } finally { orderLoading.value = false; setTimeout(() => { orderResult.value = null }, 4000) }
}

function openCloseModal(trade: ActiveTrade) {
  if (!trade.position) return
  closeTarget.value = { coin: trade.coin, size: trade.position.size, side: trade.side }
  closePercent.value = 100
  closeError.value = null
}

function calcCloseSize(fullSize: string, percent: number, coin: string): string {
  const inst = instruments.value.find(i => i.coin === coin)
  const dec = inst?.sz_decimals ?? 5
  const full = Math.abs(Number(fullSize))
  if (percent === 100) return full.toFixed(dec).replace(/\.?0+$/, '') || '0'
  // Round DOWN: Math.floor at sz_decimals precision
  const factor = Math.pow(10, dec)
  const raw = Math.floor(full * percent / 100 * factor) / factor
  return raw.toFixed(dec).replace(/\.?0+$/, '') || '0'
}

async function confirmClose() {
  if (!closeTarget.value) return
  closeLoading.value = true
  closeError.value = null
  try {
    await closePosition(closeTarget.value.coin, closePercent.value)
    closeTarget.value = null
    await loadBalance()
    await loadActiveTrades()
  } catch (e: unknown) {
    const err = e as { response?: { data?: { detail?: string } } }
    closeError.value = err.response?.data?.detail || 'Ошибка закрытия позиции'
  } finally {
    closeLoading.value = false
  }
}

async function handleCancel(oid: number, coin: string) {
  try {
    await cancelOrder(oid, coin)
    cancelledOids.value = [...cancelledOids.value, oid]
    await loadActiveTrades()
    cancelledOids.value = cancelledOids.value.filter(id => id !== oid)
  } catch { /* */ }
}

async function handleLeverage() {
  try { await setLeverage(selectedCoin.value, levInput.value); leverageVal.value = levInput.value; showLevModal.value = false } catch { /* */ }
}

/* ------------------------------------------------------------------ */
/* Watchers + lifecycle                                                */
/* ------------------------------------------------------------------ */

let tradesTimer: ReturnType<typeof setInterval> | null = null

watch(orderType, () => { tp.value = undefined; sl.value = undefined })
watch([selectedCoin, interval], () => { loadCandles(); updateChartLines() })
watch(activeTrades, updateChartLines)

onMounted(async () => {
  await loadInstruments()
  await Promise.all([loadBalance(), loadActiveTrades(), loadFeed()])
  loading.value = false
  await nextTick()
  initChart()
  await loadCandles()
  updateChartLines()
  balanceTimer = setInterval(() => { loadBalance(); loadActiveTrades() }, 10_000)
  feedTimer = setInterval(loadFeed, 30_000)
  tradesTimer = setInterval(loadActiveTrades, 15_000)
})

onUnmounted(() => {
  if (balanceTimer) clearInterval(balanceTimer)
  if (feedTimer) clearInterval(feedTimer)
  if (tradesTimer) clearInterval(tradesTimer)
  if (chart) { chart.remove(); chart = null }
})

/* Active trades computed views */
const positions = computed(() =>
  activeTrades.value
    .filter(t => t.position && t.coin === selectedCoin.value)
    .map(t => ({
      ...t.position!,
      trade_id: t.trade_id,
      side: t.side,
      tp_order: t.orders.find(o => o.order_type === 'tp') ?? null as OpenOrder | null,
      sl_order: t.orders.find(o => o.order_type === 'sl') ?? null as OpenOrder | null,
    }))
)

const allOrders = computed(() =>
  activeTrades.value
    .filter(t => t.coin === selectedCoin.value)
    .flatMap(t =>
      t.orders
        .filter(o => o.order_type !== 'tp' && o.order_type !== 'sl')
        .map(o => ({ ...o, trade_side: t.side }))
    )
)

// Coins that have at least one active position or order (for dot indicator)
const coinsWithActivity = computed(() =>
  new Set(activeTrades.value.map(t => t.coin))
)

// Trades for the currently selected coin only
const activeTradesForCoin = computed(() =>
  activeTrades.value.filter(t => t.coin === selectedCoin.value)
)

function openCloseByTradeId(tradeId: number) {
  const t = activeTrades.value.find(x => x.trade_id === tradeId)
  if (t) openCloseModal(t)
}

/* Edit TP/SL modal */
interface EditTpslTarget {
  coin: string
  tpsl_type: 'tp' | 'sl'
  oid: number | null
  size: number
  is_long: boolean
}
const editTpslTarget = ref<EditTpslTarget | null>(null)
const editTpslPrice = ref<number | undefined>(undefined)
const editTpslLoading = ref(false)
const editTpslError = ref<string | null>(null)

function openEditTpsl(pos: (typeof positions)['value'][number], type: 'tp' | 'sl') {
  const order = type === 'tp' ? pos.tp_order : pos.sl_order
  editTpslTarget.value = {
    coin: pos.coin,
    tpsl_type: type,
    oid: order?.oid ?? null,
    size: Math.abs(Number(pos.size)),
    is_long: pos.side === 'long',
  }
  editTpslPrice.value = order?.price ? Number(order.price) : undefined
  editTpslError.value = null
}

async function confirmEditTpsl() {
  if (!editTpslTarget.value || !editTpslPrice.value) return
  editTpslLoading.value = true
  editTpslError.value = null
  try {
    await setTpsl({
      coin: editTpslTarget.value.coin,
      tpsl_type: editTpslTarget.value.tpsl_type,
      price: editTpslPrice.value,
      size: editTpslTarget.value.size,
      is_long: editTpslTarget.value.is_long,
      cancel_oid: editTpslTarget.value.oid,
    })
    editTpslTarget.value = null
    await loadActiveTrades()
  } catch (e: any) {
    const d = e.response?.data?.detail
    editTpslError.value = Array.isArray(d) ? d.map((x: any) => x.msg).join('; ') : (d || 'Ошибка')
  } finally {
    editTpslLoading.value = false
  }
}

/* Helpers */
function dirColor(d: string) { return d.startsWith('Open') ? 'var(--neon)' : d.startsWith('Close') ? 'var(--red)' : 'var(--txt-1)' }
function fmtPnl(p: string | number | null | undefined) { if (p == null) return '—'; const n = Number(p); if (n === 0) return '—'; return (n > 0 ? '+' : '') + n.toFixed(2) }
function fmtFee(f: number | null | undefined) { if (f == null || f === 0) return '—'; return '$' + Number(f).toFixed(4) }
function pnlColor(p: string | number | null | undefined) { if (p == null) return 'var(--txt-3)'; const n = Number(p); return n > 0 ? 'var(--neon)' : n < 0 ? 'var(--red)' : 'var(--txt-3)' }
function orderTypeLabel(t: string | null | undefined): string {
  if (t === 'tp') return 'Take Profit'
  if (t === 'sl') return 'Stop Loss'
  if (t === 'limit') return 'Limit'
  if (t === 'market') return 'Market'
  if (t === 'cancelled') return 'Отменён'
  return '—'
}
function orderTypeColor(t: string | null | undefined): string {
  if (t === 'tp') return 'var(--neon)'
  if (t === 'sl') return 'var(--red)'
  if (t === 'limit') return '#7b8fa1'
  if (t === 'cancelled') return 'var(--txt-3)'
  return 'var(--txt-2)'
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
function fmtPrice(p: string | null | undefined): string {
  if (p == null || p === '') return '—'
  const n = Number(p)
  if (isNaN(n) || n === 0) return '—'
  if (n >= 10000) return n.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 1 })
  if (n >= 100) return n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  if (n >= 1) return n.toFixed(4)
  return n.toPrecision(5)
}
function posValue(size: string | null | undefined, markPx: string | null | undefined): string {
  const s = Math.abs(Number(size)); const m = Number(markPx)
  if (!s || !m) return '—'
  return (s * m).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}
function orderValue(sz: string | null | undefined, price: string | null | undefined): string {
  const s = Math.abs(Number(sz)); const p = Number(price)
  if (!s || !p) return '—'
  return (s * p).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}
function fmtOrderTime(ts: number | null | undefined): string {
  if (!ts) return '—'
  return new Date(ts).toLocaleTimeString('en-GB', { hour12: false }).slice(0, 5)
}
function fmtFunding(f: string | null | undefined): string {
  if (f == null) return '—'
  const n = Number(f); if (isNaN(n) || n === 0) return '—'
  return (n > 0 ? '+' : '') + '$' + Math.abs(n).toFixed(4)
}
function fundingColor(f: string | null | undefined): string {
  if (f == null) return 'var(--txt-3)'
  const n = Number(f); if (isNaN(n) || n === 0) return 'var(--txt-3)'
  return n > 0 ? 'var(--neon)' : 'var(--red)'
}
function triggerCondition(o: { order_type: string; side: string; price: string }): string {
  if (o.order_type === 'tp') return o.side === 'A' ? `Mark ≥ ${fmtPrice(o.price)}` : `Mark ≤ ${fmtPrice(o.price)}`
  if (o.order_type === 'sl') return o.side === 'A' ? `Mark ≤ ${fmtPrice(o.price)}` : `Mark ≥ ${fmtPrice(o.price)}`
  return '—'
}
</script>

<template>
  <div class="p-4" v-if="!loading">
    <!-- Top bar -->
    <div class="flex items-center justify-between gap-3 mb-5 flex-wrap">

      <!-- Coin selector pills -->
      <div class="flex items-center gap-1.5 flex-wrap">
        <button
          v-for="i in instruments"
          :key="i.coin"
          @click="selectedCoin = i.coin"
          class="relative px-3.5 py-2 rounded-lg font-mono font-bold text-xs transition-all"
          :style="selectedCoin === i.coin
            ? 'background:rgba(0,255,136,0.14);color:var(--neon);border:0.5px solid rgba(0,255,136,0.4)'
            : 'background:var(--bg-1);color:var(--txt-2);border:0.5px solid var(--border)'"
        >
          {{ i.coin }}
          <!-- dot: other coins that have active trades -->
          <span
            v-if="coinsWithActivity.has(i.coin) && selectedCoin !== i.coin"
            class="absolute top-1 right-1 w-1.5 h-1.5 rounded-full"
            style="background:var(--neon)"
          ></span>
        </button>
      </div>

      <!-- Balance cards -->
      <div v-if="balance" class="flex items-center gap-2 flex-wrap">
        <div class="flex items-center gap-2 px-3 py-2 rounded-lg" style="background:var(--bg-1);border:0.5px solid var(--border)">
          <span class="font-mono uppercase" style="font-size:9px;letter-spacing:0.16em;color:var(--txt-3)">Баланс</span>
          <span class="font-mono font-bold text-sm" style="color:var(--txt-1)">${{ Number(balance.account_value).toLocaleString() }}</span>
        </div>
        <div class="flex items-center gap-2 px-3 py-2 rounded-lg" style="background:var(--bg-1);border:0.5px solid var(--border)">
          <span class="font-mono uppercase" style="font-size:9px;letter-spacing:0.16em;color:var(--txt-3)">Маржа</span>
          <span class="font-mono font-bold text-sm" style="color:var(--txt-2)">${{ Number(balance.total_margin_used).toLocaleString() }}</span>
        </div>
        <div class="flex items-center gap-2 px-3 py-2 rounded-lg" style="background:rgba(0,255,136,0.06);border:0.5px solid rgba(0,255,136,0.2)">
          <span class="font-mono uppercase" style="font-size:9px;letter-spacing:0.16em;color:rgba(0,255,136,0.6)">Свободно</span>
          <span class="font-mono font-bold text-sm" style="color:var(--neon)">${{ Number(balance.withdrawable).toLocaleString() }}</span>
        </div>
      </div>

    </div>

    <!-- Chart + Order form -->
    <div class="flex flex-col md:flex-row gap-4">
      <!-- Chart -->
      <div class="flex-1 min-w-0">
        <div class="flex gap-1 mb-2">
          <button v-for="iv in ['1m','5m','15m','1h','4h','1d']" :key="iv" @click="interval=iv" class="px-2 py-1 text-xs rounded" :style="interval===iv?'background:var(--neon);color:var(--bg-0)':'background:var(--bg-2);color:var(--txt-2)'">{{ iv }}</button>
        </div>
        <div ref="chartRef" class="rounded-lg overflow-hidden" style="background: var(--bg-1); border: 0.5px solid var(--border)"></div>
      </div>

      <!-- Order form -->
      <div class="flex flex-col shrink-0 rounded-xl overflow-hidden" style="width:292px;background:var(--bg-1);border:0.5px solid var(--border)">

        <!-- LONG / SHORT header -->
        <div class="grid grid-cols-2" style="border-bottom:0.5px solid var(--border)">
          <button
            @click="side='buy'"
            class="py-4 flex flex-col items-center gap-1.5 transition-colors"
            :style="side==='buy'
              ? 'background:rgba(0,255,136,0.1);color:var(--neon)'
              : 'background:transparent;color:rgba(139,149,165,0.4)'"
          >
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="m5 19 14-14"/><path d="M8 5h11v11"/></svg>
            <span style="font-size:11px;font-weight:800;letter-spacing:0.18em">LONG</span>
          </button>
          <button
            @click="side='sell'"
            class="py-4 flex flex-col items-center gap-1.5 transition-colors"
            style="border-left:0.5px solid var(--border)"
            :style="side==='sell'
              ? 'background:rgba(255,71,87,0.1);color:var(--red)'
              : 'background:transparent;color:rgba(139,149,165,0.4)'"
          >
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="m5 5 14 14"/><path d="M19 8v11H8"/></svg>
            <span style="font-size:11px;font-weight:800;letter-spacing:0.18em">SHORT</span>
          </button>
        </div>

        <!-- Form body -->
        <div class="flex flex-col gap-3 p-4">

          <!-- Market / Limit pill tabs -->
          <div class="flex p-0.5 rounded-lg gap-0.5" style="background:var(--bg-0)">
            <button
              @click="orderType='market'"
              class="flex-1 py-2 rounded-md text-xs font-semibold transition-all"
              :style="orderType==='market'
                ? (side==='buy' ? 'background:rgba(0,255,136,0.18);color:var(--neon)' : 'background:rgba(255,71,87,0.18);color:var(--red)')
                : 'background:transparent;color:var(--txt-3)'"
            >Market</button>
            <button
              @click="orderType='limit'"
              class="flex-1 py-2 rounded-md text-xs font-semibold transition-all"
              :style="orderType==='limit'
                ? (side==='buy' ? 'background:rgba(0,255,136,0.18);color:var(--neon)' : 'background:rgba(255,71,87,0.18);color:var(--red)')
                : 'background:transparent;color:var(--txt-3)'"
            >Limit</button>
          </div>

          <!-- Size -->
          <div>
            <div class="flex items-center justify-between mb-1.5">
              <span style="font-size:10px;font-weight:700;letter-spacing:0.14em;color:var(--txt-3)">РАЗМЕР</span>
              <span class="font-mono font-semibold" style="font-size:10px;color:var(--txt-3)">{{ selectedCoin }}</span>
            </div>
            <div class="flex items-center rounded-lg" style="background:var(--bg-0);border:0.5px solid var(--border)">
              <input
                v-model.number="size"
                type="number" step="0.001" min="0"
                class="flex-1 py-2.5 pl-3 pr-2 font-mono font-semibold text-sm"
                style="background:transparent;color:var(--txt-1);outline:none;border:none;min-width:0"
              />
            </div>
          </div>

          <!-- Limit price / TP+SL slot — fixed height so the form never jumps -->
          <div style="min-height:62px">

          <div v-if="orderType==='limit'">
            <div class="flex items-center justify-between mb-1.5">
              <span style="font-size:10px;font-weight:700;letter-spacing:0.14em;color:var(--txt-3)">ЦЕНА ЛИМИТА</span>
              <span class="font-mono font-semibold" style="font-size:10px;color:var(--txt-3)">USDC</span>
            </div>
            <div class="flex items-center rounded-lg" style="background:var(--bg-0);border:0.5px solid var(--border)">
              <input
                v-model.number="price"
                type="number" step="any"
                class="flex-1 py-2.5 pl-3 pr-2 font-mono font-semibold text-sm"
                style="background:transparent;color:var(--txt-1);outline:none;border:none;min-width:0"
              />
            </div>
          </div>

          <!-- TP / SL (market only) -->
          <template v-if="orderType==='market' && !hasOpenPosition">
            <div class="grid grid-cols-2 gap-2">
              <div>
                <span class="block mb-1.5 font-bold" style="font-size:10px;letter-spacing:0.12em;color:var(--neon)">TAKE PROFIT</span>
                <div class="flex items-center rounded-lg" style="background:var(--bg-0);border:0.5px solid rgba(0,255,136,0.28)">
                  <input
                    v-model.number="tp"
                    type="number" step="any" min="0" placeholder="—"
                    class="flex-1 py-2.5 pl-3 pr-1 font-mono font-semibold text-sm"
                    style="background:transparent;color:var(--txt-1);outline:none;border:none;min-width:0"
                  />
                </div>
              </div>
              <div>
                <span class="block mb-1.5 font-bold" style="font-size:10px;letter-spacing:0.12em;color:var(--red)">STOP LOSS</span>
                <div class="flex items-center rounded-lg" style="background:var(--bg-0);border:0.5px solid rgba(255,71,87,0.28)">
                  <input
                    v-model.number="sl"
                    type="number" step="any" min="0" placeholder="—"
                    class="flex-1 py-2.5 pl-3 pr-1 font-mono font-semibold text-sm"
                    style="background:transparent;color:var(--txt-1);outline:none;border:none;min-width:0"
                  />
                </div>
              </div>
            </div>
          </template>

          </div><!-- end fixed-height slot -->

          <!-- Leverage row -->
          <div class="flex items-center justify-between px-3 py-2.5 rounded-lg" style="background:var(--bg-0);border:0.5px solid var(--border)">
            <div class="flex items-center gap-2">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--txt-3)"><line x1="18" y1="20" x2="18" y2="4"/><line x1="12" y1="20" x2="12" y2="10"/><line x1="6" y1="20" x2="6" y2="16"/></svg>
              <span style="font-size:11px;color:var(--txt-3)">Плечо</span>
              <span class="font-mono font-bold" style="font-size:16px;line-height:1" :style="side==='buy'?'color:var(--neon)':'color:var(--red)'">{{ leverageVal }}<span style="font-size:11px">×</span></span>
            </div>
            <button
              @click="levInput=leverageVal; showLevModal=true"
              class="px-2.5 py-1 rounded text-xs font-medium"
              style="background:var(--bg-2);color:var(--txt-2)"
            >Изменить</button>
          </div>

          <!-- Submit CTA -->
          <button
            @click="handleOrder"
            :disabled="orderLoading || !size"
            class="w-full py-4 rounded-xl font-bold text-sm tracking-widest transition-all"
            :style="side==='buy'
              ? (orderLoading||!size ? 'background:rgba(0,255,136,0.3);color:rgba(0,0,0,0.4);cursor:not-allowed' : 'background:var(--neon);color:var(--bg-0)')
              : (orderLoading||!size ? 'background:rgba(255,71,87,0.3);color:rgba(255,255,255,0.4);cursor:not-allowed' : 'background:var(--red);color:white')"
          >
            <span v-if="orderLoading">● ● ●</span>
            <span v-else>{{ side==='buy' ? '▲  LONG / BUY' : '▼  SHORT / SELL' }}</span>
          </button>

          <!-- Result feedback -->
          <div
            v-if="orderResult"
            class="px-3 py-2 rounded-lg text-xs text-center font-medium"
            :style="orderResult.ok
              ? 'background:rgba(0,255,136,0.1);color:var(--neon);border:0.5px solid rgba(0,255,136,0.35)'
              : 'background:rgba(255,71,87,0.1);color:var(--red);border:0.5px solid rgba(255,71,87,0.35)'"
          >{{ orderResult.msg }}</div>

        </div>
      </div>
    </div>

    <!-- Active trades -->
    <div class="mt-6">
      <div class="flex items-center gap-3 mb-4">
        <span class="font-mono font-bold uppercase" style="font-size:11px;letter-spacing:0.22em;color:var(--txt-3)">Активные трейды</span>
        <span
          class="font-mono font-bold px-2 py-0.5 rounded"
          style="font-size:11px;letter-spacing:0.1em;background:var(--bg-2);color:var(--txt-3)"
        >{{ activeTradesForCoin.length }}</span>
        <div class="flex-1 h-px" style="background:var(--border)"></div>
      </div>
      <div v-if="!activeTradesForCoin.length" class="flex flex-col items-center justify-center gap-2 py-10 rounded-xl" style="background:var(--bg-1);border:0.5px solid var(--border)">
        <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" style="color:var(--txt-3);opacity:0.4"><rect x="2" y="7" width="20" height="14" rx="2"/><path d="M16 7V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v2"/><line x1="12" y1="12" x2="12" y2="16"/><line x1="10" y1="14" x2="14" y2="14"/></svg>
        <span class="font-mono font-semibold uppercase" style="font-size:11px;letter-spacing:0.2em;color:var(--txt-3);opacity:0.5">Нет активных трейдов</span>
      </div>
      <div v-else>

        <!-- Positions table -->
        <div class="mb-1 text-xs font-medium" style="color: var(--txt-2)">Позиции</div>
        <div class="rounded-lg overflow-x-auto mb-4" style="background: var(--bg-1); border: 0.5px solid var(--border)">
          <table class="w-full text-xs" style="min-width: 980px">
            <thead>
              <tr style="background: var(--bg-2)">
                <th class="text-left px-3 py-2.5 font-normal" style="color: var(--txt-3)">COIN</th>
                <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">SIZE</th>
                <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">POS. VALUE</th>
                <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">ENTRY PRICE</th>
                <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">MARK PRICE</th>
                <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">PNL</th>
                <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">LIQ. PRICE</th>
                <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">MARGIN</th>
                <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">FUNDING</th>
                <th class="text-center px-3 py-2.5 font-normal" style="color: var(--txt-3)">TP / SL</th>
                <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">ДЕЙСТВИЯ</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="pos in positions" :key="pos.trade_id" style="border-top: 0.5px solid var(--border)">
                <td class="px-3 py-2.5">
                  <div class="flex items-center gap-1.5">
                    <span class="font-medium" style="color: var(--txt-1)">{{ pos.coin }}</span>
                    <span class="px-1 py-0.5 rounded" :style="pos.side === 'long' ? 'background:rgba(0,255,136,0.12);color:var(--neon)' : 'background:rgba(255,71,87,0.12);color:var(--red)'">{{ pos.side === 'long' ? 'LONG' : 'SHORT' }}</span>
                  </div>
                </td>
                <td class="px-3 py-2.5 text-right font-mono" style="color: var(--txt-1)">{{ Math.abs(Number(pos.size)) }}</td>
                <td class="px-3 py-2.5 text-right font-mono" style="color: var(--txt-2)">${{ pos.position_value ? Number(pos.position_value).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : '—' }}</td>
                <td class="px-3 py-2.5 text-right font-mono" style="color: var(--txt-2)">{{ fmtPrice(pos.entry_px) }}</td>
                <td class="px-3 py-2.5 text-right font-mono" style="color: var(--txt-1)">{{ fmtPrice(pos.mark_px) }}</td>
                <td class="px-3 py-2.5 text-right font-mono" :style="{ color: pnlColor(pos.unrealized_pnl) }">{{ fmtPnl(pos.unrealized_pnl) }}</td>
                <td class="px-3 py-2.5 text-right font-mono" style="color: var(--txt-3)">{{ fmtPrice(pos.liq_px) }}</td>
                <td class="px-3 py-2.5 text-right font-mono" style="color: var(--txt-2)">${{ pos.margin_used ? Number(pos.margin_used).toFixed(2) : '—' }}</td>
                <td class="px-3 py-2.5 text-right font-mono" :style="{ color: fundingColor(pos.cum_funding) }">{{ fmtFunding(pos.cum_funding) }}</td>
                <td class="px-3 py-2.5">
                  <div class="flex flex-col items-center gap-1.5" style="font-size: 11px; min-width: 160px">
                    <div class="flex flex-col gap-2">
                        <!-- TP row -->
                      <div class="flex items-center gap-1">
                        <span class="font-mono" style="color:var(--txt-3);min-width:16px">TP</span>
                        <span v-if="pos.tp_order" class="font-mono" style="color:var(--neon)">{{ fmtPrice(pos.tp_order.price) }}</span>
                        <span v-else class="flex-1" style="color:var(--txt-3)">—</span>
                        <button @click.stop="openEditTpsl(pos, 'tp')" class="px-1.5 py-0.5 rounded" style="background:var(--bg-2);color:var(--txt-2)">{{ pos.tp_order ? 'Изменить' : 'Установить' }}</button>
                        <button v-if="pos.tp_order" @click.stop="handleCancel(pos.tp_order.oid, pos.tp_order.coin)" class="px-1.5 py-0.5 rounded" style="background:var(--red-bg);color:var(--red)">✕</button>
                      </div>
                      <!-- SL row -->
                      <div class="flex items-center gap-1">
                        <span class="font-mono" style="color:var(--txt-3);min-width:16px">SL</span>
                        <span v-if="pos.sl_order" class="font-mono" style="color:var(--red)">{{ fmtPrice(pos.sl_order.price) }}</span>
                        <span v-else class="flex-1" style="color:var(--txt-3)">—</span>
                        <button @click.stop="openEditTpsl(pos, 'sl')" class="px-1.5 py-0.5 rounded" style="background:var(--bg-2);color:var(--txt-2)">{{ pos.sl_order ? 'Изменить' : 'Установить' }}</button>
                        <button v-if="pos.sl_order" @click.stop="handleCancel(pos.sl_order.oid, pos.sl_order.coin)" class="px-1.5 py-0.5 rounded" style="background:var(--red-bg);color:var(--red)">✕</button>
                      </div>
                    </div>
                  </div>
                </td>
                <td class="px-3 py-2.5 text-right">
                  <button @click="openCloseByTradeId(pos.trade_id)" class="px-2.5 py-1 rounded" style="background: var(--red-bg); color: var(--red)">Закрыть</button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- Orders table -->
        <template v-if="allOrders.length">
          <div class="mb-1 text-xs font-medium" style="color: var(--txt-2)">Ордера</div>
          <div class="rounded-lg overflow-x-auto" style="background: var(--bg-1); border: 0.5px solid var(--border)">
            <table class="w-full text-xs" style="min-width: 920px">
              <thead>
                <tr style="background: var(--bg-2)">
                  <th class="text-left px-3 py-2.5 font-normal" style="color: var(--txt-3)">TIME</th>
                  <th class="text-left px-3 py-2.5 font-normal" style="color: var(--txt-3)">TYPE</th>
                  <th class="text-left px-3 py-2.5 font-normal" style="color: var(--txt-3)">COIN</th>
                  <th class="text-left px-3 py-2.5 font-normal" style="color: var(--txt-3)">DIRECTION</th>
                  <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">SIZE</th>
                  <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">ORIG. SIZE</th>
                  <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">ORDER VALUE</th>
                  <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">PRICE</th>
                  <th class="text-right px-3 py-2.5 font-normal" style="color: var(--txt-3)">ДЕЙСТВИЯ</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="o in allOrders" :key="o.oid" style="border-top: 0.5px solid var(--border)">
                  <td class="px-3 py-2.5 font-mono" style="color: var(--txt-3)">{{ fmtOrderTime(o.timestamp) }}</td>
                  <td class="px-3 py-2.5">
                    <span class="px-1.5 py-0.5 rounded" style="border-width: 1px; border-style: solid" :style="orderTypeBadgeStyle(o.order_type)">{{ orderTypeLabel(o.order_type) }}</span>
                  </td>
                  <td class="px-3 py-2.5 font-medium" style="color: var(--txt-1)">{{ o.coin }}</td>
                  <td class="px-3 py-2.5">
                    <span class="px-1.5 py-0.5 rounded" :style="o.side === 'B' ? 'color:var(--neon);background:rgba(0,255,136,0.08)' : 'color:var(--red);background:rgba(255,71,87,0.08)'">{{ o.side === 'B' ? 'BUY' : 'SELL' }}</span>
                  </td>
                  <td class="px-3 py-2.5 text-right font-mono" style="color: var(--txt-1)">{{ o.sz }}</td>
                  <td class="px-3 py-2.5 text-right font-mono" style="color: var(--txt-3)">{{ o.orig_sz ?? '—' }}</td>
                  <td class="px-3 py-2.5 text-right font-mono" style="color: var(--txt-2)">${{ orderValue(o.sz, o.price) }}</td>
                  <td class="px-3 py-2.5 text-right font-mono" style="color: var(--txt-2)">{{ fmtPrice(o.price) }}</td>
                  <td class="px-3 py-2.5 text-right">
                    <span v-if="cancelledOids.includes(o.oid)" class="font-mono" style="font-size: 10px; letter-spacing: 0.12em; color: var(--neon)">ОТМЕНЁН</span>
                    <button v-else @click="handleCancel(o.oid, o.coin)" class="px-2.5 py-1 rounded" style="background: var(--red-bg); color: var(--red)">Отменить</button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>

      </div>
    </div>

    <!-- Recent trades -->
    <div class="mt-6 rounded-lg overflow-hidden" style="background: var(--bg-1); border: 0.5px solid var(--border)">
      <!-- Header -->
      <div class="flex items-center justify-between px-5 py-3.5" style="border-bottom: 0.5px solid var(--border)">
        <div class="flex items-center gap-3">
          <span class="font-mono uppercase" style="font-size: 14px; letter-spacing: 0.22em; color: var(--txt-3)">Сигналы трейдера</span>
          <span class="inline-block h-1 w-1 rounded-full" style="background: var(--border)"></span>
          <span class="font-mono uppercase text-sm font-medium" style="color: var(--txt-1)">Последние сделки</span>
        </div>
        <button @click="openAllTrades" class="font-mono transition-colors" style="font-size: 14px; color: var(--neon)">
          ПРОСМОТРЕТЬ ВСЕ →
        </button>
      </div>

      <!-- Empty state -->
      <div v-if="!feed.length" class="px-5 py-6 font-mono text-xs" style="color: var(--txt-3)">Пока нет сделок</div>

      <!-- Table -->
      <div v-else class="overflow-x-auto">
        <table class="w-full">
          <thead>
            <tr class="font-mono uppercase" style="font-size: 12px; letter-spacing: 0.18em; color: rgba(139,149,165,0.7)">
              <th class="text-left font-normal px-5 py-3">Время</th>
              <th class="text-left font-normal py-3">Монета</th>
              <th class="text-left font-normal py-3">Сторона</th>
              <th class="text-left font-normal py-3 hidden sm:table-cell">Действие</th>
              <th class="text-left font-normal py-3 hidden md:table-cell">Тип</th>
              <th class="text-right font-normal py-3">Вход</th>
              <th class="text-right font-normal py-3 hidden lg:table-cell">Объём</th>
              <th class="text-right font-normal py-3">PnL</th>
              <th class="text-right font-normal px-5 py-3 hidden md:table-cell">Fee</th>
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
                {{ item.created_at ? new Date(item.created_at).toLocaleTimeString('en-GB',{hour12:false}).slice(0,5) : '' }}
              </td>
              <td class="py-3 font-medium" style="color: var(--txt-1)">{{ item.coin }}</td>
              <td class="py-3">
                <span
                  v-if="feedSide(item.direction)"
                  class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded"
                  style="font-size: 10px; letter-spacing: 0.1em; border-width: 1px; border-style: solid"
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
              <td class="py-3 hidden sm:table-cell">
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
              <td class="py-3 hidden md:table-cell">
                <span class="inline-flex items-center gap-1.5">
                  <span
                    class="px-1.5 py-0.5 rounded"
                    style="font-size:10px;letter-spacing:0.07em;border-width:1px;border-style:solid"
                    :style="orderTypeBadgeStyle(item.order_type)"
                  >{{ item.order_type === 'cancelled' ? 'Limit' : orderTypeLabel(item.order_type) }}</span>
                  <span
                    v-if="item.order_type === 'cancelled'"
                    class="px-1.5 py-0.5 rounded"
                    style="font-size:10px;letter-spacing:0.12em;color:var(--neon);border:1px solid rgba(0,255,136,0.4);background:rgba(0,255,136,0.08)"
                  >CANCELLED</span>
                </span>
              </td>
              <td class="py-3 text-right tabular-nums" style="color: var(--txt-2)">${{ Number(item.price).toLocaleString() }}</td>
              <td class="py-3 text-right tabular-nums hidden lg:table-cell" style="color: var(--txt-2)">{{ item.size }}</td>
              <td class="py-3 text-right tabular-nums font-medium" :style="{ color: pnlColor(item.master_pnl) }">
                {{ fmtPnl(item.master_pnl) }}
              </td>
              <td class="px-5 py-3 text-right tabular-nums hidden md:table-cell" style="color: var(--txt-2)">
                {{ fmtFee(item.master_fee) }}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- Edit TP/SL modal -->
    <Teleport to="body">
      <div v-if="editTpslTarget" class="fixed inset-0 z-50 flex items-center justify-center" style="background: rgba(0,0,0,0.6)" @click.self="editTpslTarget=null">
        <div class="w-72 p-5 rounded-lg" style="background: var(--bg-1); border: 0.5px solid var(--border)" @click.stop>
          <div class="flex items-center gap-2 mb-4">
            <span class="font-semibold text-sm" style="color: var(--txt-1)">
              {{ editTpslTarget.oid ? 'Изменить' : 'Установить' }}
              {{ editTpslTarget.tpsl_type === 'tp' ? 'Take Profit' : 'Stop Loss' }}
            </span>
            <span class="text-xs px-1.5 py-0.5 rounded font-medium"
              :style="editTpslTarget.tpsl_type === 'tp'
                ? 'background:rgba(0,255,136,0.12);color:var(--neon)'
                : 'background:rgba(255,71,87,0.12);color:var(--red)'"
            >{{ editTpslTarget.coin }} {{ editTpslTarget.is_long ? 'LONG' : 'SHORT' }}</span>
          </div>

          <label class="text-xs mb-1 block" style="color: var(--txt-2)">
            Цена триггера ({{ editTpslTarget.tpsl_type === 'tp' ? 'Take Profit' : 'Stop Loss' }})
          </label>
          <input
            v-model.number="editTpslPrice"
            type="number"
            step="any"
            min="0"
            class="w-full mb-4"
            :placeholder="editTpslTarget.tpsl_type === 'tp' ? 'Цена TP' : 'Цена SL'"
            autofocus
          />

          <p v-if="editTpslError" class="mb-3 px-3 py-2 rounded text-xs" style="background:rgba(255,71,87,0.12);color:var(--red)">{{ editTpslError }}</p>

          <div class="flex gap-2">
            <button @click="editTpslTarget=null" class="flex-1 py-2 text-xs rounded" style="background:var(--bg-2);color:var(--txt-2)">Отмена</button>
            <button
              @click="confirmEditTpsl"
              :disabled="editTpslLoading || !editTpslPrice"
              class="flex-1 py-2 text-xs font-medium rounded"
              :style="editTpslTarget.tpsl_type === 'tp'
                ? 'background:var(--neon);color:var(--bg-0)'
                : 'background:var(--red);color:white'"
            >{{ editTpslLoading ? '...' : (editTpslTarget.oid ? 'Сохранить' : 'Установить') }}</button>
          </div>
        </div>
      </div>
    </Teleport>

    <!-- Leverage modal -->
    <Teleport to="body">
      <div v-if="showLevModal" class="fixed inset-0 z-50 flex items-center justify-center" style="background: rgba(0,0,0,0.6)" @click.self="showLevModal=false">
        <div class="w-64 p-5 rounded-lg" style="background: var(--bg-1); border: 0.5px solid var(--border)" @click.stop>
          <div class="text-sm font-semibold mb-3" style="color: var(--txt-1)">Установить плечо — {{ selectedCoin }}</div>
          <input v-model.number="levInput" type="number" min="1" max="100" class="w-full mb-3" />
          <button @click="handleLeverage" class="w-full py-2 text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">Применить {{ levInput }}x</button>
        </div>
      </div>
    </Teleport>

    <!-- Partial close modal -->
    <Teleport to="body">
      <div v-if="closeTarget" class="fixed inset-0 z-50 flex items-center justify-center" style="background: rgba(0,0,0,0.6)" @click.self="closeTarget=null">
        <div class="w-72 p-5 rounded-lg" style="background: var(--bg-1); border: 0.5px solid var(--border)" @click.stop>
          <!-- Header -->
          <div class="flex items-center gap-2 mb-4">
            <span class="font-semibold text-sm" style="color: var(--txt-1)">Закрыть позицию</span>
            <span class="text-xs font-medium px-1.5 py-0.5 rounded"
              :style="closeTarget.side === 'long'
                ? 'background:rgba(0,255,136,0.12);color:var(--neon)'
                : 'background:rgba(255,71,87,0.12);color:var(--red)'"
            >{{ closeTarget.coin }} {{ closeTarget.side === 'long' ? 'LONG' : 'SHORT' }}</span>
          </div>

          <!-- Percent selector -->
          <div class="grid grid-cols-4 gap-1 mb-4">
            <button
              v-for="p in [25, 50, 75, 100]"
              :key="p"
              @click="closePercent = p as 25|50|75|100"
              class="py-2 text-xs font-medium rounded"
              :style="closePercent === p
                ? 'background:var(--red);color:white'
                : 'background:var(--bg-2);color:var(--txt-2)'"
            >{{ p }}%</button>
          </div>

          <!-- Info -->
          <div class="mb-4 px-3 py-2 rounded text-xs" style="background:var(--bg-2)">
            <div class="flex justify-between mb-1">
              <span style="color:var(--txt-3)">Всего</span>
              <span class="font-mono" style="color:var(--txt-1)">{{ calcCloseSize(closeTarget.size, 100, closeTarget.coin) }} {{ closeTarget.coin }}</span>
            </div>
            <div class="flex justify-between">
              <span style="color:var(--txt-3)">Будет закрыто</span>
              <span class="font-mono font-semibold" style="color:var(--red)">{{ calcCloseSize(closeTarget.size, closePercent, closeTarget.coin) }} {{ closeTarget.coin }}</span>
            </div>
          </div>

          <!-- Error -->
          <p v-if="closeError" class="mb-3 px-3 py-2 rounded text-xs" style="background:rgba(255,71,87,0.12);color:var(--red)">{{ closeError }}</p>

          <!-- Actions -->
          <div class="flex gap-2">
            <button @click="closeTarget=null" class="flex-1 py-2 text-xs rounded" style="background:var(--bg-2);color:var(--txt-2)">Отмена</button>
            <button @click="confirmClose" :disabled="closeLoading" class="flex-1 py-2 text-xs font-medium rounded" style="background:var(--red);color:white">
              {{ closeLoading ? '...' : `Закрыть ${closePercent}%` }}
            </button>
          </div>
        </div>
      </div>
    </Teleport>
  </div>
  <p v-else class="p-6 text-sm" style="color: var(--txt-2)">Загрузка...</p>

  <!-- All Trades Modal -->
  <Teleport to="body">
    <div v-if="showAllTrades" class="fixed inset-0 z-50 flex flex-col" style="background: rgba(0,0,0,0.75)" @click.self="showAllTrades=false">
      <div class="flex flex-col mx-auto my-8 rounded-lg overflow-hidden" style="width: min(1100px, 96vw); max-height: calc(100vh - 4rem); background: var(--bg-0); border: 0.5px solid var(--border)" @click.stop>

        <!-- Header -->
        <div class="flex items-center justify-between px-5 py-4 shrink-0" style="background: var(--bg-1); border-bottom: 0.5px solid var(--border)">
          <div class="flex items-center gap-4">
            <span class="font-mono uppercase font-medium" style="letter-spacing: 0.2em; color: var(--txt-1)">История трейдов</span>
            <span v-if="allFeedTotal" class="text-xs px-2 py-0.5 rounded font-mono" style="background: var(--bg-2); color: var(--txt-3)">{{ allFeedTotal }} total</span>
          </div>
          <div class="flex items-center gap-3">
            <div class="flex items-center gap-2">
              <input
                v-model="allFeedCoin"
                @keyup.enter="loadAllFeed(1)"
                type="text"
                placeholder="Фильтр по монете"
                class="text-xs py-1.5 px-3 rounded"
                style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border); width: 160px"
              />
              <button @click="loadAllFeed(1)" class="px-3 py-1.5 rounded text-xs" style="background: var(--neon); color: var(--bg-0)">Применить</button>
            </div>
            <button @click="showAllTrades=false" class="w-7 h-7 flex items-center justify-center rounded" style="background: var(--bg-2); color: var(--txt-2)">✕</button>
          </div>
        </div>

        <!-- Table -->
        <div class="overflow-auto flex-1">
          <div v-if="allFeedLoading" class="flex items-center justify-center py-16 text-sm" style="color: var(--txt-3)">Загрузка...</div>
          <div v-else-if="!allFeedItems.length" class="flex items-center justify-center py-16 text-sm" style="color: var(--txt-3)">Нет данных</div>
          <table v-else class="w-full text-xs" style="min-width: 860px">
            <thead class="sticky top-0" style="background: var(--bg-1)">
              <tr>
                <th class="text-left px-4 py-3 font-normal" style="color: var(--txt-3)">ВРЕМЯ</th>
                <th class="text-left px-4 py-3 font-normal" style="color: var(--txt-3)">МОНЕТА</th>
                <th class="text-left px-4 py-3 font-normal" style="color: var(--txt-3)">СТОРОНА</th>
                <th class="text-left px-4 py-3 font-normal" style="color: var(--txt-3)">ДЕЙСТВИЕ</th>
                <th class="text-left px-4 py-3 font-normal" style="color: var(--txt-3)">ТИП</th>
                <th class="text-right px-4 py-3 font-normal" style="color: var(--txt-3)">РАЗМЕР</th>
                <th class="text-right px-4 py-3 font-normal" style="color: var(--txt-3)">ЦЕНА</th>
                <th class="text-right px-4 py-3 font-normal" style="color: var(--txt-3)">PNL</th>
                <th class="text-right px-4 py-3 font-normal" style="color: var(--txt-3)">FEE</th>
              </tr>
            </thead>
            <tbody class="font-mono">
              <tr
                v-for="item in allFeedItems"
                :key="item.id"
                class="all-feed-row"
                style="border-top: 0.5px solid var(--border)"
              >
                <td class="px-4 py-3 tabular-nums" style="color: var(--txt-3)">
                  {{ item.created_at ? new Date(item.created_at).toLocaleString('ru-RU', { day:'2-digit', month:'2-digit', hour:'2-digit', minute:'2-digit' }) : '—' }}
                </td>
                <td class="px-4 py-3 font-medium" style="color: var(--txt-1)">{{ item.coin }}</td>
                <td class="px-4 py-3">
                  <span
                    v-if="feedSide(item.direction)"
                    class="inline-flex items-center gap-1 px-1.5 py-0.5 rounded"
                    style="font-size: 10px; letter-spacing: 0.1em; border-width: 1px; border-style: solid"
                    :style="feedSide(item.direction) === 'LONG'
                      ? 'color:var(--neon);border-color:rgba(0,255,136,0.3);background:rgba(0,255,136,0.05)'
                      : 'color:var(--red);border-color:rgba(255,71,87,0.3);background:rgba(255,71,87,0.05)'"
                  >{{ feedSide(item.direction) }}</span>
                  <span v-else style="color:var(--txt-3)">—</span>
                </td>
                <td class="px-4 py-3">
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
                <td class="px-4 py-3">
                  <span
                    class="px-1.5 py-0.5 rounded"
                    style="font-size:10px;letter-spacing:0.07em;border-width:1px;border-style:solid"
                    :style="orderTypeBadgeStyle(item.order_type)"
                  >{{ item.order_type === 'cancelled' ? 'Limit' : orderTypeLabel(item.order_type) }}</span>
                </td>
                <td class="px-4 py-3 text-right tabular-nums" style="color: var(--txt-2)">{{ item.size }}</td>
                <td class="px-4 py-3 text-right tabular-nums" style="color: var(--txt-2)">${{ Number(item.price).toLocaleString() }}</td>
                <td class="px-4 py-3 text-right tabular-nums font-medium" :style="{ color: pnlColor(item.master_pnl) }">{{ fmtPnl(item.master_pnl) }}</td>
                <td class="px-4 py-3 text-right tabular-nums" style="color: var(--txt-2)">{{ fmtFee(item.master_fee) }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <!-- Pagination -->
        <div v-if="allFeedTotalPages() > 1" class="flex items-center justify-between px-5 py-3 shrink-0" style="border-top: 0.5px solid var(--border); background: var(--bg-1)">
          <span class="text-xs" style="color: var(--txt-3)">
            Стр. {{ allFeedPage }} из {{ allFeedTotalPages() }} · {{ allFeedTotal }} записей
          </span>
          <div class="flex gap-1">
            <button
              @click="loadAllFeed(allFeedPage - 1)"
              :disabled="allFeedPage <= 1 || allFeedLoading"
              class="px-3 py-1.5 rounded text-xs"
              style="background: var(--bg-2); color: var(--txt-2)"
            >← Назад</button>
            <button
              v-for="p in allFeedTotalPages()"
              v-if="allFeedTotalPages() <= 10"
              :key="p"
              @click="loadAllFeed(p)"
              class="px-3 py-1.5 rounded text-xs"
              :style="p === allFeedPage ? 'background:var(--neon);color:var(--bg-0)' : 'background:var(--bg-2);color:var(--txt-2)'"
            >{{ p }}</button>
            <button
              @click="loadAllFeed(allFeedPage + 1)"
              :disabled="allFeedPage >= allFeedTotalPages() || allFeedLoading"
              class="px-3 py-1.5 rounded text-xs"
              style="background: var(--bg-2); color: var(--txt-2)"
            >Вперёд →</button>
          </div>
        </div>

      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.feed-row {
  transition: background 0.15s;
}
.feed-row:hover {
  background: rgba(30, 42, 58, 0.5);
}
</style>
