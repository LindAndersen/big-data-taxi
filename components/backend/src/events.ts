import pg from 'pg'
import type { Request, Response } from 'express'
import { databaseConfig } from './db.js'

const clients = new Map<Response, () => void>()
const updateTypes = ['demand', 'predictions', 'weather'] as const
type UpdateType = typeof updateTypes[number]
const broadcastIntervalMs = Number(process.env.SSE_BROADCAST_INTERVAL_MS ?? 5_000)
if (!Number.isInteger(broadcastIntervalMs) || broadcastIntervalMs < 1 || broadcastIntervalMs > 2_147_483_647) {
  throw new Error('SSE_BROADCAST_INTERVAL_MS must be an integer between 1 and 2147483647.')
}
const updates = new Map<UpdateType, { lastBroadcast: number; timer?: NodeJS.Timeout }>()
let stopping = false
let listener: pg.Client | undefined
let closingListener: Promise<void> | undefined
let reconnectTimer: NodeJS.Timeout | undefined
let reconnecting = false
let needsResync = false
let shutdownPromise: Promise<void> | undefined

/** Stop retaining clients as soon as their transport fails or its buffer fills. */
function writeToClient(res: Response, message: string): void {
  try {
    if (!res.destroyed && !res.writableEnded && res.write(message)) return
  } catch {
    // Transport failures follow the same cleanup path as backpressure.
  }
  clients.get(res)?.()
  res.destroy()
}

/** Hold an HTTP response open until its browser disconnects or shutdown starts. */
export function subscribeToEvents(_req: Request, res: Response): void {
  if (stopping) {
    res.status(503).json({ error: 'Server shutting down.' })
    return
  }
  res.set({
    'Content-Type': 'text/event-stream',
    'Cache-Control': 'no-cache',
    Connection: 'keep-alive',
    'X-Accel-Buffering': 'no',
  })
  res.flushHeaders()
  const keepalive = setInterval(() => writeToClient(res, ': keepalive\n\n'), 15_000)
  const cleanup = () => {
    clearInterval(keepalive)
    if (clients.delete(res)) console.log(`SSE client disconnected; ${clients.size} active.`)
  }
  clients.set(res, cleanup)
  console.log(`SSE client connected; ${clients.size} active.`)
  res.once('close', cleanup)
  res.on('error', () => {
    cleanup()
    res.destroy()
  })
  writeToClient(res, ': connected\n\n')
}

/** All event payloads remain invalidation notices, including unthrottled resync. */
function broadcast(type: UpdateType | 'resync'): void {
  const message = `event: ${type}\ndata: ${JSON.stringify({ type })}\n\n`
  for (const client of clients.keys()) writeToClient(client, message)
}

/** Leading delivery plus one trailing update per type; idle types have no timer. */
function queueUpdate(type: UpdateType): void {
  if (stopping) return
  let state = updates.get(type)
  if (!state) {
    state = { lastBroadcast: -Infinity }
    updates.set(type, state)
  }
  const remaining = broadcastIntervalMs - (performance.now() - state.lastBroadcast)
  if (remaining <= 0) {
    clearTimeout(state.timer)
    state.timer = undefined
    state.lastBroadcast = performance.now()
    broadcast(type)
  } else if (!state.timer) {
    state.timer = setTimeout(() => {
      state.timer = undefined
      queueUpdate(type)
    }, Math.ceil(remaining))
  }
}

/** Accept only supported types; never forward arbitrary notification contents. */
function forwardNotification(notification: pg.Notification): void {
  if (stopping || notification.channel !== 'taxi_updates' || !notification.payload) return
  let payload: unknown
  try {
    payload = JSON.parse(notification.payload)
  } catch {
    return
  }
  if (payload === null || typeof payload !== 'object' || !('type' in payload)
    || typeof payload.type !== 'string' || !updateTypes.includes(payload.type as UpdateType)) return
  queueUpdate(payload.type as UpdateType)
}

/** Share one close operation between disconnect recovery and shutdown. */
function closeListener(): Promise<void> {
  if (!closingListener && listener) {
    const current = listener
    closingListener = current.end().catch(() => {}).finally(() => {
      if (listener === current) listener = undefined
      closingListener = undefined
    })
  }
  return closingListener ?? Promise.resolve()
}

/** Maintain one dedicated LISTEN session and at most one reconnect attempt. */
export async function listenForUpdates(): Promise<void> {
  if (stopping || listener || reconnecting) return
  const client = new pg.Client({
    ...databaseConfig,
    application_name: 'taxi-updates-listener',
    connectionTimeoutMillis: 5_000,
    keepAlive: true,
  })
  listener = client
  let disconnected = false
  function reconnect(): void {
    if (disconnected || stopping) return
    disconnected = true
    reconnecting = true
    needsResync = true
    console.warn('PostgreSQL update listener disconnected; retrying in 2 seconds.')
    void closeListener().then(() => {
      if (stopping) return
      reconnectTimer = setTimeout(() => {
        reconnectTimer = undefined
        reconnecting = false
        void listenForUpdates()
      }, 2_000)
    })
  }

  client.on('notification', forwardNotification)
  client.on('error', reconnect)
  client.on('end', reconnect)
  try {
    await client.connect()
    if (stopping || disconnected) return
    await client.query('LISTEN taxi_updates')
    if (stopping || disconnected) return
    console.log('Listening for PostgreSQL notifications on taxi_updates.')
    if (needsResync) {
      needsResync = false
      broadcast('resync')
    }
  } catch {
    reconnect()
  }
}

/** Cancel pending work, close every stream, and prevent any future reconnect. */
export function stopEvents(): Promise<void> {
  if (shutdownPromise) return shutdownPromise
  stopping = true
  clearTimeout(reconnectTimer)
  reconnectTimer = undefined
  for (const state of updates.values()) clearTimeout(state.timer)
  updates.clear()
  for (const [client, cleanup] of clients) {
    cleanup()
    client.end()
  }
  shutdownPromise = closeListener()
  return shutdownPromise
}
