import type { ClockSnapshot } from '../types/time'

export interface SimulationSnapshot extends ClockSnapshot {
  running: boolean
  speed: number
  generation: number
}

export async function getSimulation(signal?: AbortSignal): Promise<SimulationSnapshot> {
  const response = await fetch('/api/simulation', { signal })
  if (!response.ok) throw new Error('Simulation clock is unavailable.')
  return response.json()
}

export async function updateSimulation(update: Partial<Pick<SimulationSnapshot, 'running' | 'speed'>>): Promise<SimulationSnapshot> {
  const response = await fetch('/api/simulation', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(update),
  })
  if (!response.ok) throw new Error('Simulation controls could not be updated.')
  return response.json()
}

export async function resetSimulation(): Promise<SimulationSnapshot> {
  const response = await fetch('/api/simulation/reset', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirm: true }),
  })
  if (!response.ok) throw new Error('The simulation could not be reset.')
  return response.json()
}
