<script setup lang="ts">
import { ref, onMounted } from 'vue'
import Modal from '../../components/common/Modal.vue'
import { getBoxes, createBox, updateBox, regenerateToken, getBoxMasters } from '../../api/boxes'
import { getMasters, setBoxAccess } from '../../api/masters'

const boxes = ref<any[]>([])
const loading = ref(true)
const error = ref('')

const showCreate = ref(false)
const createForm = ref({ name: '', url: '', slots: 100 })
const createError = ref('')
const createLoading = ref(false)

const showEdit = ref(false)
const editItem = ref<any>(null)
const editForm = ref({ name: '', url: '', slots: 100 })
const editError = ref('')
const editLoading = ref(false)

const showToken = ref(false)
const tokenItem = ref<any>(null)
const copiedToken = ref(false)

const showMasters = ref(false)
const mastersBoxId = ref(0)
const mastersBoxName = ref('')
const linkedMasters = ref<any[]>([])
const allMasters = ref<any[]>([])
const mastersSelectedId = ref<number | null>(null)
const mastersLoading = ref(false)

const showDisable = ref(false)
const disableItem = ref<any>(null)

async function load() {
  try { boxes.value = (await getBoxes()).items || []; error.value = '' }
  catch (e: any) { error.value = e.message || 'Ошибка' }
  finally { loading.value = false }
}

function openCreate() { createForm.value = { name: '', url: '', slots: 100 }; createError.value = ''; showCreate.value = true }
async function handleCreate() {
  createLoading.value = true; createError.value = ''
  try { await createBox({ name: createForm.value.name, url: createForm.value.url || undefined, slots: createForm.value.slots }); showCreate.value = false; await load() }
  catch (e: any) { createError.value = e.response?.data?.detail || 'Ошибка' }
  finally { createLoading.value = false }
}

function openEdit(b: any) { editItem.value = b; editForm.value = { name: b.name, url: b.url || '', slots: b.slots }; editError.value = ''; showEdit.value = true }
async function handleEdit() {
  editLoading.value = true; editError.value = ''
  try { await updateBox(editItem.value.id, editForm.value); showEdit.value = false; await load() }
  catch (e: any) { editError.value = e.response?.data?.detail || 'Ошибка' }
  finally { editLoading.value = false }
}

function openToken(b: any) { tokenItem.value = b; copiedToken.value = false; showToken.value = true }
function copyToken() { navigator.clipboard.writeText(tokenItem.value.token); copiedToken.value = true; setTimeout(() => copiedToken.value = false, 2000) }
async function handleRegenerate() {
  const data = await regenerateToken(tokenItem.value.id)
  tokenItem.value.token = data.token
  const box = boxes.value.find((b: any) => b.id === tokenItem.value.id)
  if (box) box.token = data.token
  copiedToken.value = false
}

async function openMasters(b: any) {
  mastersBoxId.value = b.id; mastersBoxName.value = b.name; mastersSelectedId.value = null; showMasters.value = true
  await loadMastersData()
}
async function loadMastersData() {
  mastersLoading.value = true
  try {
    const [linked, all] = await Promise.all([getBoxMasters(mastersBoxId.value), getMasters(1, 100, 'active')])
    linkedMasters.value = linked; allMasters.value = all.items || []
  } catch { linkedMasters.value = []; allMasters.value = [] }
  finally { mastersLoading.value = false }
}
async function handleAssignMaster() { if (!mastersSelectedId.value) return; try { await setBoxAccess(mastersBoxId.value, mastersSelectedId.value, 'active'); mastersSelectedId.value = null; await loadMastersData() } catch { /* */ } }
async function handleToggleMaster(m: any) { const s = m.link_status === 'active' ? 'disabled' : 'active'; try { await setBoxAccess(mastersBoxId.value, m.id, s); await loadMastersData() } catch { /* */ } }
function unassignedMasters() { const ids = new Set(linkedMasters.value.map((m: any) => m.id)); return allMasters.value.filter((m: any) => !ids.has(m.id)) }

function openDisable(b: any) { disableItem.value = b; showDisable.value = true }
async function handleToggle(id: number, status: string) { try { await updateBox(id, { status }); showDisable.value = false; await load() } catch { /* */ } }

function shortToken(t: string) { return t.length > 16 ? t.slice(0, 12) + '...' + t.slice(-4) : t }

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div><h1 class="text-lg font-medium" style="color: var(--txt-1)">Коробки</h1><p class="text-sm mt-1" style="color: var(--txt-3)">Управление B2B клиентами</p></div>
      <button @click="openCreate" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">+ Добавить коробку</button>
    </div>

    <p v-if="loading" class="text-sm" style="color: var(--txt-2)">Загрузка...</p>
    <p v-else-if="error" class="text-sm" style="color: var(--red)">{{ error }}</p>
    <div v-else-if="!boxes.length" class="rounded-lg px-6 py-10 text-center text-sm" style="background: var(--bg-1); border: 0.5px solid var(--border); color: var(--txt-3)">Пока нет коробок</div>

    <div v-else class="rounded-lg overflow-x-auto" style="background: var(--bg-1); border: 0.5px solid var(--border)">
      <table class="w-full text-sm" style="min-width: 650px">
        <thead><tr style="background: var(--bg-2)">
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ID</th>
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ИМЯ</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">СЛОТЫ</th>
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ТОКЕН</th>
          <th class="text-center px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">СТАТУС</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ДЕЙСТВИЯ</th>
        </tr></thead>
        <tbody>
          <tr v-for="b in boxes" :key="b.id" style="border-top: 0.5px solid var(--border)">
            <td class="px-4 py-3 font-mono" style="color: var(--txt-2)">{{ b.id }}</td>
            <td class="px-4 py-3" style="color: var(--txt-1)">{{ b.name }}</td>
            <td class="px-4 py-3 text-right font-mono" style="color: var(--txt-2)">{{ b.slots }}</td>
            <td class="px-4 py-3 font-mono text-xs" style="color: var(--txt-3)">{{ shortToken(b.token) }}</td>
            <td class="px-4 py-3 text-center"><span class="text-xs px-2 py-1 rounded" :style="b.status==='active'?'background:var(--neon-bg);color:var(--neon)':'background:var(--bg-3);color:var(--txt-3)'">{{ b.status==='active'?'активный':'отключён' }}</span></td>
            <td class="px-4 py-3 text-right">
              <div class="flex justify-end gap-2">
                <button @click="openToken(b)" class="px-3 py-1.5 rounded text-xs" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Токен</button>
                <button @click="openMasters(b)" class="px-3 py-1.5 rounded text-xs" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Мастера</button>
                <button @click="openEdit(b)" class="px-3 py-1.5 rounded text-xs" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Редактировать</button>
                <button v-if="b.status==='active'" @click="openDisable(b)" class="px-3 py-1.5 rounded text-xs" style="background: var(--red-bg); color: var(--red)">Отключить</button>
                <button v-else @click="handleToggle(b.id,'active')" class="px-3 py-1.5 rounded text-xs" style="background: var(--neon-bg); color: var(--neon)">Включить</button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- Create -->
    <Modal :show="showCreate" title="Добавить коробку" @close="showCreate=false" width="400px">
      <form class="flex flex-col gap-4" @submit.prevent="handleCreate">
        <div><label class="text-xs" style="color: var(--txt-2)">Имя</label><input v-model="createForm.name" required class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">URL вебхука <span style="color: var(--txt-3)">(необязательно)</span></label><input v-model="createForm.url" placeholder="https://..." class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Слоты</label><input v-model.number="createForm.slots" type="number" required class="w-full mt-1" /></div>
        <p v-if="createError" class="text-xs" style="color: var(--red)">{{ createError }}</p>
        <div class="flex gap-2 justify-end pt-2"><button type="button" @click="showCreate=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Отмена</button><button type="submit" :disabled="createLoading" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">{{ createLoading ? 'Создание...' : 'Создать' }}</button></div>
      </form>
    </Modal>

    <!-- Edit -->
    <Modal :show="showEdit" title="Редактировать коробку" @close="showEdit=false" width="400px">
      <form class="flex flex-col gap-4" @submit.prevent="handleEdit">
        <div><label class="text-xs" style="color: var(--txt-2)">Имя</label><input v-model="editForm.name" class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">URL вебхука</label><input v-model="editForm.url" class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Слоты</label><input v-model.number="editForm.slots" type="number" class="w-full mt-1" /></div>
        <p v-if="editError" class="text-xs" style="color: var(--red)">{{ editError }}</p>
        <div class="flex gap-2 justify-end pt-2"><button type="button" @click="showEdit=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Отмена</button><button type="submit" :disabled="editLoading" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">{{ editLoading ? 'Сохранение...' : 'Сохранить' }}</button></div>
      </form>
    </Modal>

    <!-- Token -->
    <Modal :show="showToken" title="API токен" @close="showToken=false" width="500px">
      <div v-if="tokenItem" class="flex flex-col gap-3">
        <div class="text-xs" style="color: var(--txt-2)">Коробка: <b style="color: var(--txt-1)">{{ tokenItem.name }}</b></div>
        <code class="text-xs px-3 py-2 rounded font-mono break-all" style="background: var(--bg-0); color: var(--txt-1)">{{ tokenItem.token }}</code>
        <div class="flex gap-2 justify-end">
          <button @click="copyToken" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">{{ copiedToken ? 'Скопировано!' : 'Скопировать' }}</button>
          <button @click="handleRegenerate" class="px-4 py-2 rounded text-sm" style="background: var(--amber-bg); color: var(--amber)">Обновить токен</button>
        </div>
      </div>
    </Modal>

    <!-- Masters -->
    <Modal :show="showMasters" :title="`Мастера — ${mastersBoxName}`" @close="showMasters=false" width="560px">
      <div v-if="mastersLoading" class="text-sm py-4" style="color: var(--txt-3)">Загрузка...</div>
      <div v-else>
        <div class="mb-5">
          <div class="text-xs uppercase tracking-wider mb-2" style="color: var(--txt-3)">Привязанные мастера</div>
          <div v-if="!linkedMasters.length" class="text-sm py-3" style="color: var(--txt-3)">Нет привязанных мастеров</div>
          <div v-else class="rounded-md overflow-hidden" style="background: var(--bg-2); border: 0.5px solid var(--border)">
            <div v-for="(m, i) in linkedMasters" :key="m.id" class="flex items-center justify-between px-3 py-2.5" :style="i > 0 ? 'border-top: 0.5px solid var(--border)' : ''">
              <div class="flex items-center gap-3 flex-1 min-w-0">
                <span class="font-medium truncate" style="color: var(--txt-1)">{{ m.name }}</span>
                <span class="text-xs px-2 py-0.5 rounded" :style="m.link_status==='active'?'background:var(--neon-bg);color:var(--neon)':'background:var(--bg-3);color:var(--txt-3)'">{{ m.link_status==='active'?'активный':'отключён' }}</span>
              </div>
              <button @click="handleToggleMaster(m)" class="px-2.5 py-1 rounded text-xs ml-2" :style="m.link_status==='active'?'background:var(--red-bg);color:var(--red)':'background:var(--neon-bg);color:var(--neon)'">{{ m.link_status==='active'?'Откл.':'Вкл.' }}</button>
            </div>
          </div>
        </div>
        <div>
          <div class="text-xs uppercase tracking-wider mb-2" style="color: var(--txt-3)">Добавить мастера</div>
          <div v-if="!unassignedMasters().length" class="text-sm py-2" style="color: var(--txt-3)">Все активные мастера уже привязаны</div>
          <div v-else class="flex gap-2">
            <select v-model="mastersSelectedId" class="flex-1">
              <option :value="null">Выберите мастера</option>
              <option v-for="m in unassignedMasters()" :key="m.id" :value="m.id">{{ m.name }}</option>
            </select>
            <button @click="handleAssignMaster" :disabled="!mastersSelectedId" class="px-4 py-2 rounded text-sm font-medium" :style="mastersSelectedId?'background:var(--neon);color:var(--bg-0)':'background:var(--bg-2);color:var(--txt-3);cursor:not-allowed'">Привязать</button>
          </div>
        </div>
        <div class="flex justify-end mt-5 pt-4" style="border-top: 0.5px solid var(--border)">
          <button @click="showMasters=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Закрыть</button>
        </div>
      </div>
    </Modal>

    <!-- Disable -->
    <Modal :show="showDisable" title="Подтвердите действие" @close="showDisable=false" width="400px">
      <p class="text-sm mb-5" style="color: var(--txt-1)">Отключить коробку <b>{{ disableItem?.name }}</b>?</p>
      <div class="flex gap-2 justify-end"><button @click="showDisable=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Отмена</button><button @click="handleToggle(disableItem!.id, 'disabled')" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--red); color: white">Отключить</button></div>
    </Modal>
  </div>
</template>
