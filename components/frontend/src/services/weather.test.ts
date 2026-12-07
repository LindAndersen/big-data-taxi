import { afterEach, describe, expect, it, vi } from 'vitest'
import { getDayIntervals } from '../lib/time'
import { weatherService } from './weather'

const report = {
  observed_at: '2025-01-15T05:51:00Z', report_type: 'FM-15',
  temperature_c: 3, precipitation_mm: 0, wind_speed_mps: 2,
  present_weather: null, sky_conditions: 'CLR',
}

afterEach(() => vi.unstubAllGlobals())

describe('API weather service', () => {
  it.each(['2025-01-15', '2025-03-09', '2025-11-02'])('maps stored measurements using the New York day bounds for %s', async (date) => {
    const intervals = getDayIntervals(date)
    const observed = { ...report, observed_at: new Date(Date.parse(intervals[0].start) + 51 * 60_000).toISOString() }
    const fetchMock = vi.fn().mockResolvedValue(Response.json([observed]))
    vi.stubGlobal('fetch', fetchMock)
    const result = await weatherService.getHourlyWeather(date)
    const request = new URL(fetchMock.mock.calls[0][0], 'http://localhost')
    expect(request.pathname).toBe('/api/weather')
    expect(request.searchParams.get('start')).toBe(intervals[0].start)
    expect(request.searchParams.get('end')).toBe(intervals[intervals.length - 1].end)
    expect(result).toEqual({ date, timeZone: 'America/New_York', hours: [{
      interval: intervals[0], temperatureC: 3, precipitationMm: 0, windSpeedKmh: 7.2, condition: 'clear',
    }] })
  })

  it('leaves absent, incomplete, and unsupported hourly reports unavailable', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json([
      report,
      { ...report, observed_at: '2025-01-15T06:51:00Z', temperature_c: null },
      { ...report, observed_at: '2025-01-15T07:51:00Z', report_type: 'FM-16' },
      { ...report, observed_at: '2025-01-15T08:51:00Z', sky_conditions: 'OVC' },
    ])))
    expect((await weatherService.getHourlyWeather('2025-01-15')).hours).toHaveLength(1)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json([])))
    expect((await weatherService.getHourlyWeather('2025-01-16')).hours).toEqual([])
  })

  it('reports HTTP and network failures without substituting mock weather', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('', { status: 503 })))
    await expect(weatherService.getHourlyWeather('2025-01-15')).rejects.toThrow('(503)')
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('Network unavailable')))
    await expect(weatherService.getHourlyWeather('2025-01-15')).rejects.toThrow('Network unavailable')
  })

  it('forwards cancellation and rejects an already cancelled request', async () => {
    const controller = new AbortController()
    const fetchMock = vi.fn().mockResolvedValue(Response.json([report]))
    vi.stubGlobal('fetch', fetchMock)
    await weatherService.getHourlyWeather('2025-01-15', controller.signal)
    expect(fetchMock.mock.calls[0][1]).toEqual({ signal: controller.signal })
    controller.abort()
    await expect(weatherService.getHourlyWeather('2025-01-15', controller.signal)).rejects.toMatchObject({ name: 'AbortError' })
  })

  it('propagates cancellation while a request is in flight', async () => {
    const controller = new AbortController()
    vi.stubGlobal('fetch', vi.fn((_url, { signal }: RequestInit) => new Promise((_resolve, reject) => {
      signal?.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), { once: true })
    })))
    const request = weatherService.getHourlyWeather('2025-01-15', controller.signal)
    controller.abort()
    await expect(request).rejects.toMatchObject({ name: 'AbortError' })
  })
})
