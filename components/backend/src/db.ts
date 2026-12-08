import pg from 'pg'

const connectionString = process.env.DATABASE_URL
if (!connectionString && !process.env.PGHOST) {
  throw new Error('DATABASE_URL or PGHOST is required.')
}

// Without a URL, pg uses PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD.
// Connections are opened when queried, not when this module is imported.
export const databaseConfig = { connectionString }
export const pool = new pg.Pool(databaseConfig)
pool.on('error', () => {
  console.error('PostgreSQL query pool connection lost.')
})
