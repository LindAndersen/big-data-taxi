import type { ClockSnapshot, DateRange, HourlyInterval } from './time'

export type DemandObservation =
  | { status: 'complete'; pickups: number }
  | { status: 'partial'; pickups: number }
  | { status: 'unavailable'; pickups: null }

export interface HourlyDemand {
  /** null means the derived All Zones aggregate, never an individual observation. */
  zoneId: number | null
  interval: HourlyInterval
  /** null means no compatible prediction is available; zero is a valid forecast. */
  predictedPickups: number | null
  observation: DemandObservation
}

export interface ZoneHourlyDemand extends HourlyDemand {
  zoneId: number
}

export interface ModelEvaluation {
  sampleCount: number
  totalAbsoluteError: number
  totalActualPickups: number
  totalPredictedPickups: number
  /** Pickups per individual zone-hour; null when there are no eligible samples. */
  mae: number | null
  /** Percentage; null when there are no samples or summed actuals are zero. */
  wape: number | null
}

export interface DemandTotals {
  /** Sum of available predictions; null when none are available. */
  predictedPickups: number | null
  predictedZoneHours: number
  /** Includes partial counts; null means no observations, whereas zero is observed zero. */
  observedPickups: number | null
  completedObservedPickups: number | null
  completedZoneHours: number
  partialZoneHours: number
  unavailableZoneHours: number
}

export interface DailyDemandTotals extends DemandTotals {
  date: string
  /** Individual completed zone-hour evaluation for this calendar date. */
  evaluation: ModelEvaluation
}
export interface ZoneDemandTotals extends DemandTotals {
  zoneId: number
}

export interface DemandSummary extends ClockSnapshot {
  range: DateRange
  zoneCount: number
  totals: DemandTotals
  daily: DailyDemandTotals[]
  /** Ranked by completed actual pickups, with zone ID breaking ties; unknowns last. */
  zones: ZoneDemandTotals[]
  /** Uses completed actuals; null when there are no eligible observations. */
  busiestDay: { date: string; pickups: number } | null
  evaluation: ModelEvaluation
}
