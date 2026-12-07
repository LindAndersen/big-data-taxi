import { getDayIntervals } from '../lib/time'

const now = Date.parse('2025-01-15T12:00:00-05:00')
const intervals = ['2025-01-13', '2025-01-14', '2025-01-15', '2025-01-16', '2025-01-17'].flatMap(getDayIntervals)
const zones = [43, 161, 231]

export const demandRows = intervals.flatMap((interval) => zones.flatMap((zone) => {
  if (Date.parse(interval.start) > now) return []
  const isFinal = Date.parse(interval.end) <= now
  return [{
    pickup_hour: new Date(interval.start).toISOString(), zone_id: zone,
    trip_count: !isFinal || (zone === 43 && interval.date === '2025-01-13' && interval.hour === 3)
      ? 0 : zone * 2 + interval.hour * 3,
    is_final: isFinal,
  }]
}))

export const predictionRows = intervals.flatMap((interval) => zones.map((zone) => ({
  pickup_hour: new Date(interval.start).toISOString(), zone_id: zone,
  prediction_as_of: new Date(Math.min(Date.parse(getDayIntervals(interval.date)[0].start) - 3_600_000, now)).toISOString(),
  predicted_pickups: zone * 2 + interval.hour * 3 + (interval.hour % 2 ? -12.5 : 12.5),
  model_version: 'test-fixture',
})))

export const weatherRows = intervals.map((interval) => ({
  observed_at: new Date(Date.parse(interval.start) + 51 * 60_000).toISOString(),
  report_type: 'FM-15', temperature_c: 3 + interval.hour / 10, precipitation_mm: 0,
  wind_speed_mps: 2, present_weather: null, sky_conditions: 'CLR',
}))

/** Fake the existing HTTP endpoints, never the application service methods. */
export function createApiFetch(geometry: unknown) {
  return async (input: RequestInfo | URL) => {
    const url = new URL(String(input), 'http://localhost')
    if (url.pathname === '/data/manhattan-zones.geojson') return Response.json(geometry)
    const start = Date.parse(url.searchParams.get('start')!)
    const end = Date.parse(url.searchParams.get('end')!)
    const zone = url.searchParams.get('zoneId')
    const inRange = (hour: string) => Date.parse(hour) >= start && Date.parse(hour) < end
    if (url.pathname === '/api/demand') return Response.json(demandRows.filter((row) => inRange(row.pickup_hour) && (zone === null || row.zone_id === Number(zone))))
    if (url.pathname === '/api/predictions') return Response.json(predictionRows.filter((row) => inRange(row.pickup_hour) && (zone === null || row.zone_id === Number(zone))))
    if (url.pathname === '/api/weather') return Response.json(weatherRows.filter((row) => inRange(row.observed_at)))
    return new Response('', { status: 404 })
  }
}
