import { Droplets, Thermometer, Wind } from 'lucide-react'
import { TAXI_TIME_ZONE } from '../../lib/time'
import type { DailyWeatherSummary, HourlyWeather } from '../../types/weather'
import { Button } from '../ui/button'

const issueTime = new Intl.DateTimeFormat('en-US', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: TAXI_TIME_ZONE,
})
const format = (value: number, unit: string) => `${value.toLocaleString('en-US', { maximumFractionDigits: 1 })} ${unit}`
const measure = (value: number | null, unit: string) => value === null ? '—' : format(value, unit)

type WeatherInformationProps = {
  status: 'pending' | 'error' | 'empty' | 'ready'
  onRetry: () => void
} & ({ mode: 'hourly'; weather?: HourlyWeather } | { mode: 'daily'; weather?: DailyWeatherSummary })

export function WeatherInformation(props: WeatherInformationProps) {
  const { status, onRetry, weather } = props
  const hourly = props.mode === 'hourly' ? props.weather : undefined
  const daily = props.mode === 'daily' ? props.weather : undefined
  const temperature = hourly ? measure(hourly.temperatureC, '°C')
    : daily?.temperatureMinC != null && daily.temperatureMaxC !== null
      ? `${format(daily.temperatureMinC, '°C')} to ${format(daily.temperatureMaxC, '°C')}` : '—'

  return <div className="mt-5 border-t border-border pt-4">
    <h3 className="text-xs font-semibold">Manhattan weather forecast</h3>
    {daily && <p className="mt-1 text-[10px] text-muted-foreground">{daily.hourCount !== daily.expectedHourCount ? `Partial forecast coverage · ${daily.hourCount}/${daily.expectedHourCount} hours` : 'Full-day forecast summary'}</p>}
    {status === 'pending' && <p role="status" className="mt-3 text-xs text-muted-foreground">Loading forecast…</p>}
    {status === 'error' && <div role="alert" className="mt-3 text-xs text-muted-foreground"><p>Weather could not be loaded.</p><Button variant="outline" size="sm" className="mt-2" onClick={onRetry}>Retry weather</Button></div>}
    {status === 'empty' && <p role="status" className="mt-3 text-xs text-muted-foreground">No forecast was available at this simulation time.</p>}
    {status === 'ready' && weather && <>
      {hourly && <p className="mt-2 text-[10px] text-muted-foreground">Available {issueTime.format(new Date(hourly.issuedAt))} New York time</p>}
      <dl className="mt-3 space-y-3 text-xs">
        <div className="flex items-center justify-between gap-2"><dt className="flex items-center gap-1.5 text-muted-foreground"><Thermometer className="size-3.5" />{daily ? 'Temperature range' : 'Temperature'}</dt><dd className="font-medium tabular-nums">{temperature}</dd></div>
        <div className="flex items-center justify-between gap-2"><dt className="flex items-center gap-1.5 text-muted-foreground"><Droplets className="size-3.5" />{daily ? 'Total precipitation' : 'Precipitation'}</dt><dd className="font-medium tabular-nums">{measure(weather.precipitationMm, 'mm')}</dd></div>
        <div className="flex items-center justify-between gap-2"><dt className="flex items-center gap-1.5 text-muted-foreground"><Wind className="size-3.5" />{daily ? 'Mean wind speed' : 'Wind speed'}</dt><dd className="font-medium tabular-nums">{measure(hourly ? hourly.windSpeedKmh : daily?.meanWindSpeedKmh ?? null, 'km/h')}</dd></div>
      </dl>
    </>}
    <p className="mt-3 text-[10px] leading-relaxed text-muted-foreground">Central Park forecast, shared across Manhattan zones.</p>
  </div>
}
