import { getDayIntervals } from '../lib/time'
import type { HourlyWeather } from '../types/weather'

interface WeatherForecast {
  valid_hour: string
  issued_at: string
  temperature: number | null
  precipitation: number | null
  wind_speed: number | null
}

export async function fetchWeatherForecasts(date: string, signal?: AbortSignal) {
  const intervals = getDayIntervals(date)
  const query = new URLSearchParams({ start: intervals[0].start, end: intervals[intervals.length - 1].end })
  const response = await fetch(`/api/weather/forecasts?${query}`, { signal })
  if (!response.ok) throw new Error(`Weather forecasts could not be loaded (${response.status}).`)
  const forecasts: WeatherForecast[] = await response.json()
  signal?.throwIfAborted()
  return { intervals, forecasts }
}

export function weatherAt(
  { intervals, forecasts }: Awaited<ReturnType<typeof fetchWeatherForecasts>>,
  asOf: string,
): HourlyWeather[] {
  const cutoff = Date.parse(asOf)
  const latest = new Map<number, WeatherForecast>()
  for (const forecast of forecasts) {
    const target = Date.parse(forecast.valid_hour)
    const issue = Date.parse(forecast.issued_at)
    if (issue > cutoff || issue > target) continue
    const previous = latest.get(target)
    if (!previous || issue > Date.parse(previous.issued_at)) latest.set(target, forecast)
  }
  const hours: HourlyWeather[] = []
  for (const interval of intervals) {
    const forecast = latest.get(Date.parse(interval.start))
    if (forecast) hours.push({
      interval,
      issuedAt: forecast.issued_at,
      temperatureC: forecast.temperature,
      precipitationMm: forecast.precipitation,
      windSpeedKmh: forecast.wind_speed,
    })
  }
  return hours
}
