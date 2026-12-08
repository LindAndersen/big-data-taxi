/** Parse a timestamp identifying an instant, never a timezone-free local time. */
export function parseTimestamp(value: string): Date {
  const timestamp = new Date(value)
  if (
    typeof value !== 'string'
    || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,3})?)?(?:Z|[+-]\d{2}:\d{2})$/.test(value)
    || !Number.isFinite(timestamp.getTime())
  ) {
    throw new Error('Expected a timestamp with an explicit UTC offset.')
  }
  // Date parsing normalizes some invalid dates (for example February 30).
  const date = value.slice(0, 10)
  if (new Date(`${date}T00:00:00Z`).toISOString().slice(0, 10) !== date || value.slice(11, 13) === '24') {
    throw new Error('Expected a valid calendar date and time.')
  }
  return timestamp
}

/** Validate an inclusive-start, exclusive-end read range. */
export function validateRange(start: string, end: string): void {
  if (parseTimestamp(start).getTime() >= parseTimestamp(end).getTime()) {
    throw new Error('Start must be before end.')
  }
}

export function validateZoneId(zoneId: number): void {
  if (!Number.isSafeInteger(zoneId) || zoneId <= 0) {
    throw new Error('Zone ID must be a positive integer.')
  }
}

/** Reject counts that cannot be represented exactly as JavaScript numbers. */
export function parseTripCount(value: string | number): number {
  const count = Number(value)
  if (!Number.isSafeInteger(count) || count < 0) {
    throw new Error('Trip count must be a nonnegative safe integer.')
  }
  return count
}

export function validateHour(value: string): void {
  if (parseTimestamp(value).getTime() % 3_600_000 !== 0) {
    throw new Error('Pickup hour must be aligned to a UTC hour boundary.')
  }
}

/** Validate an hourly count and its explicit finalization flag. */
export function validateObservation(
  pickupHour: string,
  tripCount: number,
  isFinal: boolean,
): void {
  validateHour(pickupHour)
  parseTripCount(tripCount)
  if (typeof isFinal !== 'boolean') {
    throw new Error('is_final must be a boolean.')
  }
}

export function validatePredictionCount(value: number): void {
  if (!Number.isFinite(value) || value < 0) {
    throw new Error('Predicted pickups must be a finite nonnegative number.')
  }
}
