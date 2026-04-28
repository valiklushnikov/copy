<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import Modal from '../../components/common/Modal.vue'
import { getTerminals, createTerminalAsAdmin, deleteTerminalAsAdmin, setTerminalStatusAsAdmin, resetTerminalErrorsAsAdmin } from '../../api/terminals'
import { getBoxes, getBoxMasters } from '../../api/boxes'

const router = useRouter()

interface Row { id: number; box_id: number; master_id: number; wallet_address: string; agent_address: string; status: string; amount: string; ratio: number; balance: string; margin_used: string; error_count: number; last_error: string | null; last_error_at: string | null; agent_key_expires_at: string | null; subscription_expires_at: string | null; last_balance_update: string | null; created_at: string | null; platform: string }

const PLATFORMS = [
  { value: 'hyperliquid', label: 'Hyperliquid' },
  { value: 'asterdex',    label: 'AsterDex' },
]
interface BoxItem { id: number; name: string; slots: number }
interface MasterItem { id: number; name: string; link_status: string }

const items = ref<Row[]>([])
const total = ref(0)
const page = ref(1)
const loading = ref(true)
const error = ref('')
const filterStatus = ref('')
const filterMaster = ref('')

const showDetails = ref(false)
const detailItem = ref<Row | null>(null)

const showCreate = ref(false)
const createLoading = ref(false)
const createError = ref('')
const boxes = ref<BoxItem[]>([])
const masters = ref<MasterItem[]>([])
const form = ref({ box_id: '', master_id: '', wallet_address: '', agent_address: '', agent_key: '', amount: '', subscription_days: '365', platform: 'hyperliquid' })

async function load() {
  loading.value = true
  try {
    const params: Record<string, string | number> = {}
    if (filterStatus.value) params.status = filterStatus.value
    const masterId = Number(filterMaster.value)
    if (filterMaster.value && !isNaN(masterId)) params.master_id = masterId
    const data = await getTerminals(page.value, 50, params)
    items.value = data.items || []; total.value = data.total || 0; error.value = ''
  } catch (e: any) { error.value = e.message || 'Ошибка' }
  finally { loading.value = false }
}

async function openCreate() {
  form.value = { box_id: '', master_id: '', wallet_address: '', agent_address: '', agent_key: '', amount: '', subscription_days: '365', platform: 'hyperliquid' }
  masters.value = []
  createError.value = ''
  showCreate.value = true
  try {
    const data = await getBoxes(1, 100)
    boxes.value = (data.items || []).filter((b: any) => b.status !== 'disabled')
  } catch { boxes.value = [] }
}

async function onBoxChange() {
  form.value.master_id = ''
  masters.value = []
  if (!form.value.box_id) return
  try {
    const data = await getBoxMasters(Number(form.value.box_id))
    masters.value = (data || []).filter((m: MasterItem) => m.link_status === 'active')
  } catch { masters.value = [] }
}

async function handleCreate() {
  if (!form.value.box_id || !form.value.master_id || !form.value.wallet_address || !form.value.agent_address || !form.value.agent_key || !form.value.amount) {
    createError.value = 'Заполните все поля'; return
  }
  createLoading.value = true; createError.value = ''
  try {
    await createTerminalAsAdmin({
      box_id: Number(form.value.box_id),
      master_id: Number(form.value.master_id),
      wallet_address: form.value.wallet_address,
      agent_address: form.value.agent_address,
      agent_key: form.value.agent_key,
      amount: Number(form.value.amount),
      subscription_days: Number(form.value.subscription_days),
      platform: form.value.platform,
    })
    showCreate.value = false
    await load()
  } catch (e: any) { createError.value = e.response?.data?.detail || e.message || 'Ошибка' }
  finally { createLoading.value = false }
}

function platformLabel(p: string) { return PLATFORMS.find(x => x.value === p)?.label ?? p }
function platformStyle(p: string) {
  if (p === 'hyperliquid') return 'background: rgba(0,230,118,0.08); color: var(--neon)'
  if (p === 'asterdex')    return 'background: rgba(168,85,247,0.12); color: #a855f7'
  return 'background: var(--bg-3); color: var(--txt-3)'
}
function shortAddr(a: string) { return a && a.length > 10 ? a.slice(0, 6) + '...' + a.slice(-3) : a || '—' }
function daysLeft(iso: string | null) { if (!iso) return null; return Math.floor((new Date(iso).getTime() - Date.now()) / 86400000) }
function ago(iso: string | null) { if (!iso) return '—'; const d = Math.floor((Date.now() - new Date(iso).getTime()) / 1000); if (d < 60) return `${d} сек назад`; if (d < 3600) return `${Math.floor(d / 60)} мин назад`; return `${Math.floor(d / 3600)} ч назад` }
function fmtBalance(v: string | null | undefined): string { if (v == null) return '0'; const n = Number(v); if (isNaN(n)) return '0'; return n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) }
function statusStyle(s: string) { if (s === 'active') return 'background:var(--neon-bg);color:var(--neon)'; if (s === 'error') return 'background:var(--red-bg);color:var(--red)'; return 'background:var(--bg-3);color:var(--txt-3)' }
function statusLabel(s: string) { if (s === 'active') return 'активный'; if (s === 'error') return 'ошибка'; return 'отключён' }

function openDetails(t: Row) { detailItem.value = t; showDetails.value = true }

const deleteId = ref<number | null>(null)
const deleteLoading = ref(false)
function confirmDelete(id: number) { deleteId.value = id }
async function handleDelete() {
  if (!deleteId.value) return
  deleteLoading.value = true
  try { await deleteTerminalAsAdmin(deleteId.value); deleteId.value = null; await load() }
  catch (e: any) { alert(e.response?.data?.detail || e.message || 'Ошибка удаления') }
  finally { deleteLoading.value = false }
}

const toggleStatusLoading = ref<number | null>(null)
const resetErrorsLoading = ref<number | null>(null)
async function resetErrors(t: Row) {
  resetErrorsLoading.value = t.id
  try { await resetTerminalErrorsAsAdmin(t.id); await load() }
  catch (e: any) { alert(e.response?.data?.detail || e.message || 'Ошибка') }
  finally { resetErrorsLoading.value = null }
}
async function toggleStatus(t: Row) {
  const newStatus = t.status === 'disabled' ? 'active' : 'disabled'
  toggleStatusLoading.value = t.id
  try { await setTerminalStatusAsAdmin(t.id, newStatus); await load() }
  catch (e: any) { alert(e.response?.data?.detail || e.message || 'Ошибка') }
  finally { toggleStatusLoading.value = null }
}

const totalPages = () => Math.max(1, Math.ceil(total.value / 50))
function setPage(p: number) { page.value = p; load() }

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div><h1 class="text-lg font-medium" style="color: var(--txt-1)">Терминалы</h1><p class="text-sm mt-1" style="color: var(--txt-3)">Все терминалы фолловеров</p></div>
      <button @click="openCreate" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">+ Создать терминал</button>
    </div>

    <div class="flex gap-3 mb-4">
      <select v-model="filterStatus" @change="page=1; load()" class="text-xs py-1.5 px-3" style="background: var(--bg-1)"><option value="">Все статусы</option><option value="active">активный</option><option value="disabled">отключён</option><option value="error">ошибка</option></select>
      <input v-model="filterMaster" type="number" min="1" placeholder="ID мастера" class="w-28 text-xs" @change="page=1; load()" />
    </div>

    <p v-if="loading" class="text-sm" style="color: var(--txt-2)">Загрузка...</p>
    <p v-else-if="error" class="text-sm" style="color: var(--red)">{{ error }}</p>
    <div v-else-if="!items.length" class="rounded-lg px-6 py-10 text-center text-sm" style="background: var(--bg-1); border: 0.5px solid var(--border); color: var(--txt-3)">Терминалы не найдены</div>

    <div v-else class="rounded-lg overflow-x-auto" style="background: var(--bg-1); border: 0.5px solid var(--border)">
      <table class="w-full text-sm" style="min-width: 700px">
        <thead><tr style="background: var(--bg-2)">
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ID</th>
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">КОРОБКА</th>
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">МАСТЕР</th>
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">КОШЕЛЁК</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">СУММА</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">БАЛАНС</th>
          <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ПЛАТФОРМА</th>
          <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">СТАТУС</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ДЕЙСТВИЯ</th>
        </tr></thead>
        <tbody>
          <tr v-for="t in items" :key="t.id" class="terminal-row" style="border-top: 0.5px solid var(--border); cursor: pointer" @click="router.push(`/terminals/${t.id}/history`)">
            <td class="px-4 py-3 font-mono text-xs" style="color: var(--txt-2)">#{{ t.id }}</td>
            <td class="px-4 py-3 text-xs" style="color: var(--txt-2)">#{{ t.box_id }}</td>
            <td class="px-4 py-3 text-xs" style="color: var(--txt-2)">#{{ t.master_id }}</td>
            <td class="px-4 py-3 font-mono text-xs" style="color: var(--txt-2)">{{ shortAddr(t.wallet_address) }}</td>
            <td class="px-4 py-3 text-right font-mono text-xs" style="color: var(--txt-2)">${{ t.amount }}</td>
            <td class="px-4 py-3 text-right font-mono text-xs" :style="{ color: Number(t.balance) > 0 ? 'var(--neon)' : 'var(--red)' }">${{ fmtBalance(t.balance) }}</td>
            <td class="px-4 py-3 text-center"><span class="text-xs px-2 py-1 rounded" :style="platformStyle(t.platform ?? 'hyperliquid')">{{ platformLabel(t.platform ?? 'hyperliquid') }}</span></td>
            <td class="px-4 py-3 text-center"><span class="text-xs px-2 py-1 rounded" :style="statusStyle(t.status)">{{ statusLabel(t.status) }}</span></td>
            <td class="px-4 py-3 text-right">
              <div class="flex gap-2 justify-end">
                <button @click.stop="openDetails(t)" class="px-3 py-1.5 rounded text-xs" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Детали</button>
                <button
                  @click.stop="toggleStatus(t)"
                  :disabled="toggleStatusLoading === t.id"
                  class="px-3 py-1.5 rounded text-xs"
                  :style="t.status === 'disabled'
                    ? 'background: var(--neon-bg); color: var(--neon); border: 0.5px solid var(--neon)'
                    : 'background: var(--bg-2); color: var(--txt-2); border: 0.5px solid var(--border)'"
                >{{ toggleStatusLoading === t.id ? '...' : t.status === 'disabled' ? 'Активировать' : 'Деактивировать' }}</button>
                <button
                  v-if="t.error_count > 0 || t.status === 'error'"
                  @click.stop="resetErrors(t)"
                  :disabled="resetErrorsLoading === t.id"
                  class="px-3 py-1.5 rounded text-xs"
                  style="background: rgba(245,158,11,0.12); color: #f59e0b; border: 0.5px solid rgba(245,158,11,0.4)"
                >{{ resetErrorsLoading === t.id ? '...' : `Сбросить (${t.error_count})` }}</button>
                <button @click.stop="confirmDelete(t.id)" class="px-3 py-1.5 rounded text-xs" style="background: var(--red-bg); color: var(--red); border: 0.5px solid var(--red)">Удалить</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="totalPages() > 1" class="flex gap-2 mt-3">
      <button v-for="p in totalPages()" :key="p" @click="setPage(p)" class="px-3 py-1 text-xs rounded" :style="p === page ? 'background: var(--neon); color: var(--bg-0)' : 'background: var(--bg-2); color: var(--txt-2)'">{{ p }}</button>
    </div>

    <Modal :show="showCreate" title="Создать терминал" @close="showCreate=false" width="480px">
      <div class="flex flex-col gap-4">
        <div>
          <label class="text-xs mb-1 block" style="color: var(--txt-2)">Коробка (Box)</label>
          <select v-model="form.box_id" @change="onBoxChange" class="w-full text-sm py-2 px-3" style="background: var(--bg-1)">
            <option value="">Выберите коробку</option>
            <option v-for="b in boxes" :key="b.id" :value="b.id">#{{ b.id }} {{ b.name }} (слоты: {{ b.slots }})</option>
          </select>
        </div>
        <div>
          <label class="text-xs mb-1 block" style="color: var(--txt-2)">Мастер</label>
          <select v-model="form.master_id" class="w-full text-sm py-2 px-3" style="background: var(--bg-1)" :disabled="!form.box_id">
            <option value="">{{ form.box_id ? 'Выберите мастера' : 'Сначала выберите коробку' }}</option>
            <option v-for="m in masters" :key="m.id" :value="m.id">#{{ m.id }} {{ m.name }}</option>
          </select>
        </div>
        <div>
          <label class="text-xs mb-1 block" style="color: var(--txt-2)">Платформа терминала</label>
          <div class="flex gap-2">
            <label
              v-for="p in PLATFORMS" :key="p.value"
              class="flex-1 flex items-center gap-2 px-3 py-2 rounded cursor-pointer text-xs"
              :style="form.platform === p.value
                ? platformStyle(p.value) + '; border: 1px solid currentColor'
                : 'background: var(--bg-2); color: var(--txt-2); border: 0.5px solid var(--border)'"
            >
              <input type="radio" v-model="form.platform" :value="p.value" class="hidden" />
              <span class="w-2 h-2 rounded-full shrink-0" :style="form.platform === p.value ? 'background: currentColor' : 'background: var(--txt-3)'"></span>
              {{ p.label }}
            </label>
          </div>
        </div>
        <div>
          <label class="text-xs mb-1 block" style="color: var(--txt-2)">Wallet Address (0x...)</label>
          <input v-model="form.wallet_address" placeholder="0xCLIENT_WALLET" class="w-full text-sm font-mono" />
        </div>
        <div>
          <label class="text-xs mb-1 block" style="color: var(--txt-2)">Agent Address (0x...)</label>
          <input v-model="form.agent_address" placeholder="0xCLIENT_AGENT_WALLET" class="w-full text-sm font-mono" />
        </div>
        <div>
          <label class="text-xs mb-1 block" style="color: var(--txt-2)">Agent Private Key (0x...)</label>
          <input v-model="form.agent_key" placeholder="0xCLIENT_AGENT_PRIVATE_KEY" class="w-full text-sm font-mono" />
        </div>
        <div class="flex gap-3">
          <div class="flex-1">
            <label class="text-xs mb-1 block" style="color: var(--txt-2)">Сумма (USDC)</label>
            <input v-model="form.amount" type="number" min="0" step="0.01" placeholder="500" class="w-full text-sm" />
          </div>
          <div class="flex-1">
            <label class="text-xs mb-1 block" style="color: var(--txt-2)">Подписка (дней)</label>
            <input v-model="form.subscription_days" type="number" min="1" placeholder="365" class="w-full text-sm" />
          </div>
        </div>
        <p v-if="createError" class="text-xs" style="color: var(--red)">{{ createError }}</p>
        <div class="flex gap-3 pt-2">
          <button @click="handleCreate" :disabled="createLoading" class="flex-1 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">{{ createLoading ? 'Создание...' : 'Создать' }}</button>
          <button @click="showCreate=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1)">Отмена</button>
        </div>
      </div>
    </Modal>

    <Modal :show="!!deleteId" title="Удалить терминал" @close="deleteId=null" width="400px">
      <div class="flex flex-col gap-4 text-sm">
        <p style="color: var(--txt-1)">Вы уверены, что хотите удалить терминал <span class="font-mono" style="color: var(--red)">#{{ deleteId }}</span>? Это действие необратимо.</p>
        <div class="flex gap-3 pt-1">
          <button @click="handleDelete" :disabled="deleteLoading" class="flex-1 py-2 rounded text-sm font-medium" style="background: var(--red); color: #fff">{{ deleteLoading ? 'Удаление...' : 'Удалить' }}</button>
          <button @click="deleteId=null" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1)">Отмена</button>
        </div>
      </div>
    </Modal>

    <Modal :show="showDetails" title="Детали терминала" @close="showDetails=false" width="500px">
      <div v-if="detailItem" class="flex flex-col gap-3 text-sm">
        <div class="flex justify-between"><span style="color: var(--txt-2)">ID</span><span style="color: var(--txt-1)">#{{ detailItem.id }}</span></div>
        <div class="flex justify-between"><span style="color: var(--txt-2)">Коробка / Мастер</span><span style="color: var(--txt-1)">#{{ detailItem.box_id }} / #{{ detailItem.master_id }}</span></div>
        <div class="flex justify-between items-center"><span style="color: var(--txt-2)">Платформа</span><span class="text-xs px-2 py-1 rounded" :style="platformStyle(detailItem.platform ?? 'hyperliquid')">{{ platformLabel(detailItem.platform ?? 'hyperliquid') }}</span></div>
        <div class="flex justify-between"><span style="color: var(--txt-2)">Кошелёк</span><span class="font-mono text-xs break-all" style="color: var(--txt-1)">{{ detailItem.wallet_address }}</span></div>
        <div class="flex justify-between"><span style="color: var(--txt-2)">Сумма / Баланс</span><span style="color: var(--txt-1)">${{ detailItem.amount }} / <span :style="{ color: Number(detailItem.balance) > 0 ? 'var(--neon)' : 'var(--red)' }">${{ fmtBalance(detailItem.balance) }}</span></span></div>
        <div class="flex justify-between"><span style="color: var(--txt-2)">Маржа / Ratio</span><span style="color: var(--txt-1)">${{ detailItem.margin_used }} / {{ detailItem.ratio }}x</span></div>
        <div class="flex justify-between"><span style="color: var(--txt-2)">Ошибки</span><span :style="{ color: detailItem.error_count ? 'var(--red)' : 'var(--txt-1)' }">{{ detailItem.error_count }}</span></div>
        <div v-if="detailItem.last_error"><span class="text-xs" style="color: var(--red)">{{ detailItem.last_error }}</span></div>
        <div class="flex justify-between"><span style="color: var(--txt-2)">Ключ агента</span><span :style="{ color: daysLeft(detailItem.agent_key_expires_at) !== null && (daysLeft(detailItem.agent_key_expires_at) ?? 0) <= 0 ? 'var(--red)' : 'var(--txt-1)' }">{{ daysLeft(detailItem.agent_key_expires_at) !== null ? ((daysLeft(detailItem.agent_key_expires_at) ?? 0) > 0 ? `${daysLeft(detailItem.agent_key_expires_at)} дней` : 'ИСТЁК') : '—' }}</span></div>
        <div class="flex justify-between"><span style="color: var(--txt-2)">Подписка</span><span :style="{ color: daysLeft(detailItem.subscription_expires_at) !== null && (daysLeft(detailItem.subscription_expires_at) ?? 0) <= 0 ? 'var(--red)' : 'var(--txt-1)' }">{{ daysLeft(detailItem.subscription_expires_at) !== null ? ((daysLeft(detailItem.subscription_expires_at) ?? 0) > 0 ? `${daysLeft(detailItem.subscription_expires_at)} дней` : 'ИСТЁК') : '—' }}</span></div>
        <div class="flex justify-between"><span style="color: var(--txt-2)">Обновление баланса</span><span style="color: var(--txt-1)">{{ ago(detailItem.last_balance_update) }}</span></div>
      </div>
    </Modal>
  </div>
</template>

<style scoped>
.terminal-row { transition: background 0.15s; }
.terminal-row:hover { background: rgba(30, 42, 58, 0.5); }
</style>
