import { createMockClockService } from '../mocks/clock'
import { createApiDemandService } from './demand'
import { zoneService } from './zones'

// The clock is fixed for the demo; all observations and predictions come from the API.
export const clockService = createMockClockService(import.meta.env.VITE_DEMO_NOW)
export const demandService = createApiDemandService(clockService)
export { weatherService } from './weather'
export { zoneService }
export type { ClockService, DemandService, WeatherService } from './contracts'
export type { ZoneService } from './zones'
