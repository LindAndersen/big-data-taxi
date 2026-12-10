# Backend

## Connect to PostgreSQL

Follow the [database setup](../../database/README.md) if needed, then keep the
[PostgreSQL port-forward](../../database/README.md#port-forward-postgresql)
running in a separate terminal.

## Install and configure

From the repository root:

```sh
cd components/backend
npm ci
cp -n .env.example .env
```

Set `DATABASE_URL` in `.env` to the forwarded database at
`127.0.0.1:5432/taxi_demo`, using the existing PostgreSQL credentials.
Guide: [Database credentials](../../database/README.md#database-credentials)

## Seed development data

From `components/backend`, with the database port-forward running:

```sh
npm run seed
```

Seeds fictional January 13–17, 2025 data for three zones. Existing keys are skipped.

## Run locally

From `components/backend`:

```sh
npm run build
npm start
```

The API runs at `http://127.0.0.1:3001`. Start the
[frontend](../frontend/README.md#run-locally) in another terminal.

## Shared simulation clock

Apply [simulation_clock.sql](../../database/simulation_clock.sql) to `taxi_demo`
before running the updated backend. The migration can be rerun and only seeds
a clock when one does not already exist. It starts paused at midnight on
January 1, 2025 in New York. The dashboard starts or pauses it and sets its speed.

The backend exposes `GET /api/simulation` for the clock snapshot and
`PATCH /api/simulation` for changes to `running` and `speed`. Use the same
GET endpoint as `SIMULATION_CLOCK_URL` for taxi and archived-weather replay.
Publish new backend, frontend and taxi replay images and use their new tags
when rolling out. Start a fresh demo with producer checkpoints corresponding
to the simulation start. Existing checkpoints preserve the progress of prior runs.
