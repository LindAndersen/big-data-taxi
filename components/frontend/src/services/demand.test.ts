import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createApiDemandService } from './demand'
import { createMockClockService } from '../mocks/clock'
import { createApiFetch, demandRows, predictionRows } from '../test/api-fixtures'

const service = createApiDemandService(createMockClockService())
beforeEach(() => vi.stubGlobal('fetch', vi.fn(createApiFetch(null))))
afterEach(() => vi.unstubAllGlobals())

describe('API demand service', () => {
  it('joins historical rows by UTC instant and preserves individual-zone and All Zones values', async () => {
    const all = await service.getHourlyDemand({ date: '2025-01-14', zoneId: null })
    const park = await service.getHourlyDemand({ date: '2025-01-14', zoneId: 43 })
    expect(all.zoneHours).toHaveLength(72)
    expect(all.zoneHours.every((row) => row.observation.status === 'complete')).toBe(true)
    expect(park.zoneHours).toEqual(all.zoneHours.filter((row) => row.zoneId === 43))
    expect(all.hours[0].observation).toEqual({ status: 'complete', pickups: 870 })
    expect(all.hours[0].predictedPickups).toBe(907.5)
    const zero = await service.getHourlyDemand({ date: '2025-01-13', zoneId: 43 })
    expect(zero.hours[3].observation).toEqual({ status: 'complete', pickups: 0 })
  })

  it('preserves published partial counts and exposes future predictions without actuals', async () => {
    const current = await service.getHourlyDemand({ date: '2025-01-15', zoneId: 43 })
    expect(current.hours[11].observation.status).toBe('complete')
    expect(current.hours[12].observation).toEqual({ status: 'partial', pickups: 0 })
    expect(current.hours[13].observation).toEqual({ status: 'unavailable', pickups: null })
    const future = await service.getHourlyDemand({ date: '2025-01-17', zoneId: null })
    expect(future.zoneHours).toHaveLength(72)
    expect(future.zoneHours.every((row) => row.predictedPickups !== null && row.observation.pickups === null)).toBe(true)
    const apiFetch = createApiFetch(null)
    vi.stubGlobal('fetch', vi.fn(async (input) => String(input).startsWith('/api/demand?')
      ? Response.json([{ pickup_hour: '2025-01-15T17:00:00.000Z', zone_id: 43, trip_count: 25, is_final: false }])
      : apiFetch(input)))
    const published = await service.getHourlyDemand({ date: '2025-01-15', zoneId: 43 })
    expect(published.hours[12].observation).toEqual({ status: 'partial', pickups: 25 })
  })

  it('returns empty results for unseeded dates and zones, with missing days left null in range summaries', async () => {
    expect((await service.getHourlyDemand({ date: '2025-01-18', zoneId: null })).zoneHours).toEqual([])
    expect((await service.getHourlyDemand({ date: '2025-01-14', zoneId: 4 })).hours).toEqual([])
    const summary = await service.getSummary({ startDate: '2025-01-12', endDate: '2025-01-14' })
    expect(summary.zoneCount).toBe(3)
    expect(summary.daily[0]).toMatchObject({ predictedPickups: null, observedPickups: null, unavailableZoneHours: 72 })
    expect(summary.evaluation.sampleCount).toBe(144)
    expect((await service.getEvaluation(summary.range)).evaluation).toEqual(summary.evaluation)
  })

  it('selects the latest compatible issuance and leaves an unmatched prediction unavailable', async () => {
    const base = predictionRows[0]
    vi.stubGlobal('fetch', vi.fn(async (input) => Response.json(String(input).startsWith('/api/demand?') ? demandRows.slice(0, 2) : [
      { ...base, prediction_as_of: '2025-01-13T04:30:00Z', predicted_pickups: 10.5 },
      base,
      { ...base, prediction_as_of: '2025-01-13T05:30:00Z', predicted_pickups: 999 },
    ])))
    const result = await service.getHourlyDemand({ date: '2025-01-13', zoneId: null })
    expect(result.zoneHours.find((row) => row.zoneId === 43)?.predictedPickups).toBe(10.5)
    expect(result.zoneHours.find((row) => row.zoneId === 161)?.predictedPickups).toBeNull()
    const summary = await service.getSummary({ startDate: '2025-01-13', endDate: '2025-01-13' })
    expect(summary.evaluation.sampleCount).toBe(1)
    expect(summary.totals.completedZoneHours).toBe(2)
  })

  it('forwards cancellation and rejects API failures rather than generating replacement data', async () => {
    const controller = new AbortController()
    const fetchMock = vi.fn().mockResolvedValue(new Response('', { status: 503 }))
    vi.stubGlobal('fetch', fetchMock)
    await expect(service.getSummary({ startDate: '2025-01-13', endDate: '2025-01-14' }, controller.signal)).rejects.toThrow('(503)')
    expect(fetchMock.mock.calls.every((call) => call[1].signal === controller.signal)).toBe(true)
    controller.abort()
    await expect(service.getHourlyDemand({ date: '2025-01-14', zoneId: null }, controller.signal)).rejects.toMatchObject({ name: 'AbortError' })
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Network unavailable')))
    await expect(service.getHourlyDemand({ date: '2025-01-14', zoneId: null })).rejects.toThrow('Network unavailable')
  })
})
