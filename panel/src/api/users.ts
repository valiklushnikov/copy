import client from './client'

export async function getUsers() {
  return (await client.get('/users')).data
}

export async function createUser(data: {
  email: string
  password: string
  name: string
}) {
  return (await client.post('/users', data)).data
}

export async function updateUser(id: number, data: Record<string, unknown>) {
  return (await client.patch(`/users/${id}`, data)).data
}

export async function disableUser(id: number) {
  return (await client.delete(`/users/${id}`)).data
}
