import { pool } from '../src/db.js'

const simulatedNow = new Date('2025-01-15T12:00:00-05:00')
const hourMs = 3_600_000
// These five January days use EST throughout. Start two days before today at midnight.
const firstHour = simulatedNow.getTime() - (2 * 24 + 12) * hourMs
const zones = [
  { id: 43, volume: 80 },
  { id: 161, volume: 600 },
  { id: 231, volume: 200 },
]
const hourlyProfile = [
  0.12, 0.08, 0.06, 0.05, 0.08, 0.18, 0.45, 0.85,
  1.1, 0.9, 0.7, 0.8, 0.95, 0.9, 0.85, 0.95,
  1.25, 1.4, 1.2, 0.95, 0.7, 0.5, 0.3, 0.2,
]

async function seed(): Promise<void> {
  let insertedDemand = 0
  let insertedPredictions = 0
  let insertedWeather = 0

  for (let day = 0; day < 5; day++) {
    const dayStart = firstHour + day * 24 * hourMs
    // Historical predictions precede that day; future predictions are already
    // available at the fixed simulated noon, before any of their target hours.
    const issuedAt = new Date(Math.min(dayStart - hourMs, simulatedNow.getTime())).toISOString()

    for (let hour = 0; hour < 24; hour++) {
      const start = dayStart + hour * hourMs
      const pickupHour = new Date(start).toISOString()
      const end = start + hourMs

      for (const zone of zones) {
        const baseline = zone.volume * hourlyProfile[hour] * (1 + day * 0.03)

        if (start <= simulatedNow.getTime()) {
          const isFinal = end <= simulatedNow.getTime()
          // Include one completed zero; the just-started current hour is also
          // zero, but remains partial. Future hours have no observation row.
          const count = !isFinal || (day === 0 && hour === 3 && zone.id === 43)
            ? 0
            : Math.max(0, Math.round(baseline + (day + hour + zone.id) % 9 - 4))
          const result = await pool.query(
            `INSERT INTO hourly_demand (pickup_hour, zone_id, trip_count, is_final)
             VALUES ($1, $2, $3, $4)
             ON CONFLICT (pickup_hour, zone_id) DO NOTHING`,
            [pickupHour, zone.id, count, isFinal],
          )
          insertedDemand += result.rowCount ?? 0
        }

        const errorFactor = (day + hour + zone.id) % 2 === 0 ? 0.92 : 1.1
        const prediction = Math.round(baseline * errorFactor) + 0.5
        const result = await pool.query(
          `INSERT INTO demand_predictions (pickup_hour, zone_id, prediction_as_of, model_version, predicted_pickups)
           VALUES ($1, $2, $3, $4, $5)
           ON CONFLICT (pickup_hour, zone_id, prediction_as_of) DO NOTHING`,
          [pickupHour, zone.id, issuedAt, 'fictional-five-day-demo', prediction],
        )
        insertedPredictions += result.rowCount ?? 0
      }

      // One fictional clear-sky FM-15 report per elapsed hour, including future
      // hours under the perfect-weather assumption. Measurements use metric units.
      const temperature = Math.round((3 + 4 * Math.sin((hour - 8) * Math.PI / 12) + day * 0.4) * 10) / 10
      const windSpeed = Math.round((1.5 + (hour + day) % 6 * 0.4) * 10) / 10
      const result = await pool.query(
        `INSERT INTO weather_observations (
           observed_at, report_type, temperature_c, precipitation_mm,
           relative_humidity_pct, wind_speed_mps, present_weather, sky_conditions
         ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
         ON CONFLICT (observed_at, report_type) DO NOTHING`,
        [new Date(start + 51 * 60_000).toISOString(), 'FM-15', temperature, 0,
          60 + (day + hour) % 15, windSpeed, null, 'CLR'],
      )
      insertedWeather += result.rowCount ?? 0
    }
  }

  console.log(`Simulated current time: ${simulatedNow.toISOString()} (2025-01-15 12:00 New York)`)
  console.log(`Inserted ${insertedDemand} demand observations, ${insertedPredictions} predictions, ${insertedWeather} weather reports.`)
  console.log('Existing keys were skipped without updating their values.')
}

try {
  await seed()
} finally {
  await pool.end()
}
