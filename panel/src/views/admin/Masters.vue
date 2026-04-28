<script setup lang="ts">
import { ref, onMounted } from 'vue'
import Modal from '../../components/common/Modal.vue'
import { getMasters, createMaster, updateMaster } from '../../api/masters'
import { getInstruments, getMasterInstruments, assignInstrument, unassignInstrument } from '../../api/instruments'

interface MasterRow { id: number; user_id: number; name: string; wallet_address: string; agent_address: string; agent_key_expires_at: string | null; status: string; deposit: string; leverage: number; profit: string }
interface InstrumentRow { id: number; coin: string; asset_index: number; sz_decimals: number; max_leverage: number; status: string }

const masters = ref<MasterRow[]>([])
const loading = ref(true)
const error = ref('')

const showCreate = ref(false)
const createForm = ref({ email: '', password: '', trader_name: '', name: '', wallet_address: '', agent_address: '', agent_key: '', deposit: 100, leverage: 5, profit: 20 })
const createError = ref('')
const createLoading = ref(false)

const showEdit = ref(false)
const editId = ref(0)
const editForm = ref({ name: '', wallet_address: '', agent_address: '', agent_key: '', deposit: 0, leverage: 0, profit: 0 })
const editError = ref('')
const editLoading = ref(false)

const showInstruments = ref(false)
const instrMasterId = ref(0)
const instrMasterName = ref('')
const instrLinked = ref<InstrumentRow[]>([])
const instrAll = ref<InstrumentRow[]>([])
const instrSelectedId = ref<number | null>(null)
const instrLoading = ref(false)

const showDisable = ref(false)
const disableItem = ref<MasterRow | null>(null)

async function load() {
  try { masters.value = (await getMasters(1, 100)).items || []; error.value = '' }
  catch (e: any) { error.value = e.message || 'Ошибка' }
  finally { loading.value = false }
}

function openCreate() { createForm.value = { email: '', password: '', trader_name: '', name: '', wallet_address: '', agent_address: '', agent_key: '', deposit: 100, leverage: 5, profit: 20 }; createError.value = ''; showCreate.value = true }
async function handleCreate() {
  createLoading.value = true; createError.value = ''
  try { await createMaster(createForm.value); showCreate.value = false; await load() }
  catch (e: any) { createError.value = e.response?.data?.detail || 'Ошибка' }
  finally { createLoading.value = false }
}

function openEdit(m: MasterRow) { editId.value = m.id; editForm.value = { name: m.name, wallet_address: m.wallet_address || '', agent_address: m.agent_address || '', agent_key: '', deposit: Number(m.deposit), leverage: m.leverage, profit: Number(m.profit) }; editError.value = ''; showEdit.value = true }
async function handleEdit() {
  editLoading.value = true; editError.value = ''
  const data: Record<string, unknown> = { name: editForm.value.name, deposit: editForm.value.deposit, leverage: editForm.value.leverage, profit: editForm.value.profit }
  if (editForm.value.wallet_address) data.wallet_address = editForm.value.wallet_address
  if (editForm.value.agent_address) data.agent_address = editForm.value.agent_address
  if (editForm.value.agent_key) data.agent_key = editForm.value.agent_key
  try { await updateMaster(editId.value, data); showEdit.value = false; await load() }
  catch (e: any) { editError.value = e.response?.data?.detail || 'Ошибка' }
  finally { editLoading.value = false }
}

async function openInstruments(m: MasterRow) {
  instrMasterId.value = m.id; instrMasterName.value = m.name; instrSelectedId.value = null; showInstruments.value = true
  await loadInstrData()
}
async function loadInstrData() {
  instrLoading.value = true
  try {
    const [linked, all] = await Promise.all([getMasterInstruments(instrMasterId.value), getInstruments(1, 100, 'active')])
    instrLinked.value = linked; instrAll.value = all.items || []
  } catch { instrLinked.value = []; instrAll.value = [] }
  finally { instrLoading.value = false }
}
async function handleAssign() { if (!instrSelectedId.value) return; try { await assignInstrument(instrMasterId.value, instrSelectedId.value); instrSelectedId.value = null; await loadInstrData() } catch { /* */ } }
async function handleUnassign(instId: number) { try { await unassignInstrument(instrMasterId.value, instId); await loadInstrData() } catch { /* */ } }
function unassigned() { const s = new Set(instrLinked.value.map(i => i.id)); return instrAll.value.filter(i => !s.has(i.id)) }

function openDisable(m: MasterRow) { disableItem.value = m; showDisable.value = true }
async function handleToggle(id: number, status: string) { try { await updateMaster(id, { status }); showDisable.value = false; await load() } catch { /* */ } }

function shortAddr(a: string) { return a && a.length > 10 ? a.slice(0, 6) + '...' + a.slice(-3) : a || '—' }

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div><h1 class="text-lg font-medium" style="color: var(--txt-1)">Мастера</h1><p class="text-sm mt-1" style="color: var(--txt-3)">Торговые стратегии</p></div>
      <button @click="openCreate" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">+ Добавить мастера</button>
    </div>

    <p v-if="loading" class="text-sm" style="color: var(--txt-2)">Загрузка...</p>
    <p v-else-if="error" class="text-sm" style="color: var(--red)">{{ error }}</p>
    <div v-else-if="!masters.length" class="rounded-lg px-6 py-10 text-center text-sm" style="background: var(--bg-1); border: 0.5px solid var(--border); color: var(--txt-3)">Пока нет мастеров</div>

    <div v-else class="rounded-lg overflow-x-auto" style="background: var(--bg-1); border: 0.5px solid var(--border)">
      <table class="w-full text-sm" style="min-width: 800px">
        <thead><tr style="background: var(--bg-2)">
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ИМЯ</th>
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">КОШЕЛЁК</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ПЛЕЧО</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ДЕПОЗИТ</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ПРИБЫЛЬ</th>
          <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">СТАТУС</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ДЕЙСТВИЯ</th>
        </tr></thead>
        <tbody>
          <tr v-for="m in masters" :key="m.id" style="border-top: 0.5px solid var(--border)">
            <td class="px-4 py-3" style="color: var(--txt-1)">{{ m.name }}</td>
            <td class="px-4 py-3 font-mono text-xs" :style="{ color: m.wallet_address ? 'var(--txt-2)' : 'var(--amber)' }">{{ m.wallet_address ? shortAddr(m.wallet_address) : 'не настроен' }}</td>
            <td class="px-4 py-3 text-right" style="color: var(--txt-2)">{{ m.leverage }}x</td>
            <td class="px-4 py-3 text-right font-mono" style="color: var(--txt-2)">${{ Number(m.deposit).toLocaleString() }}</td>
            <td class="px-4 py-3 text-right" style="color: var(--txt-2)">{{ Number(m.profit) }}%</td>
            <td class="px-4 py-3 text-center"><span class="text-xs px-2 py-1 rounded" :style="m.status==='active'?'background:var(--neon-bg);color:var(--neon)':'background:var(--bg-3);color:var(--txt-3)'">{{ m.status==='active'?'активный':'отключён' }}</span></td>
            <td class="px-4 py-3 text-right">
              <div class="flex justify-end gap-2">
                <button @click="openInstruments(m)" class="px-3 py-1.5 rounded text-xs" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Пары</button>
                <button @click="openEdit(m)" class="px-3 py-1.5 rounded text-xs" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Редактировать</button>
                <button v-if="m.status==='active'" @click="openDisable(m)" class="px-3 py-1.5 rounded text-xs" style="background: var(--red-bg); color: var(--red)">Отключить</button>
                <button v-else @click="handleToggle(m.id,'active')" class="px-3 py-1.5 rounded text-xs" style="background: var(--neon-bg); color: var(--neon)">Включить</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <Modal :show="showCreate" title="Добавить мастера" @close="showCreate=false" width="540px">
      <form class="flex flex-col gap-3" @submit.prevent="handleCreate">
        <div class="text-xs uppercase tracking-wider" style="color: var(--txt-3)">Аккаунт трейдера</div>
        <div class="flex gap-3"><div class="flex-1"><label class="text-xs" style="color: var(--txt-2)">Имя</label><input v-model="createForm.trader_name" required class="w-full mt-1" /></div><div class="flex-1"><label class="text-xs" style="color: var(--txt-2)">Email</label><input v-model="createForm.email" type="email" required class="w-full mt-1" /></div></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Пароль</label><input v-model="createForm.password" type="password" required class="w-full mt-1" /></div>
        <div class="text-xs uppercase tracking-wider mt-2" style="color: var(--txt-3)">Стратегия</div>
        <div><label class="text-xs" style="color: var(--txt-2)">Название</label><input v-model="createForm.name" required class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Адрес кошелька <span style="color: var(--txt-3)">(необязательно)</span></label><input v-model="createForm.wallet_address" placeholder="0x..." class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Адрес агента <span style="color: var(--txt-3)">(необязательно)</span></label><input v-model="createForm.agent_address" placeholder="0x..." class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Ключ агента <span style="color: var(--txt-3)">(необязательно)</span></label><input v-model="createForm.agent_key" type="password" class="w-full mt-1" /></div>
        <div class="text-xs uppercase tracking-wider mt-2" style="color: var(--txt-3)">Настройки</div>
        <div class="flex gap-3"><div class="flex-1"><label class="text-xs" style="color: var(--txt-2)">Депозит ($)</label><input v-model.number="createForm.deposit" type="number" required class="w-full mt-1" /></div><div class="flex-1"><label class="text-xs" style="color: var(--txt-2)">Плечо</label><input v-model.number="createForm.leverage" type="number" required class="w-full mt-1" /></div><div class="flex-1"><label class="text-xs" style="color: var(--txt-2)">Прибыль (%)</label><input v-model.number="createForm.profit" type="number" required class="w-full mt-1" /></div></div>
        <p v-if="createError" class="text-xs" style="color: var(--red)">{{ createError }}</p>
        <div class="flex gap-2 justify-end pt-2"><button type="button" @click="showCreate=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Отмена</button><button type="submit" :disabled="createLoading" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">{{ createLoading ? 'Создание...' : 'Создать' }}</button></div>
      </form>
    </Modal>

    <Modal :show="showEdit" title="Редактировать мастера" @close="showEdit=false" width="540px">
      <form class="flex flex-col gap-3" @submit.prevent="handleEdit">
        <div><label class="text-xs" style="color: var(--txt-2)">Название стратегии</label><input v-model="editForm.name" required class="w-full mt-1" /></div>
        <div class="text-xs uppercase tracking-wider mt-2" style="color: var(--txt-3)">Кошелёк</div>
        <div><label class="text-xs" style="color: var(--txt-2)">Адрес кошелька</label><input v-model="editForm.wallet_address" placeholder="0x..." class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Адрес агента</label><input v-model="editForm.agent_address" placeholder="0x..." class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Ключ агента <span style="color: var(--txt-3)">(оставьте пустым если не меняется)</span></label><input v-model="editForm.agent_key" type="password" class="w-full mt-1" /></div>
        <div class="text-xs uppercase tracking-wider mt-2" style="color: var(--txt-3)">Настройки</div>
        <div class="flex gap-3"><div class="flex-1"><label class="text-xs" style="color: var(--txt-2)">Депозит ($)</label><input v-model.number="editForm.deposit" type="number" required class="w-full mt-1" /></div><div class="flex-1"><label class="text-xs" style="color: var(--txt-2)">Плечо</label><input v-model.number="editForm.leverage" type="number" required class="w-full mt-1" /></div><div class="flex-1"><label class="text-xs" style="color: var(--txt-2)">Прибыль (%)</label><input v-model.number="editForm.profit" type="number" required class="w-full mt-1" /></div></div>
        <p v-if="editError" class="text-xs" style="color: var(--red)">{{ editError }}</p>
        <div class="flex gap-2 justify-end pt-2"><button type="button" @click="showEdit=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Отмена</button><button type="submit" :disabled="editLoading" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">{{ editLoading ? 'Сохранение...' : 'Сохранить' }}</button></div>
      </form>
    </Modal>

    <Modal :show="showInstruments" :title="`Торговые пары — ${instrMasterName}`" @close="showInstruments=false" width="520px">
      <div v-if="instrLoading" class="text-sm py-4" style="color: var(--txt-3)">Загрузка...</div>
      <div v-else>
        <!-- Привязанные -->
        <div class="mb-5">
          <div class="text-xs uppercase tracking-wider mb-2" style="color: var(--txt-3)">Привязанные пары</div>
          <div v-if="!instrLinked.length" class="text-sm py-3" style="color: var(--txt-3)">Нет привязанных пар</div>
          <div v-else class="rounded-md overflow-hidden" style="background: var(--bg-2); border: 0.5px solid var(--border)">
            <div v-for="(pair, i) in instrLinked" :key="pair.id" class="flex items-center justify-between px-3 py-2.5" :style="i > 0 ? 'border-top: 0.5px solid var(--border)' : ''">
              <div class="flex items-center gap-3">
                <span class="font-medium" style="color: var(--txt-1)">{{ pair.coin }}</span>
                <span class="text-xs" style="color: var(--txt-3)">{{ pair.max_leverage }}x</span>
                <span class="text-xs px-2 py-0.5 rounded" :style="pair.status==='active'?'background:var(--neon-bg);color:var(--neon)':'background:var(--bg-3);color:var(--txt-3)'">{{ pair.status==='active'?'активный':'отключён' }}</span>
              </div>
              <button @click="handleUnassign(pair.id)" class="px-2.5 py-1 rounded text-xs" style="background: var(--red-bg); color: var(--red)">Удалить</button>
            </div>
          </div>
        </div>
        <!-- Добавить -->
        <div>
          <div class="text-xs uppercase tracking-wider mb-2" style="color: var(--txt-3)">Добавить пару</div>
          <div v-if="!unassigned().length" class="text-sm py-2" style="color: var(--txt-3)">Все доступные пары уже привязаны</div>
          <div v-else class="flex gap-2">
            <select v-model="instrSelectedId" class="flex-1">
              <option :value="null">Выберите пару</option>
              <option v-for="opt in unassigned()" :key="opt.id" :value="opt.id">{{ opt.coin }} ({{ opt.max_leverage }}x)</option>
            </select>
            <button @click="handleAssign" :disabled="!instrSelectedId" class="px-4 py-2 rounded text-sm font-medium" :style="instrSelectedId ? 'background: var(--neon); color: var(--bg-0)' : 'background: var(--bg-2); color: var(--txt-3); cursor: not-allowed'">Добавить</button>
          </div>
        </div>
        <!-- Закрыть -->
        <div class="flex justify-end mt-5 pt-4" style="border-top: 0.5px solid var(--border)">
          <button @click="showInstruments=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Закрыть</button>
        </div>
      </div>
    </Modal>

    <Modal :show="showDisable" title="Подтвердите действие" @close="showDisable=false" width="400px">
      <p class="text-sm mb-5" style="color: var(--txt-1)">Отключить мастера <b>{{ disableItem?.name }}</b>?</p>
      <div class="flex gap-2 justify-end"><button @click="showDisable=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Отмена</button><button @click="handleToggle(disableItem!.id, 'disabled')" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--red); color: white">Отключить</button></div>
    </Modal>
  </div>
</template>
