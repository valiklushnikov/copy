<script setup lang="ts">
import { ref, onMounted, onUnmounted } from 'vue'
import { useRouter } from 'vue-router'
import { getMonitor } from '../../api/terminals'

const router = useRouter()

interface ErrorRow {
  terminal_id: number
  box_id: number
  box_name: string
  master_id: number
  master_name: string
  wallet_address: string
  platform: string
  status: string
  error_count: number
  last_error: string | null
  last_error_at: string | null
}

interface DesyncRow {
  id: number
  terminal_id: number
  box_id: number
  box_name: string
  master_id: number
  wallet_address: string
  platform: string
  desync_type: string
  coin: string | null
  position_side: string | null
  detail: Record<string, any> | null
  detected_at: string | null
}

interface BlockedTerminal {
  terminal_id: number
  box_id: number | null
  box_name: string
  wallet_address: string
}

interface BlockedCommandRow {
  master_id: number
  master_name: string
  coin: string
  position_side: string
  command_type: string
  blocked_terminals: BlockedTerminal[]
  blocked_at: string
}

const errors = ref<ErrorRow[]>([])
const desyncs = ref<DesyncRow[]>([])
const blockedCommands = ref<BlockedCommandRow[]>([])
const loading = ref(true)
const loadError = ref('')
const lastUpdated = ref<Date | null>(null)
const now = ref(Date.now())
let clockTimer: ReturnType<typeof setInterval> | null = null
let timer: ReturnType<typeof setInterval> | null = null

const modalError = ref<ErrorRow | null>(null)
const modalDesync = ref<DesyncRow | null>(null)

function openError(row: ErrorRow) { modalError.value = row }
function openDesync(row: DesyncRow) { modalDesync.value = row }
function closeModal() { modalError.value = null; modalDesync.value = null }
function onKeydown(e: KeyboardEvent) { if (e.key === 'Escape') closeModal() }

async function load() {
  try {
    const data = await getMonitor()
    errors.value = data.errors || []
    desyncs.value = data.desyncs || []
    blockedCommands.value = data.blocked_commands || []
    loadError.value = ''
    lastUpdated.value = new Date()
  } catch (e: any) {
    loadError.value = e.message || 'Ошибка загрузки'
  } finally {
    loading.value = false
  }
}

const DESYNC_LABELS: Record<string, string> = {
  missing_position: 'Нет позиции',
  unexpected_position: 'Лишняя позиция',
  size_mismatch: 'Несоответствие размера',
  missing_stops: 'Нет стопов',
  missing_order: 'Нет ордера',
}
const REASON_LABELS: Record<string, string> = {
  timeout_cancel: 'Таймаут',
  external_cancel: 'Внешняя отмена',
  removed: 'Удалён',
}

function desyncLabel(t: string) { return DESYNC_LABELS[t] ?? t }
function reasonLabel(r: string) { return REASON_LABELS[r] ?? r }

function desyncStyle(t: string) {
  if (t === 'missing_position' || t === 'unexpected_position') return 'background: rgba(239,68,68,0.12); color: var(--red)'
  if (t === 'size_mismatch') return 'background: rgba(245,158,11,0.12); color: #f59e0b'
  return 'background: var(--bg-3); color: var(--txt-2)'
}
function platformStyle(p: string) {
  if (p === 'hyperliquid') return 'background: rgba(0,230,118,0.08); color: var(--neon)'
  if (p === 'asterdex') return 'background: rgba(168,85,247,0.12); color: #a855f7'
  return 'background: var(--bg-3); color: var(--txt-3)'
}
function platformLabel(p: string) {
  if (p === 'hyperliquid') return 'HL'
  if (p === 'asterdex') return 'ADX'
  return p
}
function shortAddr(a: string) { return a && a.length > 10 ? a.slice(0, 6) + '...' + a.slice(-3) : a || '—' }
function ago(iso: string | null) {
  if (!iso) return '—'
  const d = Math.floor((now.value - new Date(iso).getTime()) / 1000 + 1)
  if (d < 60) return `${d} сек назад`
  if (d < 3600) return `${Math.floor(d / 60)} мин назад`
  if (d < 86400) return `${Math.floor(d / 3600)} ч назад`
  return `${Math.floor(d / 86400)} д назад`
}
function sideLabel(s: string | null) {
  if (s === 'long') return 'Long'
  if (s === 'short') return 'Short'
  return '—'
}
function sideStyle(s: string | null) {
  if (s === 'long') return 'color: var(--neon)'
  if (s === 'short') return 'color: var(--red)'
  return 'color: var(--txt-3)'
}

function stopStyle(type: string) {
  const tpsl = type.toLowerCase()
  if (tpsl === 'tp') return 'background: rgba(0,255,136,0.12); color: #00ff88'
  if (tpsl === 'sl') return 'background: rgba(239,68,68,0.12); color: var(--red)'
  return 'background: var(--bg-3); color: var(--txt-3)'
}

function parseError(s: string | null): { label: string; message: string } {
  if (!s) return { label: '—', message: '' }
  const m = s.match(/^([\w_]+):\s*([\s\S]*)$/)
  if (m) return { label: m[1], message: m[2].trim() }
  return { label: 'error', message: s }
}

function commandTypeLabel(t: string) {
  if (t === 'fill') return 'Маркет'
  if (t === 'order') return 'Лимит/Триггер'
  return t
}
function commandTypeStyle(t: string) {
  if (t === 'fill') return 'background: rgba(0,230,118,0.08); color: var(--neon)'
  return 'background: rgba(245,158,11,0.12); color: #f59e0b'
}

function desyncSummary(row: DesyncRow): string {
  const d = row.detail
  if (!d) return '—'
  const t = row.desync_type
  if (t === 'size_mismatch' && d.drift_pct !== undefined) return `Дрейф ${d.drift_pct}%`
  if (t === 'missing_position') return `мастер ${d.master_size ?? '?'} / терм. 0`
  if (t === 'unexpected_position') return `терм. ${d.follower_size ?? '?'} / мастер 0`
  if (t === 'missing_stops' && Array.isArray(d.missing_types)) return d.missing_types.join(', ')
  if (t === 'missing_order') return reasonLabel(d.reason ?? '')
  return '—'
}

onMounted(() => {
  load()
  timer = setInterval(load, 30000)
  clockTimer = setInterval(() => { now.value = Date.now() }, 1000)
  window.addEventListener('keydown', onKeydown)
})
onUnmounted(() => {
  if (timer) clearInterval(timer)
  if (clockTimer) clearInterval(clockTimer)
  window.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-lg font-medium" style="color: var(--txt-1)">Монитор</h1>
        <p class="text-sm mt-1" style="color: var(--txt-3)">Ошибки и рассинхроны терминалов · обновление каждые 30 сек</p>
      </div>
      <div class="flex items-center gap-3">
        <span v-if="lastUpdated" class="text-xs" style="color: var(--txt-3)">{{ ago(lastUpdated.toISOString()) }}</span>
        <button @click="load" class="px-3 py-1.5 rounded text-xs" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Обновить</button>
      </div>
    </div>

    <p v-if="loading" class="text-sm" style="color: var(--txt-2)">Загрузка...</p>
    <p v-else-if="loadError" class="text-sm" style="color: var(--red)">{{ loadError }}</p>

    <template v-else>
      <!-- Errors section -->
      <div class="mb-8">
        <div class="flex items-center gap-2 mb-3">
          <h2 class="text-sm font-medium" style="color: var(--txt-1)">Ошибки терминалов</h2>
          <span v-if="errors.length" class="text-xs px-2 py-0.5 rounded" style="background: var(--red-bg); color: var(--red)">{{ errors.length }}</span>
        </div>
        <div v-if="!errors.length" class="rounded-lg px-6 py-8 text-center text-sm" style="background: var(--bg-1); border: 0.5px solid var(--border); color: var(--txt-3)">Ошибок нет</div>
        <div v-else class="rounded-lg overflow-x-auto" style="background: var(--bg-1); border: 0.5px solid var(--border)">
          <table class="w-full text-sm" style="min-width: 780px">
            <thead>
              <tr style="background: var(--bg-2)">
                <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ТЕРМИНАЛ</th>
                <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">КОРОБКА</th>
                <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">МАСТЕР</th>
                <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">КОШЕЛЁК</th>
                <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ПЛАТФОРМА</th>
                <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ОШИБОК</th>
                <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ПОСЛЕДНЯЯ ОШИБКА</th>
                <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">КОГДА</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in errors" :key="row.terminal_id"
                class="monitor-row"
                style="border-top: 0.5px solid var(--border); cursor: pointer"
                @click="router.push(`/terminals/${row.terminal_id}/history`)"
              >
                <td class="px-4 py-3 font-mono text-xs" style="color: var(--red)">#{{ row.terminal_id }}</td>
                <td class="px-4 py-3 text-xs" style="color: var(--txt-1)">#{{ row.box_id }} <span style="color: var(--txt-3)">{{ row.box_name }}</span></td>
                <td class="px-4 py-3 text-xs" style="color: var(--txt-2)">#{{ row.master_id }} {{ row.master_name }}</td>
                <td class="px-4 py-3 font-mono text-xs" style="color: var(--txt-3)">{{ shortAddr(row.wallet_address) }}</td>
                <td class="px-4 py-3 text-center"><span class="badge" :style="platformStyle(row.platform)">{{ platformLabel(row.platform) }}</span></td>
                <td class="px-4 py-3 text-right font-mono text-xs" style="color: var(--red)">{{ row.error_count }}</td>
                <td class="px-4 py-3 text-xs" style="max-width: 260px">
                  <div class="flex items-center justify-center gap-2">
<!--                    <span class="font-mono truncate" style="color: var(&#45;&#45;txt-3); max-width: 160px">{{ parseError(row.last_error).label }}</span>-->
                    <button
                      v-if="row.last_error"
                      class="detail-btn flex-shrink-0"
                      @click.stop="openError(row)"
                    >Детальнее</button>
                  </div>
                </td>
                <td class="px-4 py-3 text-right text-xs whitespace-nowrap" style="color: var(--txt-3)">{{ ago(row.last_error_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Blocked commands section -->
      <div class="mb-8">
        <div class="flex items-center gap-2 mb-3">
          <h2 class="text-sm font-medium" style="color: var(--txt-1)">Пропущенные команды</h2>
          <span v-if="blockedCommands.length" class="text-xs px-2 py-0.5 rounded" style="background: rgba(168,85,247,0.12); color: #a855f7">{{ blockedCommands.length }}</span>
        </div>
        <div v-if="!blockedCommands.length" class="rounded-lg px-6 py-8 text-center text-sm" style="background: var(--bg-1); border: 0.5px solid var(--border); color: var(--txt-3)">Пропущенных команд нет</div>
        <div v-else class="rounded-lg overflow-x-auto" style="background: var(--bg-1); border: 0.5px solid var(--border)">
          <table class="w-full text-sm" style="min-width: 860px">
            <thead>
              <tr style="background: var(--bg-2)">
                <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">КОГДА</th>
                <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">МАСТЕР</th>
                <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">МОНЕТА / СТОРОНА</th>
                <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ТИП</th>
                <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ЗАБЛОКИРОВАННЫЕ ТЕРМИНАЛЫ</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="(row, i) in blockedCommands" :key="i"
                class="monitor-row"
                style="border-top: 0.5px solid var(--border)"
              >
                <td class="px-4 py-3 text-right text-xs whitespace-nowrap" style="color: var(--txt-3)">{{ ago(row.blocked_at) }}</td>
                <td class="px-4 py-3 text-xs" style="color: var(--txt-2)">#{{ row.master_id }} {{ row.master_name }}</td>
                <td class="px-4 py-3 text-center text-xs">
                  <span class="font-mono" style="color: var(--txt-1)">{{ row.coin }}</span>
                  <span class="ml-1.5" :style="sideStyle(row.position_side)">{{ sideLabel(row.position_side) }}</span>
                </td>
                <td class="px-4 py-3 text-center">
                  <span class="badge" :style="commandTypeStyle(row.command_type)">{{ commandTypeLabel(row.command_type) }}</span>
                </td>
                <td class="px-4 py-3">
                  <div class="flex flex-wrap gap-1.5">
                    <span
                      v-for="t in row.blocked_terminals" :key="t.terminal_id"
                      class="terminal-chip"
                      @click="router.push(`/terminals/${t.terminal_id}/history`)"
                    >#{{ t.terminal_id }} <span style="color: var(--txt-3)">{{ t.box_name }}</span></span>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- Desyncs section -->
      <div>
        <div class="flex items-center gap-2 mb-3">
          <h2 class="text-sm font-medium" style="color: var(--txt-1)">Рассинхроны</h2>
          <span v-if="desyncs.length" class="text-xs px-2 py-0.5 rounded" style="background: rgba(245,158,11,0.12); color: #f59e0b">{{ desyncs.length }}</span>
        </div>
        <div v-if="!desyncs.length" class="rounded-lg px-6 py-8 text-center text-sm" style="background: var(--bg-1); border: 0.5px solid var(--border); color: var(--txt-3)">Рассинхронов нет</div>
        <div v-else class="rounded-lg overflow-x-auto" style="background: var(--bg-1); border: 0.5px solid var(--border)">
          <table class="w-full text-sm" style="min-width: 860px">
            <thead>
              <tr style="background: var(--bg-2)">
                <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ТЕРМИНАЛ</th>
                <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">КОРОБКА</th>
                <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">МАСТЕР</th>
                <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">КОШЕЛЁК</th>
                <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ПЛАТФОРМА</th>
                <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ТИП</th>
                <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">МОНЕТА / СТОРОНА</th>
                <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ПРИЧИНА</th>
                <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ОБНАРУЖЕН</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="row in desyncs" :key="row.id"
                class="monitor-row"
                style="border-top: 0.5px solid var(--border); cursor: pointer"
                @click="router.push(`/terminals/${row.terminal_id}/history`)"
              >
                <td class="px-4 py-3 font-mono text-xs" style="color: var(--txt-2)">#{{ row.terminal_id }}</td>
                <td class="px-4 py-3 text-xs" style="color: var(--txt-1)">#{{ row.box_id }} <span style="color: var(--txt-3)">{{ row.box_name }}</span></td>
                <td class="px-4 py-3 text-xs" style="color: var(--txt-2)">#{{ row.master_id }}</td>
                <td class="px-4 py-3 font-mono text-xs" style="color: var(--txt-3)">{{ shortAddr(row.wallet_address) }}</td>
                <td class="px-4 py-3 text-center"><span class="badge" :style="platformStyle(row.platform)">{{ platformLabel(row.platform) }}</span></td>
                <td class="px-4 py-3 text-center"><span class="badge" :style="desyncStyle(row.desync_type)">{{ desyncLabel(row.desync_type) }}</span></td>
                <td class="px-4 py-3 text-center text-xs">
                  <span v-if="row.coin" class="font-mono" style="color: var(--txt-1)">{{ row.coin }}</span>
                  <span v-else style="color: var(--txt-3)">—</span>
                  <span v-if="row.position_side" class="ml-1.5" :style="sideStyle(row.position_side)">{{ sideLabel(row.position_side) }}</span>
                </td>
                <td class="px-4 py-3 text-xs" style="max-width: 220px">
                  <div class="flex items-center gap-2">
<!--                    <span class="truncate" style="color: var(&#45;&#45;txt-3)">{{ desyncSummary(row) }}</span>-->
                    <button
                      v-if="row.detail"
                      class="detail-btn flex-shrink-0"
                      @click.stop="openDesync(row)"
                    >Детальнее</button>
                  </div>
                </td>
                <td class="px-4 py-3 text-right text-xs whitespace-nowrap" style="color: var(--txt-3)">{{ ago(row.detected_at) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </template>
  </div>

  <!-- ── Error detail modal ─────────────────────────────────────────── -->
  <Teleport to="body">
    <Transition name="modal">
      <div v-if="modalError" class="modal-overlay" @click.self="closeModal">
        <div class="modal-card">
          <div class="modal-header">
            <div>
              <p class="modal-title">Ошибка терминала</p>
              <p class="modal-sub">#{{ modalError.terminal_id }} · {{ modalError.box_name }} · {{ modalError.master_name }}</p>
            </div>
            <button class="modal-close" @click="closeModal">✕</button>
          </div>

          <div class="flex items-center gap-2 mt-4 mb-5 flex-wrap">
            <span class="badge" :style="platformStyle(modalError.platform)">{{ platformLabel(modalError.platform) }}</span>
            <span class="badge" style="background: rgba(239,68,68,0.12); color: var(--red)">{{ modalError.error_count }} ошибок</span>
            <span v-if="modalError.status" class="badge" style="background: var(--bg-3); color: var(--txt-3)">{{ modalError.status }}</span>
          </div>

          <div class="info-label">Тип ошибки</div>
          <div class="error-type-tag">{{ parseError(modalError.last_error).label }}</div>

          <div class="info-label mt-4">Сообщение</div>
          <pre class="code-block">{{ parseError(modalError.last_error).message || '—' }}</pre>

          <div class="modal-footer">
            <span style="color: var(--txt-3); font-size: 12px">{{ ago(modalError.last_error_at) }}</span>
            <button class="go-btn" @click="router.push(`/terminals/${modalError.terminal_id}/history`); closeModal()">История →</button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>

  <!-- ── Desync detail modal ────────────────────────────────────────── -->
  <Teleport to="body">
    <Transition name="modal">
      <div v-if="modalDesync" class="modal-overlay" @click.self="closeModal">
        <div class="modal-card">
          <div class="modal-header">
            <div>
              <p class="modal-title">Рассинхрон</p>
              <p class="modal-sub">#{{ modalDesync.terminal_id }} · {{ modalDesync.box_name }} · Мастер #{{ modalDesync.master_id }}</p>
            </div>
            <button class="modal-close" @click="closeModal">✕</button>
          </div>

          <div class="flex items-center gap-2 mt-4 mb-5 flex-wrap">
            <span class="badge" :style="platformStyle(modalDesync.platform)">{{ platformLabel(modalDesync.platform) }}</span>
            <span class="badge" :style="desyncStyle(modalDesync.desync_type)">{{ desyncLabel(modalDesync.desync_type) }}</span>
            <span v-if="modalDesync.coin" class="badge font-mono" style="background: var(--bg-3); color: var(--txt-1)">{{ modalDesync.coin }}</span>
            <span v-if="modalDesync.position_side" class="badge" :style="sideStyle(modalDesync.position_side)">{{ sideLabel(modalDesync.position_side) }}</span>
          </div>

          <!-- size_mismatch -->
          <template v-if="modalDesync.desync_type === 'size_mismatch' && modalDesync.detail">
            <div class="size-grid">
              <div class="size-block">
                <div class="size-label">Мастер</div>
                <div class="size-value">{{ modalDesync.detail.master_size }}</div>
              </div>
              <div class="size-block">
                <div class="size-label">Терминал</div>
                <div class="size-value warn">{{ modalDesync.detail.follower_size }}</div>
              </div>
              <div class="size-block">
                <div class="size-label">Дрейф</div>
                <div class="size-value warn">{{ modalDesync.detail.drift_pct }}%</div>
              </div>
            </div>
          </template>

          <!-- missing_position / unexpected_position -->
          <template v-else-if="(modalDesync.desync_type === 'missing_position' || modalDesync.desync_type === 'unexpected_position') && modalDesync.detail">
            <div class="size-grid">
              <div class="size-block">
                <div class="size-label">Мастер</div>
                <div class="size-value" :class="{ warn: modalDesync.desync_type === 'unexpected_position' }">
                  {{ modalDesync.detail.master_size ?? '—' }}
                </div>
              </div>
              <div class="size-block">
                <div class="size-label">Терминал</div>
                <div class="size-value" :class="{ warn: modalDesync.desync_type === 'missing_position' }">
                  {{ modalDesync.detail.follower_size ?? '—' }}
                </div>
              </div>
            </div>
          </template>

          <!-- missing_stops -->
          <template v-else-if="modalDesync.desync_type === 'missing_stops' && modalDesync.detail">
            <div class="info-label mb-2">Отсутствуют</div>
            <div class="flex gap-2 mb-4">
              <span
                v-for="mt in (modalDesync.detail.missing_types as string[] || [])"
                :key="mt"
                class="badge"
                style="background: rgba(239,68,68,0.12); color: var(--red)"
              >{{ mt }}</span>
            </div>
            <table class="stops-table">
              <thead>
                <tr>
                  <th>Тип</th>
                  <th>OID мастера</th>
                  <th>OID терм.</th>
                  <th>Цена</th>
                  <th>Причина</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(stop, i) in (modalDesync.detail.stops as any[] || [])" :key="i">
                  <td>
                    <span class="badge" :style="stopStyle(stop.stop_type)">{{ stop.stop_type }}</span>
                  </td>
                  <td class="font-mono" style="color: var(--txt-3); font-size: 11px">{{ stop.master_oid }}</td>
                  <td class="font-mono" style="color: var(--txt-3); font-size: 11px">{{ stop.follower_oid }}</td>
                  <td class="font-mono" style="color: var(--txt-2)">${{ stop.master_price }}</td>
                  <td style="color: var(--txt-2)">{{ reasonLabel(stop.reason) }}</td>
                </tr>
              </tbody>
            </table>
          </template>

          <!-- missing_order -->
          <template v-else-if="modalDesync.desync_type === 'missing_order' && modalDesync.detail">
            <div class="detail-grid">
              <div class="detail-item">
                <div class="info-label">OID мастера</div>
                <div class="mono-val">{{ modalDesync.detail.master_oid ?? '—' }}</div>
              </div>
              <div class="detail-item">
                <div class="info-label">OID терминала</div>
                <div class="mono-val">{{ modalDesync.detail.follower_oid ?? '—' }}</div>
              </div>
              <div class="detail-item">
                <div class="info-label">Причина</div>
                <div class="mono-val">{{ reasonLabel(modalDesync.detail.reason ?? '') }}</div>
              </div>
              <div v-if="modalDesync.detail.is_reduce_only !== undefined" class="detail-item">
                <div class="info-label">Reduce only</div>
                <div class="mono-val">{{ modalDesync.detail.is_reduce_only ? 'Да' : 'Нет' }}</div>
              </div>
            </div>
          </template>

          <!-- fallback: raw JSON -->
          <template v-else-if="modalDesync.detail">
            <pre class="code-block">{{ JSON.stringify(modalDesync.detail, null, 2) }}</pre>
          </template>

          <div class="modal-footer">
            <span style="color: var(--txt-3); font-size: 12px">{{ ago(modalDesync.detected_at) }}</span>
            <button class="go-btn" @click="router.push(`/terminals/${modalDesync.terminal_id}/history`); closeModal()">История →</button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.monitor-row { transition: background 0.15s; }
.monitor-row:hover { background: rgba(30, 42, 58, 0.5); }

.badge {
  display: inline-block;
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 4px;
}

.detail-btn {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 4px;
  background: var(--bg-3);
  color: var(--txt-2);
  border: 0.5px solid var(--border);
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
  white-space: nowrap;
}
.detail-btn:hover { background: var(--bg-2); color: var(--txt-1); }

/* Modal transitions */
.modal-enter-active,
.modal-leave-active { transition: opacity 0.15s; }
.modal-enter-from,
.modal-leave-to { opacity: 0; }

.modal-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.55);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1000;
  padding: 24px;
}
.modal-card {
  background: var(--bg-1);
  border: 0.5px solid var(--border);
  border-radius: 12px;
  padding: 24px;
  width: 100%;
  max-width: 580px;
  max-height: 82vh;
  overflow-y: auto;
}

.modal-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}
.modal-title {
  font-size: 15px;
  font-weight: 500;
  color: var(--txt-1);
}
.modal-sub {
  font-size: 12px;
  color: var(--txt-3);
  margin-top: 3px;
}
.modal-close {
  font-size: 13px;
  color: var(--txt-3);
  padding: 4px 8px;
  border-radius: 6px;
  background: transparent;
  border: none;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
  flex-shrink: 0;
  line-height: 1;
}
.modal-close:hover { background: var(--bg-3); color: var(--txt-1); }

.info-label {
  font-size: 10px;
  color: var(--txt-3);
  text-transform: uppercase;
  letter-spacing: 0.06em;
  margin-bottom: 5px;
}
.error-type-tag {
  display: inline-block;
  font-family: monospace;
  font-size: 12px;
  padding: 3px 10px;
  border-radius: 4px;
  background: rgba(239, 68, 68, 0.12);
  color: var(--red);
}
.code-block {
  font-size: 12px;
  font-family: monospace;
  color: var(--txt-2);
  background: var(--bg-2);
  border: 0.5px solid var(--border);
  border-radius: 8px;
  padding: 12px 14px;
  white-space: pre-wrap;
  word-break: break-word;
  margin: 0;
  line-height: 1.65;
}

/* size comparison blocks */
.size-grid {
  display: flex;
  gap: 10px;
}
.size-block {
  flex: 1;
  background: var(--bg-2);
  border: 0.5px solid var(--border);
  border-radius: 8px;
  padding: 12px 16px;
}
.size-label {
  font-size: 10px;
  color: var(--txt-3);
  text-transform: uppercase;
  letter-spacing: 0.06em;
  margin-bottom: 4px;
}
.size-value {
  font-family: monospace;
  font-size: 20px;
  font-weight: 600;
  color: var(--txt-1);
  line-height: 1.2;
}
.size-value.warn { color: #f59e0b; }

/* stops table */
.stops-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.stops-table th {
  text-align: left;
  padding: 6px 10px;
  background: var(--bg-2);
  color: var(--txt-3);
  font-weight: normal;
  font-size: 10px;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  border-bottom: 0.5px solid var(--border);
}
.stops-table td {
  padding: 8px 10px;
  border-bottom: 0.5px solid var(--border);
}
.stops-table tr:last-child td { border-bottom: none; }

/* missing_order grid */
.detail-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.detail-item {
  background: var(--bg-2);
  border: 0.5px solid var(--border);
  border-radius: 8px;
  padding: 10px 14px;
}
.mono-val {
  font-family: monospace;
  font-size: 13px;
  color: var(--txt-1);
  margin-top: 3px;
  word-break: break-all;
}

.modal-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 20px;
  padding-top: 16px;
  border-top: 0.5px solid var(--border);
}
.go-btn {
  font-size: 12px;
  padding: 4px 14px;
  border-radius: 6px;
  background: var(--bg-3);
  color: var(--txt-1);
  border: 0.5px solid var(--border);
  cursor: pointer;
  transition: background 0.15s;
}
.go-btn:hover { background: var(--bg-2); }

.terminal-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 4px;
  background: var(--bg-3);
  color: var(--txt-2);
  border: 0.5px solid var(--border);
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
  white-space: nowrap;
}
.terminal-chip:hover { background: var(--bg-2); color: var(--txt-1); }
</style>
