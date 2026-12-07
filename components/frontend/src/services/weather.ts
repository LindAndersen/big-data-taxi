import { getDayIntervals, TAXI_TIME_ZONE } from '../lib/time'
import type { HourlyWeather } from '../types/weather'
import type { WeatherService } from './contracts'

interface WeatherObservation {
  observed_at: string
  report_type: string
  temperature_c: number | null
  precipitation_mm: number | null
  wind_speed_mps: number | null
  present_weather: string | null
  sky_conditions: string | null
}

export const weatherService: WeatherService = {
  async getHourlyWeather(date, signal) {
    signal?.throwIfAborted()
    const intervals = getDayIntervals(date)
    const query = new URLSearchParams({ start: intervals[0].start, end: intervals[intervals.length - 1].end })
    const response = await fetch(`/api/weather?${query}`, { signal })
    if (!response.ok) throw new Error(`Weather could not be loaded (${response.status}).`)
    const observations: WeatherObservation[] = await response.json()
    signal?.throwIfAborted()

    const hours: HourlyWeather[] = []
    for (const interval of intervals) {
      const report = observations.find((row) => row.report_type === 'FM-15'
        && Date.parse(row.observed_at) >= Date.parse(interval.start)
        && Date.parse(row.observed_at) < Date.parse(interval.end))
      // This initial adapter supports the seed's clear-sky reports only.
      // Missing/incomplete reports stay unavailable; broader NOAA parsing is deferred.
      if (!report || report.sky_conditions?.trim() !== 'CLR' || report.present_weather
        || report.temperature_c === null || report.wind_speed_mps === null || report.precipitation_mm !== 0) continue
      hours.push({
        interval,
        temperatureC: report.temperature_c,
        precipitationMm: report.precipitation_mm,
        windSpeedKmh: report.wind_speed_mps * 3.6,
        condition: 'clear',
      })
    }
    return { date, timeZone: TAXI_TIME_ZONE, hours }
  },
}
