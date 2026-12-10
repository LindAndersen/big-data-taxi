import { pool } from './db.js'
import { parseTimestamp, validateRange } from './validation.js'

export interface WeatherObservation {
  observed_at: string
  report_type: string
  temperature_c: number | null
  precipitation_mm: number | null
  relative_humidity_pct: number | null
  wind_speed_mps: number | null
  present_weather: string | null
  sky_conditions: string | null
}

type WeatherRow = Omit<WeatherObservation, 'observed_at'> & { observed_at: Date }

function toWeatherObservation(row: WeatherRow): WeatherObservation {
  return { ...row, observed_at: row.observed_at.toISOString() }
}

export async function getWeatherObservations(start: string, end: string): Promise<WeatherObservation[]> {
  validateRange(start, end)
  const result = await pool.query<WeatherRow>(
    `SELECT observed_at, report_type, temperature_c, precipitation_mm,
            relative_humidity_pct, wind_speed_mps, present_weather, sky_conditions
     FROM weather_observations
     WHERE observed_at >= $1 AND observed_at < $2
     ORDER BY observed_at, report_type`,
    [start, end],
  )
  return result.rows.map(toWeatherObservation)
}

interface WeatherForecastRow {
  valid_hour: Date
  issued_at: Date
  temperature: number | null
  precipitation: number | null
  wind_speed: number | null
}

export async function getWeatherForecasts(start: string, end: string) {
  validateRange(start, end)
  const result = await pool.query<WeatherForecastRow>(
    `SELECT valid_hour, issued_at, temperature, precipitation, wind_speed
     FROM public.ml_ready_weather_forecasts
     WHERE valid_hour >= $1 AND valid_hour < $2 AND issued_at <= valid_hour
     ORDER BY valid_hour, issued_at`,
    [start, end],
  )
  return result.rows.map((row) => ({
    ...row, valid_hour: row.valid_hour.toISOString(), issued_at: row.issued_at.toISOString(),
  }))
}

export async function insertWeatherObservation(observation: WeatherObservation): Promise<WeatherObservation> {
  parseTimestamp(observation.observed_at)
  const result = await pool.query<WeatherRow>(
    `INSERT INTO weather_observations (
       observed_at, report_type, temperature_c, precipitation_mm,
       relative_humidity_pct, wind_speed_mps, present_weather, sky_conditions
     ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
     RETURNING observed_at, report_type, temperature_c, precipitation_mm,
               relative_humidity_pct, wind_speed_mps, present_weather, sky_conditions`,
    [observation.observed_at, observation.report_type, observation.temperature_c, observation.precipitation_mm,
      observation.relative_humidity_pct, observation.wind_speed_mps, observation.present_weather, observation.sky_conditions],
  )
  return toWeatherObservation(result.rows[0])
}
