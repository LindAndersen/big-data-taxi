import express from 'express'
import type { NextFunction, Request, Response } from 'express'
import { getHourlyDemand } from './demand.js'
import { getWeatherForecasts, getWeatherObservations } from './weather.js'
import { getPredictions } from './predictions.js'
import { validateRange, validateZoneId } from './validation.js'
import { pool } from './db.js'
import { listenForUpdates, stopEvents, subscribeToEvents } from './events.js'
import { getSimulation, resetSimulation, updateSimulation } from './simulation.js'

const app = express()

app.get('/api/simulation', getSimulation)
app.patch('/api/simulation', express.json({ limit: '1kb' }), updateSimulation)
app.post('/api/simulation/reset', express.json({ limit: '1kb' }), resetSimulation)

app.get('/api/events', subscribeToEvents)
void listenForUpdates()

app.get('/healthz', (_req, res) => {
  res.json({ status: 'ok' })
})

app.get('/readyz', async (_req, res) => {
  try {
    await pool.query('SELECT 1')
    res.json({ status: 'ready' })
  } catch {
    res.status(503).json({ error: 'Database unavailable.' })
  }
})

// Only parameter errors become 400 responses. Database failures are handled
// separately by Express's error middleware below.
function readQueryParameters(req: Request, res: Response) {
  try {
    const { start, end, zoneId } = req.query
    if (typeof start !== 'string' || typeof end !== 'string') {
      throw new Error('start and end are required timestamp parameters.')
    }
    validateRange(start, end)

    let parsedZoneId: number | undefined
    if (zoneId !== undefined) {
      if (typeof zoneId !== 'string' || !/^\d+$/.test(zoneId)) {
        throw new Error('zoneId must be a positive integer.')
      }
      parsedZoneId = Number(zoneId)
      validateZoneId(parsedZoneId)
    }
    return { start, end, zoneId: parsedZoneId }
  } catch (error) {
    res.status(400).json({ error: (error as Error).message })
    return null
  }
}

app.get('/api/demand', async (req, res) => {
  const parameters = readQueryParameters(req, res)
  if (!parameters) return
  const { start, end, zoneId } = parameters
  res.json(await getHourlyDemand(start, end, zoneId))
})

app.get('/api/weather', async (req, res) => {
  const parameters = readQueryParameters(req, res)
  if (!parameters) return
  res.json(await getWeatherObservations(parameters.start, parameters.end))
})

app.get('/api/weather/forecasts', async (req, res) => {
  const parameters = readQueryParameters(req, res)
  if (!parameters) return
  res.json(await getWeatherForecasts(parameters.start, parameters.end))
})

app.get('/api/predictions', async (req, res) => {
  const parameters = readQueryParameters(req, res)
  if (!parameters) return
  const { start, end, zoneId } = parameters
  res.json(await getPredictions(start, end, zoneId))
})

app.use((_req, res) => {
  res.status(404).json({ error: 'Route not found.' })
})

app.use((_error: unknown, _req: Request, res: Response, _next: NextFunction) => {
  res.status(500).json({ error: 'Internal server error.' })
})

const host = process.env.HOST ?? '127.0.0.1'
const server = app.listen(3001, host, () => {
  console.log(`Taxi API listening at http://${host}:3001`)
})

let shuttingDown = false
function shutdown(): void {
  if (shuttingDown) return
  shuttingDown = true
  console.log('Shutting down the Taxi API.')
  const deadline = setTimeout(() => {
    console.error('Taxi API shutdown exceeded 10 seconds; closing remaining connections.')
    server.closeAllConnections()
    process.exit(1)
  }, 10_000)
  deadline.unref()
  const serverClosed = new Promise<void>((resolve, reject) => {
    server.close((error) => error ? reject(error) : resolve())
  })
  void Promise.all([serverClosed, stopEvents()]).then(async () => {
    await pool.end()
    clearTimeout(deadline)
  }).catch(() => {
    console.error('Taxi API shutdown failed.')
    process.exit(1)
  })
}

process.on('SIGTERM', shutdown)
process.on('SIGINT', shutdown)
