import { pool } from './db.js'
import { parseTimestamp, validateHour, validatePredictionCount, validateRange, validateZoneId } from './validation.js'

export interface Prediction {
  pickup_hour: string
  zone_id: number
  prediction_as_of: string
  model_version: string
  predicted_pickups: number
}

type PredictionRow = Omit<Prediction, 'pickup_hour' | 'prediction_as_of'> & {
  pickup_hour: Date
  prediction_as_of: Date
}

function toPrediction(row: PredictionRow): Prediction {
  return { ...row, pickup_hour: row.pickup_hour.toISOString(), prediction_as_of: row.prediction_as_of.toISOString() }
}

export async function getPredictions(start: string, end: string, zoneId?: number): Promise<Prediction[]> {
  validateRange(start, end)
  if (zoneId !== undefined) validateZoneId(zoneId)
  const result = await pool.query<PredictionRow>(
    `SELECT pickup_hour, zone_id, prediction_as_of, model_version, predicted_pickups
     FROM demand_predictions
     WHERE pickup_hour >= $1 AND pickup_hour < $2
       AND ($3::integer IS NULL OR zone_id = $3)
     ORDER BY pickup_hour, zone_id, prediction_as_of`,
    [start, end, zoneId ?? null],
  )
  return result.rows.map(toPrediction)
}

export async function insertPrediction(prediction: Prediction): Promise<Prediction> {
  validateHour(prediction.pickup_hour)
  validateZoneId(prediction.zone_id)
  parseTimestamp(prediction.prediction_as_of)
  validatePredictionCount(prediction.predicted_pickups)
  const result = await pool.query<PredictionRow>(
    `INSERT INTO demand_predictions (pickup_hour, zone_id, prediction_as_of, model_version, predicted_pickups)
     VALUES ($1, $2, $3, $4, $5)
     RETURNING pickup_hour, zone_id, prediction_as_of, model_version, predicted_pickups`,
    [prediction.pickup_hour, prediction.zone_id, prediction.prediction_as_of, prediction.model_version, prediction.predicted_pickups],
  )
  return toPrediction(result.rows[0])
}
