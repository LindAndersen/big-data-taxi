import { aggregateHourlyDemand, calculateEvaluation, summarizeDemand } from '../lib/demand-calculations'
import { getDatesInRange, getDayIntervals } from '../lib/time'
import type { DateRange } from '../types/time'
import type { DemandObservation, ZoneHourlyDemand } from '../types/demand'
import type { ClockService, DemandService } from './contracts'

interface StoredDemand {
  pickup_hour: string
  zone_id: number
  trip_count: number
  is_final: boolean
}

interface StoredPrediction {
  pickup_hour: string
  zone_id: number
  prediction_as_of: string
  predicted_pickups: number
}

// Match instants rather than timestamp spelling or repeated New York wall hours.
function zoneHourKey(zoneId: number, hour: string): string {
  return `${zoneId}/${Date.parse(hour)}`
}

export function createApiDemandService(clockService: ClockService): DemandService {
  async function loadZoneHours(range: DateRange, signal?: AbortSignal, zoneId?: number) {
    signal?.throwIfAborted()
    const intervals = getDatesInRange(range).flatMap(getDayIntervals)
    const clock = await clockService.getCurrentTime(signal)
    const asOf = Date.parse(clock.asOf)
    const query = new URLSearchParams({ start: intervals[0].start, end: intervals[intervals.length - 1].end })
    if (zoneId !== undefined) query.set('zoneId', String(zoneId))
    const [demandResponse, predictionResponse] = await Promise.all([
      fetch(`/api/demand?${query}`, { signal }),
      fetch(`/api/predictions?${query}`, { signal }),
    ])
    if (!demandResponse.ok) throw new Error(`Demand could not be loaded (${demandResponse.status}).`)
    if (!predictionResponse.ok) throw new Error(`Predictions could not be loaded (${predictionResponse.status}).`)
    const [storedDemand, storedPredictions]: [StoredDemand[], StoredPrediction[]] = await Promise.all([
      demandResponse.json(), predictionResponse.json(),
    ])
    signal?.throwIfAborted()

    const observations = new Map<string, StoredDemand>()
    const predictions = new Map<string, StoredPrediction>()
    const zones = new Set<number>()
    for (const row of storedDemand) {
      if (row.is_final && Date.parse(row.pickup_hour) + 3_600_000 > asOf) continue
      observations.set(zoneHourKey(row.zone_id, row.pickup_hour), row)
      zones.add(row.zone_id)
    }
    for (const row of storedPredictions) {
      const issued = Date.parse(row.prediction_as_of)
      if (issued > asOf || issued > Date.parse(row.pickup_hour)) continue
      const key = zoneHourKey(row.zone_id, row.pickup_hour)
      const previous = predictions.get(key)
      if (!previous || issued > Date.parse(previous.prediction_as_of)) predictions.set(key, row)
      zones.add(row.zone_id)
    }

    const zoneHours: ZoneHourlyDemand[] = []
    const zoneIds = [...zones].sort((a, b) => a - b)
    for (const interval of intervals) {
      for (const id of zoneIds) {
        const key = zoneHourKey(id, interval.start)
        const row = observations.get(key)
        const observation: DemandObservation = !row ? { status: 'unavailable', pickups: null }
          : row.is_final ? { status: 'complete', pickups: row.trip_count }
            : { status: 'partial', pickups: row.trip_count }
        zoneHours.push({ zoneId: id, interval, observation, predictedPickups: predictions.get(key)?.predicted_pickups ?? null })
      }
    }
    return { zoneHours, clock }
  }

  return {
    async getHourlyDemand(request, signal) {
      const { zoneHours, clock } = await loadZoneHours(
        { startDate: request.date, endDate: request.date }, signal, request.zoneId ?? undefined,
      )
      return { ...request, ...clock, zoneHours, hours: aggregateHourlyDemand(zoneHours, request.zoneId) }
    },
    async getSummary(range, signal) {
      const { zoneHours, clock } = await loadZoneHours(range, signal)
      return summarizeDemand(zoneHours, range, clock.asOf)
    },
    async getEvaluation(range, signal) {
      const { zoneHours, clock } = await loadZoneHours(range, signal)
      return { range: { ...range }, ...clock, evaluation: calculateEvaluation(zoneHours, clock.asOf) }
    },
  }
}
