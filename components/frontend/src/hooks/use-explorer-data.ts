import { useCallback, useMemo } from 'react'
import { useQuery } from '@tanstack/react-query'
import { aggregateHourlyDemand, summarizeDemand } from '../lib/demand-calculations'
import type { ExplorerSelection } from '../lib/explorer'
import { getDailyMapMetric, summarizeDailyWeather, type MapDemandMetric } from '../lib/explorer-daily'
import { getDayIntervals } from '../lib/time'
import { clockService } from '../services'
import { demandAt, fetchDemand } from '../services/demand'
import { fetchWeatherForecasts, weatherAt } from '../services/weather'
import { useZones } from './use-zones'

export function useDemoClock() {
  return useQuery({
    queryKey: ['clock'],
    queryFn: ({ signal }) => clockService.getCurrentTime(signal),
    refetchInterval: 2000,
    retry: 1,
  })
}

/** Fetch one All Zones day; derive the selected series and map values from those same records. */
export function useExplorerData(selection: ExplorerSelection, asOf: string, metric: MapDemandMetric, generation: number) {
  const zones = useZones()
  const { date } = selection
  const demand = useQuery({
    queryKey: ['demand', 'hourly', date, generation],
    queryFn: ({ signal }) => fetchDemand({ startDate: date, endDate: date }, signal),
    select: useCallback((data: Awaited<ReturnType<typeof fetchDemand>>) => demandAt(data, asOf), [asOf]),
    staleTime: Infinity,
    retry: 1,
  })
  const weather = useQuery({
    queryKey: ['weather', 'hourly', selection.date, generation],
    queryFn: ({ signal }) => fetchWeatherForecasts(date, signal),
    select: useCallback((data: Awaited<ReturnType<typeof fetchWeatherForecasts>>) => weatherAt(data, asOf), [asOf]),
    staleTime: Infinity,
    retry: 1,
  })
  const hours = useMemo(() => demand.data
    ? aggregateHourlyDemand(demand.data, selection.zoneId) : [], [demand.data, selection.zoneId])
  const dailySummary = useMemo(() => demand.data
    ? summarizeDemand(demand.data, { startDate: date, endDate: date }, asOf)
    : undefined, [demand.data, date, asOf])
  const observedMetric = useMemo(() => dailySummary ? getDailyMapMetric(dailySummary, 'observed') : undefined, [dailySummary])
  const observedAvailable = !!observedMetric?.values.size
  const effectiveMetric = metric === 'observed' && !observedAvailable ? 'predicted' : metric
  const mapMetric = useMemo(() => !dailySummary ? undefined : effectiveMetric === 'observed' ? observedMetric : getDailyMapMetric(dailySummary, 'predicted'), [dailySummary, effectiveMetric, observedMetric])
  const dailyWeather = useMemo(() => weather.data ? summarizeDailyWeather(weather.data, date) : undefined, [weather.data, date])
  const selectedDaily = selection.zoneId === null ? dailySummary?.totals : dailySummary?.zones.find((zone) => zone.zoneId === selection.zoneId)
  const expectedZoneHours = getDayIntervals(selection.date).length * (selection.zoneId === null ? dailySummary?.zoneCount ?? 0 : 1)
  return {
    zones, demand, weather, hours, mapMetric, observedAvailable, effectiveMetric, selectedDaily, dailyWeather, expectedZoneHours,
    selectedDemand: hours.find((hour) => hour.interval.start === selection.intervalStart),
    selectedWeather: weather.data?.find((hour) => hour.interval.start === selection.intervalStart),
  }
}
