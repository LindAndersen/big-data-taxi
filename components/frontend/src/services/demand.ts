import { getDatesInRange, getDayIntervals } from '../lib/time'
import type { DateRange } from '../types/time'
import type { DemandObservation, ZoneHourlyDemand } from '../types/demand'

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

export async function fetchDemand(range: DateRange, signal?: AbortSignal) {
  const intervals = getDatesInRange(range).flatMap(getDayIntervals)
  const query = new URLSearchParams({ start: intervals[0].start, end: intervals[intervals.length - 1].end })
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
  return { intervals, storedDemand, storedPredictions }
}

export function demandAt(
  { intervals, storedDemand, storedPredictions }: Awaited<ReturnType<typeof fetchDemand>>,
  asOf: string,
): ZoneHourlyDemand[] {
  const cutoff = Date.parse(asOf)
  const observations = new Map<string, StoredDemand>()
  const predictions = new Map<string, StoredPrediction>()
  const zones = new Set<number>()
  for (const row of storedDemand) {
    const start = Date.parse(row.pickup_hour)
    if (start > cutoff || (row.is_final && start + 3_600_000 > cutoff)) continue
    observations.set(zoneHourKey(row.zone_id, row.pickup_hour), row)
    zones.add(row.zone_id)
  }
  for (const row of storedPredictions) {
    const issued = Date.parse(row.prediction_as_of)
    if (issued > cutoff || issued > Date.parse(row.pickup_hour)) continue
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
  return zoneHours
}
