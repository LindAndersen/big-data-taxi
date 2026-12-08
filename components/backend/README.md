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
