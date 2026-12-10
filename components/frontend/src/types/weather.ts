import type { HourlyInterval } from './time'

/** Shared Manhattan conditions, independent of taxi zone selection. */
export interface HourlyWeather {
  interval: HourlyInterval
  issuedAt: string
  temperatureC: number | null
  precipitationMm: number | null
  windSpeedKmh: number | null
}

/** Full-day weather, shared across zones. Coverage remains explicit if hours are missing. */
export interface DailyWeatherSummary {
  temperatureMinC: number | null
  temperatureMaxC: number | null
  precipitationMm: number | null
  meanWindSpeedKmh: number | null
  hourCount: number
  expectedHourCount: number
}
