import { Temporal } from '@js-temporal/polyfill'
import type {
  DemandObservation, DemandSummary, DemandTotals, HourlyDemand, ModelEvaluation, ZoneDemandTotals,
} from '../types/demand'
import type { DateRange, HourlyInterval } from '../types/time'
import { getDatesInRange, TAXI_TIME_ZONE } from './time'

interface HourGroup {
  interval: HourlyInterval
  predicted: number | null
  observed: number
  count: number
  available: number
  completed: number
}

/** Aggregate only individual zone rows, grouping by instant rather than repeated wall-clock hours. */
export function aggregateHourlyDemand(records: Iterable<HourlyDemand>, zoneId: number | null = null): HourlyDemand[] {
  const groups = new Map<string, HourGroup>()
  for (const record of records) {
    if (record.zoneId === null || (zoneId !== null && record.zoneId !== zoneId)) continue
    let group = groups.get(record.interval.start)
    if (!group) {
      group = { interval: record.interval, predicted: 0, observed: 0, count: 0, available: 0, completed: 0 }
      groups.set(record.interval.start, group)
    }
    group.count += 1
    // An All Zones forecast is only comparable when every contributing zone
    // has a forecast. Keep incomplete chart aggregates unavailable.
    group.predicted = group.predicted === null || record.predictedPickups === null
      ? null : group.predicted + record.predictedPickups
    const observation = record.observation
    if (observation.status !== 'unavailable') {
      group.available += 1
      group.observed += observation.pickups
      if (observation.status === 'complete') group.completed += 1
    }
  }
  return [...groups.values()]
    .sort((a, b) => Date.parse(a.interval.start) - Date.parse(b.interval.start))
    .map((group) => {
      let observation: DemandObservation = { status: 'unavailable', pickups: null }
      if (group.available > 0) {
        observation = group.completed === group.count
          ? { status: 'complete', pickups: group.observed }
          : { status: 'partial', pickups: group.observed }
      }
      return { zoneId, interval: group.interval, predictedPickups: group.predicted, observation }
    })
}

type EvaluationSums = Omit<ModelEvaluation, 'mae' | 'wape'>

function emptyEvaluation(): EvaluationSums {
  return { sampleCount: 0, totalAbsoluteError: 0, totalActualPickups: 0, totalPredictedPickups: 0 }
}

/** Completed actuals remain eligible for totals/rankings without a prediction. */
function isCompleted(record: HourlyDemand, asOfMs: number): boolean {
  return record.zoneId !== null && record.observation.status === 'complete' && Date.parse(record.interval.end) <= asOfMs
}

function addEvaluation(sums: EvaluationSums, record: HourlyDemand, asOfMs: number): void {
  if (!isCompleted(record, asOfMs) || record.observation.status !== 'complete' || record.predictedPickups === null) return
  sums.sampleCount += 1
  sums.totalAbsoluteError += Math.abs(record.observation.pickups - record.predictedPickups)
  sums.totalActualPickups += record.observation.pickups
  sums.totalPredictedPickups += record.predictedPickups
}

function finishEvaluation(sums: EvaluationSums): ModelEvaluation {
  return {
    ...sums,
    mae: sums.sampleCount > 0 ? sums.totalAbsoluteError / sums.sampleCount : null,
    wape: sums.sampleCount > 0 && sums.totalActualPickups > 0
      ? sums.totalAbsoluteError / sums.totalActualPickups * 100
      : null,
  }
}

/** Evaluate individual, completed zone-hours; All Zones rows and incomplete actuals are excluded. */
export function calculateEvaluation(records: Iterable<HourlyDemand>, asOf: string): ModelEvaluation {
  const asOfMs = Temporal.Instant.from(asOf).epochMilliseconds
  const sums = emptyEvaluation()
  for (const record of records) addEvaluation(sums, record, asOfMs)
  return finishEvaluation(sums)
}

function emptyTotals(): DemandTotals {
  return {
    predictedPickups: null,
    predictedZoneHours: 0,
    observedPickups: null,
    completedObservedPickups: null,
    completedZoneHours: 0,
    partialZoneHours: 0,
    unavailableZoneHours: 0,
  }
}

/** Coverage is measured against the supplied individual zone-hour records. */
export function hasCompletePredictions(totals: DemandTotals): boolean {
  return totals.predictedPickups !== null && totals.predictedZoneHours
    === totals.completedZoneHours + totals.partialZoneHours + totals.unavailableZoneHours
}

/** Include partial actual counts in observed totals, while keeping comparable completed totals separate. */
function addTotals(totals: DemandTotals, record: HourlyDemand, asOfMs: number): void {
  if (record.predictedPickups !== null) {
    totals.predictedPickups = (totals.predictedPickups ?? 0) + record.predictedPickups
    totals.predictedZoneHours += 1
  }
  if (isCompleted(record, asOfMs) && record.observation.status === 'complete') {
    totals.observedPickups = (totals.observedPickups ?? 0) + record.observation.pickups
    totals.completedObservedPickups = (totals.completedObservedPickups ?? 0) + record.observation.pickups
    totals.completedZoneHours += 1
  } else if (record.observation.status === 'partial' && Date.parse(record.interval.start) <= asOfMs) {
    totals.observedPickups = (totals.observedPickups ?? 0) + record.observation.pickups
    totals.partialZoneHours += 1
  } else {
    totals.unavailableZoneHours += 1
  }
}

/** Sum available predictions and observations, tracking their coverage separately. */
export function summarizeDemand(records: Iterable<HourlyDemand>, range: DateRange, asOf: string): DemandSummary {
  const dates = getDatesInRange(range)
  const instant = Temporal.Instant.from(asOf)
  const asOfMs = instant.epochMilliseconds
  const daily = new Map(dates.map((date) => [date, { date, ...emptyTotals() }]))
  const dailyEvaluation = new Map(dates.map((date) => [date, emptyEvaluation()]))
  const zones = new Map<number, ZoneDemandTotals>()
  const totals = emptyTotals()
  const evaluation = emptyEvaluation()
  for (const record of records) {
    if (record.zoneId === null) continue
    const day = daily.get(record.interval.date)
    if (!day) continue
    let zone = zones.get(record.zoneId)
    if (!zone) {
      zone = { zoneId: record.zoneId, ...emptyTotals() }
      zones.set(record.zoneId, zone)
    }
    addTotals(totals, record, asOfMs)
    addTotals(day, record, asOfMs)
    addTotals(zone, record, asOfMs)
    addEvaluation(evaluation, record, asOfMs)
    addEvaluation(dailyEvaluation.get(record.interval.date)!, record, asOfMs)
  }
  const days = [...daily.values()].map((day) => ({ ...day, evaluation: finishEvaluation(dailyEvaluation.get(day.date)!) }))
  let busiestDay: DemandSummary['busiestDay'] = null
  for (const day of days) {
    if (day.completedObservedPickups !== null
      && (busiestDay === null || day.completedObservedPickups > busiestDay.pickups)) {
      busiestDay = { date: day.date, pickups: day.completedObservedPickups }
    }
  }
  const rankedZones = [...zones.values()].sort((a, b) => {
    if (a.completedObservedPickups === null && b.completedObservedPickups !== null) return 1
    if (b.completedObservedPickups === null && a.completedObservedPickups !== null) return -1
    return (b.completedObservedPickups ?? 0) - (a.completedObservedPickups ?? 0) || a.zoneId - b.zoneId
  })
  return {
    range: { ...range },
    asOf: instant.toString(),
    timeZone: TAXI_TIME_ZONE,
    zoneCount: zones.size,
    totals,
    daily: days,
    zones: rankedZones,
    busiestDay,
    evaluation: finishEvaluation(evaluation),
  }
}
