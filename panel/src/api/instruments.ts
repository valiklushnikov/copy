import client from './client'

export async function getInstruments(
  page = 1,
  perPage = 50,
  status?: string,
) {
  const params: Record<string, string | number> = { page, per_page: perPage }
  if (status) params.status = status
  return (await client.get('/instruments', { params })).data
}

export async function createInstrument(data: {
  coin: string
  asset_index: number
  sz_decimals: number
  max_leverage: number
}) {
  return (await client.post('/instruments', data)).data
}

export async function updateInstrument(
  id: number,
  data: Record<string, unknown>,
) {
  return (await client.patch(`/instruments/${id}`, data)).data
}

export async function assignInstrument(
  masterId: number,
  instrumentId: number,
) {
  return (
    await client.post('/instruments/assign', {
      master_id: masterId,
      instrument_id: instrumentId,
    })
  ).data
}

export async function unassignInstrument(
  masterId: number,
  instrumentId: number,
) {
  return (
    await client.delete('/instruments/assign', {
      data: { master_id: masterId, instrument_id: instrumentId },
    })
  ).data
}

export async function getMasterInstruments(masterId: number) {
  return (await client.get(`/instruments/master/${masterId}`)).data
}

export async function searchInstrument(coin: string) {
  return (await client.get(`/instruments/search/${coin}`)).data
}
