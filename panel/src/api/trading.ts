import client from './client'

export async function getBalance() {
  return (await client.get('/trading/balance')).data
}
export async function getPositions() {
  return (await client.get('/trading/positions')).data
}
export async function getInstruments() {
  return (await client.get('/trading/instruments')).data
}
export async function placeOrder(data: {
  coin: string
  side: string
  size: number
  price?: number
  reduce_only?: boolean
  order_type?: string
  tp?: number
  sl?: number
}) {
  return (await client.post('/trading/order', data)).data
}
export async function closePosition(coin: string, percent: 25 | 50 | 75 | 100 = 100) {
  return (await client.post('/trading/close', { coin, percent })).data
}
export async function setLeverage(coin: string, leverage: number) {
  return (await client.post('/trading/leverage', { coin, leverage })).data
}
export async function getCandles(coin: string, interval = '1m') {
  return (await client.get(`/trading/candles/${coin}`, { params: { interval } }))
    .data
}
export async function getTradesFeed(limit = 50) {
  return (await client.get('/trades/feed', { params: { limit } })).data
}

export async function getTradesFeedPaged(page = 1, limit = 50, coin?: string) {
  return (await client.get('/trades/feed', { params: { page, limit, ...(coin ? { coin } : {}) } })).data
}
export async function getTradePositions(status = 'all') {
  return (await client.get('/trades/positions', { params: { status } })).data
}
export interface OpenOrder {
  oid: number
  coin: string
  order_type: 'limit' | 'tp' | 'sl'
  price: string
  sz: string
  orig_sz: string | null
  side: string
  reduce_only: boolean
  timestamp: number | null
  trigger_condition: string | null
}

export interface ActiveTradePosition {
  coin: string
  size: string
  entry_px: string
  unrealized_pnl: string
  leverage: number | null
  position_value: string | null
  liq_px: string | null
  margin_used: string | null
  cum_funding: string | null
  mark_px: string | null
}

export interface ActiveTrade {
  trade_id: number
  coin: string
  side: 'long' | 'short'
  position: ActiveTradePosition | null
  orders: OpenOrder[]
}

export async function getOpenOrders(): Promise<OpenOrder[]> {
  return (await client.get('/trading/orders')).data
}

export async function getActiveTrades(): Promise<ActiveTrade[]> {
  return (await client.get('/trading/active-trades')).data
}

export async function cancelOrder(oid: number, coin: string) {
  return (await client.post('/trading/cancel', { oid, coin })).data
}

export async function setTpsl(data: {
  coin: string
  tpsl_type: 'tp' | 'sl'
  price: number
  size: number
  is_long: boolean
  cancel_oid?: number | null
}) {
  return (await client.post('/trading/tpsl', data)).data
}

export async function getOrderCopies(orderId: number) {
  return (await client.get(`/trades/master/${orderId}/copies`)).data
}
