import type { ClockSnapshot } from '../types/time'

export interface ClockService {
  getCurrentTime(signal?: AbortSignal): Promise<ClockSnapshot>
}
