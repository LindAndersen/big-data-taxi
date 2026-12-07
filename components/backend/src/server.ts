import express from 'express'
import type { NextFunction, Request, Response } from 'express'
import { getHourlyDemand } from './demand.js'
import { getWeatherObservations } from './weather.js'
import { getPredictions } from './predictions.js'
import { validateRange, validateZoneId } from './validation.js'

const app = express()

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

app.listen(3001, '127.0.0.1', () => {
  console.log('Taxi API listening at http://127.0.0.1:3001')
})
