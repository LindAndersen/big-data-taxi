import { pool } from './db.js'
import { parseTripCount, validateObservation, validateRange, validateZoneId } from './validation.js'

export interface HourlyDemand {
  pickup_hour: string
  zone_id: number
  trip_count: number
  is_final: boolean
}

type DemandRow = Omit<HourlyDemand, 'pickup_hour' | 'trip_count'> & {
  pickup_hour: Date
  trip_count: string
}

function toHourlyDemand(row: DemandRow): HourlyDemand {
  return {
    ...row,
    pickup_hour: row.pickup_hour.toISOString(),
    trip_count: parseTripCount(row.trip_count),
  }
}

export async function getHourlyDemand(start: string, end: string, zoneId?: number): Promise<HourlyDemand[]> {
  validateRange(start, end)
  if (zoneId !== undefined) validateZoneId(zoneId)
  const result = await pool.query<DemandRow>(
    `SELECT pickup_hour, zone_id, trip_count, is_final
     FROM hourly_demand
     WHERE pickup_hour >= $1 AND pickup_hour < $2
       AND ($3::integer IS NULL OR zone_id = $3)
     ORDER BY pickup_hour, zone_id`,
    [start, end, zoneId ?? null],
  )
  return result.rows.map(toHourlyDemand)
}

export async function insertHourlyDemand(observation: HourlyDemand): Promise<HourlyDemand> {
  validateZoneId(observation.zone_id)
  validateObservation(observation.pickup_hour, observation.trip_count, observation.is_final)
  const result = await pool.query<DemandRow>(
    `INSERT INTO hourly_demand (pickup_hour, zone_id, trip_count, is_final)
     VALUES ($1, $2, $3, $4)
     RETURNING pickup_hour, zone_id, trip_count, is_final`,
    [observation.pickup_hour, observation.zone_id, observation.trip_count, observation.is_final],
  )
  return toHourlyDemand(result.rows[0])
}
