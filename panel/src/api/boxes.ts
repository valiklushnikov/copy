import client from './client'

export async function getBoxes(page = 1, perPage = 50) {
  return (await client.get('/boxes', { params: { page, per_page: perPage } }))
    .data
}

export async function createBox(data: {
  name: string
  url?: string
  slots?: number
}) {
  return (await client.post('/boxes', data)).data
}

export async function updateBox(id: number, data: Record<string, unknown>) {
  return (await client.patch(`/boxes/${id}`, data)).data
}

export async function regenerateToken(id: number) {
  return (await client.post(`/boxes/${id}/regenerate-token`)).data
}

export async function getBoxMasters(boxId: number) {
  return (await client.get(`/boxes/${boxId}/masters`)).data
}
