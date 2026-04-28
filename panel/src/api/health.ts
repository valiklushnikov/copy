import client from './client'

export interface HealthWorker {
  id: string
  last_heartbeat: number
  ttl: number
  alive: boolean
}

export interface HealthDetailed {
  status: 'ok' | 'degraded'
  redis: boolean
  database: boolean
  queues: {
    tasks: number
    urgent: number
    results: number
  }
  workers: HealthWorker[]
  workers_alive: number
  terminals: {
    active: number
    error: number
    total: number
  }
  timestamp: number
}

export async function getHealthDetailed(): Promise<HealthDetailed> {
  const res = await client.get<HealthDetailed>('/health/detailed')
  return res.data
}
