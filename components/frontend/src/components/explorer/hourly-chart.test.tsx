// @vitest-environment jsdom
import { cloneElement, type ReactElement } from 'react'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { getDayIntervals } from '../../lib/time'
import type { HourlyDemand } from '../../types/demand'
import { HourlyChart } from './hourly-chart'

// Render the real SVG at a known size; jsdom has no container measurements.
vi.mock('recharts', async (original) => {
  const actual = await original<typeof import('recharts')>()
  return { ...actual, ResponsiveContainer: ({ children }: { children: ReactElement<{ width: number; height: number }> }) => cloneElement(children, { width: 700, height: 260 }) }
})

afterEach(cleanup)

function day(date = '2025-01-15'): HourlyDemand[] {
  return getDayIntervals(date).map((interval) => ({
    zoneId: 43, interval, predictedPickups: 20,
    observation: { status: 'unavailable', pickups: null },
  }))
}

function show(hours: HourlyDemand[], selectedIndex: number) {
  return render(<HourlyChart hours={hours} selectedStart={hours[selectedIndex].interval.start} zoneName="Central Park" onSelectHour={() => {}} />)
}

function line(container: HTMLElement, color: string) {
  return container.querySelector(`path.recharts-line-curve[stroke="${color}"]`)?.getAttribute('d') ?? ''
}

function vertices(path: string) {
  return [...path.matchAll(/[ML](-?[\d.]+),(-?[\d.]+)/g)].map((match) => ({ x: Number(match[1]), y: Number(match[2]) }))
}

describe('hourly chart interval geometry', () => {
  it('extends completed observations through noon and aligns the noon band to 12:00–13:00', () => {
    const hours = day()
    for (let index = 0; index < 12; index++) hours[index].observation = { status: 'complete', pickups: 10 + index }
    hours[12].observation = { status: 'partial', pickups: 0 }
    const { container } = show(hours, 12)
    const actual = vertices(line(container, '#f28b38'))
    // Plot bounds are x=52..684. Noon is its midpoint, not the 11:00 point.
    expect(actual[0].x).toBeCloseTo(52 + 632 / 24, 2)
    expect(actual.at(-1)?.x).toBe(368)
    expect(actual).toHaveLength(12)
    expect(actual.at(-1)!.y).toBeLessThan(actual.at(-2)!.y)
    const noon = screen.getByRole('button', { name: 'Select 12:00–13:00 (UTC-05:00)' })
    expect(noon.getAttribute('aria-pressed')).toBe('true')
    expect(Array.from(noon.parentElement!.children).indexOf(noon)).toBe(12)
    expect(noon.parentElement!.style.gridTemplateColumns).toBe('repeat(24, minmax(0, 1fr))')
    const label = Array.from(container.querySelectorAll('text')).find((text) => text.textContent === '12')!
    expect(Number(label.getAttribute('x'))).toBe(368)
    // Both lines share interval-end positions; the partial marker is at 12:30.
    expect(vertices(line(container, '#1b7b69')).slice(0, 12).map((point) => point.x)).toEqual(actual.map((point) => point.x))
    const marker = container.querySelector('.recharts-line-dot')!
    expect(Number(marker.getAttribute('cx'))).toBeCloseTo(52 + 632 * 12.5 / 24, 2)
  })

  it('connects consecutive values with straight lines and keeps missing hours as gaps in both series', () => {
    const hours = day()
    for (const hour of hours) hour.predictedPickups = null
    for (const [index, count] of [[10, 0], [11, 10], [13, 25], [14, 30]]) {
      hours[index].observation = { status: 'complete', pickups: count }
      hours[index].predictedPickups = count
    }
    const { container } = show(hours, 11)
    for (const color of ['#f28b38', '#1b7b69']) {
      const path = line(container, color)
      const points = vertices(path)
      expect(path.match(/[A-Za-z]/g)).toEqual(['M', 'L', 'M', 'L'])
      expect(points).toHaveLength(4)
      for (const [index, boundary] of [11, 12, 14, 15].entries()) {
        expect(points[index].x).toBeCloseTo(52 + 632 * boundary / 24, 2)
      }
      expect(points[0].y).toBeGreaterThan(points[1].y)
    }
  })

  it.each(['2025-01-15', '2025-03-09', '2025-11-02'])('ends the last interval at next midnight on %s, including DST days', (date) => {
    const hours = day(date)
    hours.at(-2)!.observation = { status: 'complete', pickups: 5 }
    hours.at(-1)!.observation = { status: 'complete', pickups: 10 }
    const { container } = show(hours, hours.length - 1)
    const points = vertices(line(container, '#f28b38'))
    expect(points[0].x).toBeCloseTo(52 + 632 * (hours.length - 1) / hours.length, 2)
    expect(points.at(-1)?.x).toBe(684)
    const last = screen.getByRole('button', { name: /^Select 23:00–00:00/ })
    expect(last.getAttribute('aria-pressed')).toBe('true')
    expect(screen.getAllByRole('button', { name: /^Select \d/ })).toHaveLength(hours.length)
    if (hours.length === 25) {
      const repeated = Array.from(container.querySelectorAll('text')).filter((text) => /^01[ab]$/.test(text.textContent ?? ''))
      expect(repeated.map((text) => text.textContent)).toEqual(['01a', '01b'])
      expect(Number(repeated[1].getAttribute('x')) - Number(repeated[0].getAttribute('x'))).toBeCloseTo(632 / 25, 2)
    }
  })
})
