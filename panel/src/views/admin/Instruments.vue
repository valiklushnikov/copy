<script setup lang="ts">
import { ref, onMounted } from 'vue'
import Modal from '../../components/common/Modal.vue'
import { getInstruments, createInstrument, updateInstrument, searchInstrument } from '../../api/instruments'

interface Row { id: number; coin: string; asset_index: number; sz_decimals: number; max_leverage: number; status: string }
interface SearchResult { found: boolean; coin?: string; asset_index?: number; sz_decimals?: number; max_leverage?: number; query?: string; similar?: string[] }

const items = ref<Row[]>([])
const loading = ref(true)
const error = ref('')

const showAdd = ref(false)
const searchQuery = ref('')
const searchResult = ref<SearchResult | null>(null)
const searchLoading = ref(false)
const addLoading = ref(false)
const addError = ref('')

const showEdit = ref(false)
const editItem = ref<Row | null>(null)
const editForm = ref({ sz_decimals: 5, max_leverage: 20 })
const editLoading = ref(false)

const showDisable = ref(false)
const disableItem = ref<Row | null>(null)

async function load() {
  try { items.value = (await getInstruments()).items || []; error.value = '' }
  catch (e: any) { error.value = e.message || 'Ошибка' }
  finally { loading.value = false }
}

function openAdd() { searchQuery.value = ''; searchResult.value = null; addError.value = ''; showAdd.value = true }
async function handleSearch() {
  if (!searchQuery.value.trim()) return
  searchLoading.value = true; addError.value = ''
  try { searchResult.value = await searchInstrument(searchQuery.value.trim()) }
  catch (e: any) { addError.value = e.response?.data?.detail || 'Ошибка' }
  finally { searchLoading.value = false }
}
async function handleAdd() {
  if (!searchResult.value?.found) return
  addLoading.value = true
  try { await createInstrument({ coin: searchResult.value.coin!, asset_index: searchResult.value.asset_index!, sz_decimals: searchResult.value.sz_decimals!, max_leverage: searchResult.value.max_leverage! }); showAdd.value = false; await load() }
  catch (e: any) { addError.value = e.response?.data?.detail || 'Ошибка' }
  finally { addLoading.value = false }
}

function openEdit(r: Row) { editItem.value = r; editForm.value = { sz_decimals: r.sz_decimals, max_leverage: r.max_leverage }; showEdit.value = true }
async function handleEdit() {
  editLoading.value = true
  try { await updateInstrument(editItem.value!.id, editForm.value); showEdit.value = false; await load() } catch { /* */ }
  finally { editLoading.value = false }
}

function openDisable(r: Row) { disableItem.value = r; showDisable.value = true }
async function handleToggle(id: number, newStatus: string) { try { await updateInstrument(id, { status: newStatus }); showDisable.value = false; await load() } catch { /* */ } }

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-lg font-medium" style="color: var(--txt-1)">Инструменты</h1>
        <p class="text-sm mt-1" style="color: var(--txt-3)">Каталог торговых пар</p>
      </div>
      <button @click="openAdd" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">+ Добавить инструмент</button>
    </div>

    <p v-if="loading" class="text-sm" style="color: var(--txt-2)">Загрузка...</p>
    <p v-else-if="error" class="text-sm" style="color: var(--red)">{{ error }}</p>
    <div v-else-if="!items.length" class="rounded-lg px-6 py-10 text-center text-sm" style="background: var(--bg-1); border: 0.5px solid var(--border); color: var(--txt-3)">Пока нет инструментов</div>

    <div v-else class="rounded-lg overflow-x-auto" style="background: var(--bg-1); border: 0.5px solid var(--border)">
      <table class="w-full text-sm" style="min-width: 550px">
        <thead><tr style="background: var(--bg-2)">
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ПАРА</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ИНДЕКС</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">SZ DEC</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">МАКС. ПЛЕЧО</th>
          <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">СТАТУС</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ДЕЙСТВИЯ</th>
        </tr></thead>
        <tbody>
          <tr v-for="r in items" :key="r.id" style="border-top: 0.5px solid var(--border)">
            <td class="px-4 py-3 font-medium" style="color: var(--txt-1)">{{ r.coin }}</td>
            <td class="px-4 py-3 text-right font-mono" style="color: var(--txt-2)">{{ r.asset_index }}</td>
            <td class="px-4 py-3 text-right font-mono" style="color: var(--txt-2)">{{ r.sz_decimals }}</td>
            <td class="px-4 py-3 text-right font-mono" style="color: var(--txt-2)">{{ r.max_leverage }}x</td>
            <td class="px-4 py-3 text-center"><span class="text-xs px-2 py-1 rounded" :style="r.status==='active'?'background:var(--neon-bg);color:var(--neon)':'background:var(--bg-3);color:var(--txt-3)'">{{ r.status==='active'?'активный':'отключён' }}</span></td>
            <td class="px-4 py-3 text-right">
              <div class="flex justify-end gap-2">
                <button @click="openEdit(r)" class="px-3 py-1.5 rounded text-xs" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Редактировать</button>
                <button v-if="r.status==='active'" @click="openDisable(r)" class="px-3 py-1.5 rounded text-xs" style="background: var(--red-bg); color: var(--red)">Отключить</button>
                <button v-else @click="handleToggle(r.id,'active')" class="px-3 py-1.5 rounded text-xs" style="background: var(--neon-bg); color: var(--neon)">Включить</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- Add modal (search) -->
    <Modal :show="showAdd" title="Добавить инструмент" @close="showAdd=false">
      <div class="flex gap-2 mb-4">
        <input v-model="searchQuery" placeholder="Поиск монеты (напр. BTC)" class="flex-1" @keydown.enter="handleSearch" />
        <button @click="handleSearch" :disabled="searchLoading" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">{{ searchLoading ? '...' : 'Поиск' }}</button>
      </div>
      <p v-if="addError" class="text-xs mb-3" style="color: var(--red)">{{ addError }}</p>
      <div v-if="searchResult">
        <div v-if="searchResult.found" class="p-4 rounded mb-4" style="background: var(--bg-2); border: 0.5px solid var(--border)">
          <div class="flex items-center gap-2 mb-2"><span style="color: var(--neon)">&#10003;</span><span class="font-medium" style="color: var(--txt-1)">Найдено: {{ searchResult.coin }}</span></div>
          <div class="text-xs flex flex-col gap-1" style="color: var(--txt-2)">
            <span>Индекс: {{ searchResult.asset_index }}</span>
            <span>Sz Decimals: {{ searchResult.sz_decimals }}</span>
            <span>Макс. плечо: {{ searchResult.max_leverage }}x</span>
          </div>
        </div>
        <div v-else class="p-4 rounded mb-4" style="background: var(--red-bg)">
          <div class="text-sm" style="color: var(--red)">&#10007; «{{ searchResult.query }}» не найдено на Hyperliquid</div>
          <div v-if="searchResult.similar?.length" class="text-xs mt-1" style="color: var(--txt-2)">Похожие: {{ searchResult.similar.join(', ') }}</div>
        </div>
        <button v-if="searchResult.found" @click="handleAdd" :disabled="addLoading" class="w-full py-2.5 rounded font-medium" :style="addLoading?'background:var(--neon-muted);color:var(--txt-3)':'background:var(--neon);color:var(--bg-0)'">{{ addLoading ? 'Добавление...' : `Добавить ${searchResult.coin}` }}</button>
      </div>
    </Modal>

    <!-- Edit modal -->
    <Modal :show="showEdit" title="Редактировать инструмент" @close="showEdit=false" width="400px">
      <form class="flex flex-col gap-4" @submit.prevent="handleEdit">
        <div class="text-sm font-medium mb-1" style="color: var(--txt-1)">{{ editItem?.coin }}</div>
        <div><label class="text-xs" style="color: var(--txt-2)">Sz Decimals</label><input v-model.number="editForm.sz_decimals" type="number" class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Макс. плечо</label><input v-model.number="editForm.max_leverage" type="number" class="w-full mt-1" /></div>
        <div class="flex gap-2 justify-end pt-2">
          <button type="button" @click="showEdit=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Отмена</button>
          <button type="submit" :disabled="editLoading" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">{{ editLoading ? 'Сохранение...' : 'Сохранить' }}</button>
        </div>
      </form>
    </Modal>

    <!-- Disable confirm -->
    <Modal :show="showDisable" title="Подтвердите действие" @close="showDisable=false" width="400px">
      <p class="text-sm mb-5" style="color: var(--txt-1)">Отключить инструмент <b>{{ disableItem?.coin }}</b>?</p>
      <div class="flex gap-2 justify-end">
        <button @click="showDisable=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Отмена</button>
        <button @click="handleToggle(disableItem!.id, 'disabled')" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--red); color: white">Отключить</button>
      </div>
    </Modal>
  </div>
</template>
