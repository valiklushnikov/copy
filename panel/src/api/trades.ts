import client from './client'

export interface TradeFeedCopies {
  total: number
  filled: number
  placed: number
  failed: number
  success_rate: number
  success: number
}

export interface TradeFeedItem {
  id: number
  master_id: number
  coin: string
  side: string
  direction: string
  size: string
  price: string
  leverage: number | null
  position_group: string | null
  hl_time: number
  created_at: string | null
  copies: TradeFeedCopies
  order_type: string | null
  avg_slippage_bps: number | null
  avg_latency_ms: number | null
  max_latency_ms: number | null
  total_pnl: number | null
  total_fees: number | null
}

export interface TradesFeedResponse {
  items: TradeFeedItem[]
}

export async function getTradesFeed(
  limit = 20,
  masterId?: number,
): Promise<TradesFeedResponse> {
  const params: Record<string, number> = { limit }
  if (masterId) params.master_id = masterId
  const res = await client.get<TradesFeedResponse>('/trades/feed', { params })
  return res.data
}

export interface TerminalOrderItem {
  id: number
  master_order_id: number
  terminal_id: number
  status: string
  coin: string
  side: string
  direction: string
  size: string | null
  filled_size: string | null
  price: string | null
  master_price: string | null
  leverage: number | null
  slippage_bps: number | null
  fee: string
  closed_pnl: string
  hl_order_id: number | null
  hash: string | null
  error_code: string | null
  error_message: string | null
  latency_ms: number | null
  created_at: string | null
  order_type: string | null
  cancelled_direction?: string | null
  cancelled_size?: string | null
  cancelled_master_price?: string | null
}

export interface TerminalOrdersResponse {
  page: number
  per_page: number
  total: number
  items: TerminalOrderItem[]
}

export async function getTerminalOrders(
  terminalId: number,
  page = 1,
  perPage = 50,
): Promise<TerminalOrdersResponse> {
  const res = await client.get<TerminalOrdersResponse>('/trades', {
    params: { terminal_id: terminalId, page, per_page: perPage },
  })
  return res.data
}

export async function getOrderCopies(orderId: number) {
  const res = await client.get(`/trades/master/${orderId}/copies`)
  return res.data
}

export async function getPositions(status = 'all', masterId?: number) {
  const params: Record<string, string | number> = { status }
  if (masterId) params.master_id = masterId
  const res = await client.get('/trades/positions', { params })
  return res.data
}
