import client from './client'

export async function getMasters(page = 1, perPage = 50, status?: string) {
  const params: Record<string, string | number> = { page, per_page: perPage }
  if (status) params.status = status
  return (await client.get('/masters', { params })).data
}

export async function getMaster(id: number) {
  return (await client.get(`/masters/${id}`)).data
}

export async function createMaster(data: Record<string, unknown>) {
  return (await client.post('/masters', data)).data
}

export async function updateMaster(id: number, data: Record<string, unknown>) {
  return (await client.patch(`/masters/${id}`, data)).data
}

export async function setBoxAccess(
  boxId: number,
  masterId: number,
  status: string,
) {
  return (
    await client.post('/masters/box-access', {
      box_id: boxId,
      master_id: masterId,
      status,
    })
  ).data
}
