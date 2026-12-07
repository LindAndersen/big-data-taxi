import assert from 'node:assert/strict'
import test from 'node:test'
import {
  parseTimestamp, parseTripCount, validateHour, validateObservation,
  validatePredictionCount, validateRange, validateZoneId,
} from './validation.js'

test('timestamps require an explicit offset and preserve the represented instant', () => {
  assert.equal(parseTimestamp('2025-01-15T12:00:00-05:00').toISOString(), '2025-01-15T17:00:00.000Z')
  assert.equal(parseTimestamp('2025-01-15T17:00Z').toISOString(), '2025-01-15T17:00:00.000Z')
  for (const value of ['not-a-date', '2025-01-15T12:00:00', '2025-02-30T12:00:00Z', '2025-01-15T24:00:00Z']) {
    assert.throws(() => parseTimestamp(value))
  }
})

test('ranges must have valid timestamps and a strictly later end', () => {
  validateRange('2025-01-15T12:00:00-05:00', '2025-01-15T18:00:00Z')
  assert.throws(() => validateRange('2025-01-15T17:00Z', '2025-01-15T12:00-05:00'))
  assert.throws(() => validateRange('2025-01-16T00:00Z', '2025-01-15T00:00Z'))
  assert.throws(() => validateRange('not-a-date', '2025-01-15T00:00Z'))
})

test('zone IDs must be positive integers', () => {
  validateZoneId(43)
  for (const value of [0, -1, 1.5, NaN, Infinity]) {
    assert.throws(() => validateZoneId(value))
  }
})

test('trip counts preserve observed zero and reject fractional, negative, or unsafe counts', () => {
  assert.equal(parseTripCount(0), 0)
  assert.equal(parseTripCount('123'), 123)
  for (const value of [-1, 1.5, NaN, Infinity, '9007199254740993']) {
    assert.throws(() => parseTripCount(value))
  }
})

test('pickup hours must be aligned to UTC hour boundaries', () => {
  validateHour('2025-01-15T12:00:00-05:00')
  assert.throws(() => validateHour('2025-01-15T12:01:00-05:00'))
  assert.throws(() => validateHour('2025-01-15T12:00:01-05:00'))
})

test('observations accept partial and finalized counts, including observed zero', () => {
  validateObservation('2025-01-15T16:00Z', 0, true)
  validateObservation('2025-01-15T17:00Z', 0, false)
  validateObservation('2025-01-15T17:00Z', 25, false)
})

test('observations reject invalid counts, hour boundaries, and finalization flags', () => {
  assert.throws(() => validateObservation('2025-01-15T17:00Z', -1, true))
  assert.throws(() => validateObservation('2025-01-15T17:30Z', 25, false))
  assert.throws(() => validateObservation('2025-01-15T17:00Z', 25, 'false' as unknown as boolean))
})

test('predictions retain fractional estimates but reject negative or nonfinite values', () => {
  validatePredictionCount(0)
  validatePredictionCount(123.5)
  for (const value of [-1, NaN, Infinity, -Infinity]) {
    assert.throws(() => validatePredictionCount(value))
  }
})
