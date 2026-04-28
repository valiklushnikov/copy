import client from './client'

export async function getTerminals(
  page = 1,
  perPage = 50,
  params?: Record<string, string | number>,
) {
  return (
    await client.get('/boxes/admin/terminals', {
      params: { page, per_page: perPage, ...params },
    })
  ).data
}

export async function deleteTerminalAsAdmin(id: number) {
  return (await client.delete(`/boxes/admin/terminals/${id}`)).data
}

export async function setTerminalStatusAsAdmin(id: number, status: 'active' | 'disabled') {
  return (await client.patch(`/boxes/admin/terminals/${id}/status`, { status })).data
}

export async function resetTerminalErrorsAsAdmin(id: number) {
  return (await client.post(`/boxes/admin/terminals/${id}/reset-errors`)).data
}

export async function getMonitor() {
  return (await client.get('/boxes/admin/monitor')).data
}

export async function createTerminalAsAdmin(data: {
  box_id: number
  master_id: number
  wallet_address: string
  agent_address: string
  agent_key: string
  amount: number
  subscription_days: number
  platform: string
}) {
  return (await client.post('/boxes/admin/terminals', data)).data
}
