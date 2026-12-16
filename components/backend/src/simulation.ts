import type { Request, Response } from 'express'
import { pool } from './db.js'

const currentTime = `simulated_at + CASE WHEN running
  THEN (statement_timestamp() - anchored_at) * speed
  ELSE interval '0 seconds' END`
const snapshot = `(${currentTime}) AS "asOf", running, speed, generation,
  'America/New_York' AS "timeZone"`

export async function getSimulation(_req: Request, res: Response) {
  const { rows } = await pool.query(`SELECT ${snapshot} FROM simulation_clock WHERE singleton`)
  res.set('Cache-Control', 'no-store').json(rows[0])
}

export async function resetSimulation(req: Request, res: Response) {
  if (req.body?.confirm !== true) {
    res.status(400).json({ error: 'Confirm that the simulation results should be cleared.' })
    return
  }
  const client = await pool.connect()
  try {
    await client.query('BEGIN')
    const { rows } = await client.query(`
      UPDATE public.simulation_clock
      SET simulated_at = TIMESTAMPTZ '2025-01-01 05:00:00+00',
          anchored_at = statement_timestamp(), running = false, speed = 1,
          generation = generation + 1
      WHERE singleton
      RETURNING ${snapshot}
    `)
    for (const [table, column] of [
      ['hourly_demand', 'pickup_hour'],
      ['demand_predictions', 'pickup_hour'],
      ['ml_ready_weather_forecasts', 'valid_hour'],
      ['weather_observations', 'observed_at'],
      ['weather_hourly_observations', 'hour'],
    ]) {
      await client.query(`DELETE FROM public.${table} WHERE ${column} >= $1`, [rows[0].asOf])
    }
    await client.query('DELETE FROM public.taxi_stream_progress')
    await client.query('COMMIT')
    res.set('Cache-Control', 'no-store').json(rows[0])
  } catch (error) {
    await client.query('ROLLBACK')
    throw error
  } finally {
    client.release()
  }
}

export async function updateSimulation(req: Request, res: Response) {
  const { running, speed } = req.body ?? {}
  if ((running === undefined && speed === undefined)
    || (running !== undefined && typeof running !== 'boolean')
    || (speed !== undefined && (!Number.isInteger(speed) || speed < 1 || speed > 3600))) {
    res.status(400).json({ error: 'Supply running or a whole-number speed from 1 to 3600.' })
    return
  }

  const client = await pool.connect()
  try {
    await client.query('BEGIN')
    await client.query('SELECT singleton FROM simulation_clock WHERE singleton FOR UPDATE')
    const { rows } = await client.query(`
      UPDATE simulation_clock
      SET simulated_at = ${currentTime}, anchored_at = statement_timestamp(),
          running = COALESCE($1, running), speed = COALESCE($2, speed)
      WHERE singleton
      RETURNING ${snapshot}
    `, [running ?? null, speed ?? null])
    await client.query('COMMIT')
    res.set('Cache-Control', 'no-store').json(rows[0])
  } catch (error) {
    await client.query('ROLLBACK')
    throw error
  } finally {
    client.release()
  }
}
