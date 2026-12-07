import pg from 'pg'

const connectionString = process.env.DATABASE_URL
if (!connectionString) {
  throw new Error('DATABASE_URL is required.')
}

// Pool connections are opened when queried, not when this module is imported.
export const pool = new pg.Pool({ connectionString })
