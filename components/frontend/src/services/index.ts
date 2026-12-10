import { getSimulation } from './simulation'
import { zoneService } from './zones'

export const clockService = { getCurrentTime: getSimulation }
export { zoneService }
export type { ClockService } from './contracts'
export type { ZoneService } from './zones'
