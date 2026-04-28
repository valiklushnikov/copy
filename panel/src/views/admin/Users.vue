<script setup lang="ts">
import { ref, onMounted } from 'vue'
import Modal from '../../components/common/Modal.vue'
import { useAuthStore } from '../../stores/auth'
import { getUsers, createUser, updateUser, disableUser } from '../../api/users'

const auth = useAuthStore()
const users = ref<any[]>([])
const loading = ref(true)
const error = ref('')
const isSuperadmin = ref(false)

const showCreate = ref(false)
const showEdit = ref(false)
const showDisable = ref(false)
const editingUser = ref<any>(null)
const disablingUser = ref<any>(null)
const modalError = ref('')
const modalLoading = ref(false)

const createForm = ref({ email: '', password: '', name: '' })
const editForm = ref({ email: '', name: '', password: '' })

async function load() {
  loading.value = true
  try { users.value = await getUsers(); isSuperadmin.value = true; error.value = '' }
  catch (e: any) { if (e.response?.status === 403) { isSuperadmin.value = false } else { error.value = e.response?.data?.detail || 'Ошибка' } }
  finally { loading.value = false }
}

function openCreate() { createForm.value = { email: '', password: '', name: '' }; modalError.value = ''; showCreate.value = true }
async function handleCreate() {
  modalLoading.value = true; modalError.value = ''
  try { await createUser(createForm.value); showCreate.value = false; await load() }
  catch (e: any) { modalError.value = e.response?.data?.detail || 'Ошибка' }
  finally { modalLoading.value = false }
}

function openEdit(u: any) { editingUser.value = u; editForm.value = { email: u.email, name: u.name || '', password: '' }; modalError.value = ''; showEdit.value = true }
async function handleEdit() {
  modalLoading.value = true; modalError.value = ''
  const data: any = {}; if (editForm.value.email) data.email = editForm.value.email; if (editForm.value.name) data.name = editForm.value.name; if (editForm.value.password) data.password = editForm.value.password
  try { await updateUser(editingUser.value.id, data); showEdit.value = false; await load() }
  catch (e: any) { modalError.value = e.response?.data?.detail || 'Ошибка' }
  finally { modalLoading.value = false }
}

function openDisable(u: any) { disablingUser.value = u; showDisable.value = true }
async function handleDisable() { try { await disableUser(disablingUser.value.id); showDisable.value = false; await load() } catch { /* */ } }
async function handleEnable(id: number) { try { await updateUser(id, { status: 'active' }); await load() } catch { /* */ } }

onMounted(load)
</script>

<template>
  <div>
    <div class="flex items-center justify-between mb-6">
      <div>
        <h1 class="text-lg font-medium" style="color: var(--txt-1)">Пользователи</h1>
        <p class="text-sm mt-1" style="color: var(--txt-3)">Управление пользователями</p>
      </div>
      <button v-if="isSuperadmin" @click="openCreate" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">+ Добавить администратора</button>
    </div>

    <p v-if="loading" class="text-sm" style="color: var(--txt-2)">Загрузка...</p>
    <div v-else-if="!isSuperadmin" class="rounded-lg px-6 py-10 text-center text-sm" style="background: var(--amber-bg); color: var(--amber)">Только суперадмин может управлять пользователями</div>
    <p v-else-if="error" class="text-sm" style="color: var(--red)">{{ error }}</p>
    <div v-else-if="!users.length" class="rounded-lg px-6 py-10 text-center text-sm" style="background: var(--bg-1); border: 0.5px solid var(--border); color: var(--txt-3)">Нет пользователей</div>

    <div v-else class="rounded-lg overflow-x-auto" style="background: var(--bg-1); border: 0.5px solid var(--border)">
      <table class="w-full text-sm" style="min-width: 600px">
        <thead><tr style="background: var(--bg-2)">
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ID</th>
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ИМЯ</th>
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">EMAIL</th>
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">РОЛЬ</th>
          <th class="text-left px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">СТАТУС</th>
          <th class="text-right px-4 py-3 text-xs font-normal" style="color: var(--txt-3)">ДЕЙСТВИЯ</th>
        </tr></thead>
        <tbody>
          <tr v-for="u in users" :key="u.id" style="border-top: 0.5px solid var(--border)">
            <td class="px-4 py-3" style="color: var(--txt-2)">{{ u.id }}</td>
            <td class="px-4 py-3" style="color: var(--txt-1)">{{ u.name || '—' }} <span v-if="u.is_superadmin" style="color: var(--amber)">★</span></td>
            <td class="px-4 py-3 font-mono text-xs" style="color: var(--txt-2)">{{ u.email }}</td>
            <td class="px-4 py-3"><span class="text-xs px-2 py-1 rounded" :style="u.role==='admin'?'background:var(--amber-bg);color:var(--amber)':'background:var(--neon-bg);color:var(--neon)'">{{ u.role }}</span></td>
            <td class="px-4 py-3"><span class="text-xs px-2 py-1 rounded" :style="u.status==='active'?'background:var(--neon-bg);color:var(--neon)':'background:var(--bg-3);color:var(--txt-3)'">{{ u.status === 'active' ? 'активный' : 'отключён' }}</span></td>
            <td class="px-4 py-3 text-right">
              <div v-if="!u.is_superadmin" class="flex justify-end gap-2">
                <button @click="openEdit(u)" class="px-3 py-1.5 rounded text-xs" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Редактировать</button>
                <button v-if="u.status==='active'" @click="openDisable(u)" class="px-3 py-1.5 rounded text-xs" style="background: var(--red-bg); color: var(--red)">Отключить</button>
                <button v-else @click="handleEnable(u.id)" class="px-3 py-1.5 rounded text-xs" style="background: var(--neon-bg); color: var(--neon)">Включить</button>
              </div>
              <span v-else class="text-xs" style="color: var(--txt-3)">—</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <Modal :show="showCreate" title="Добавить администратора" @close="showCreate=false">
      <form class="flex flex-col gap-4" @submit.prevent="handleCreate">
        <div><label class="text-xs" style="color: var(--txt-2)">Имя</label><input v-model="createForm.name" required class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Email</label><input v-model="createForm.email" type="email" required class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Пароль</label><input v-model="createForm.password" type="password" required class="w-full mt-1" /></div>
        <p v-if="modalError" class="text-xs" style="color: var(--red)">{{ modalError }}</p>
        <div class="flex gap-2 justify-end pt-2">
          <button type="button" @click="showCreate=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Отмена</button>
          <button type="submit" :disabled="modalLoading" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">{{ modalLoading ? 'Создание...' : 'Создать' }}</button>
        </div>
      </form>
    </Modal>

    <Modal :show="showEdit" title="Редактировать пользователя" @close="showEdit=false">
      <form class="flex flex-col gap-4" @submit.prevent="handleEdit">
        <div><label class="text-xs" style="color: var(--txt-2)">Имя</label><input v-model="editForm.name" class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Email</label><input v-model="editForm.email" type="email" class="w-full mt-1" /></div>
        <div><label class="text-xs" style="color: var(--txt-2)">Новый пароль</label><input v-model="editForm.password" type="password" class="w-full mt-1" placeholder="Оставьте пустым чтобы не менять" /></div>
        <p v-if="modalError" class="text-xs" style="color: var(--red)">{{ modalError }}</p>
        <div class="flex gap-2 justify-end pt-2">
          <button type="button" @click="showEdit=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Отмена</button>
          <button type="submit" :disabled="modalLoading" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--neon); color: var(--bg-0)">{{ modalLoading ? 'Сохранение...' : 'Сохранить' }}</button>
        </div>
      </form>
    </Modal>

    <Modal :show="showDisable" title="Подтвердите действие" @close="showDisable=false" width="400px">
      <p class="text-sm mb-5" style="color: var(--txt-1)">Отключить пользователя <b>{{ disablingUser?.name }}</b>?</p>
      <div class="flex gap-2 justify-end">
        <button @click="showDisable=false" class="px-4 py-2 rounded text-sm" style="background: var(--bg-2); color: var(--txt-1); border: 0.5px solid var(--border)">Отмена</button>
        <button @click="handleDisable" class="px-4 py-2 rounded text-sm font-medium" style="background: var(--red); color: white">Отключить</button>
      </div>
    </Modal>
  </div>
</template>
