# Taxi API
## Start the API

Use Node 22.13+ within 22.x, or Node 24+. From the repository root:

```sh
cd components/backend
npm ci
cp .env.example .env
```

Set `DATABASE_URL` in `.env` to the approved `taxi_demo` database. Keep credentials
out of Git. See [database setup](../../database/README.md) if it is not prepared.

```sh
npm run build
npm start
```

The API listens at `http://127.0.0.1:3001`. Startup does not create tables or seed data.

## Insert demo data

After database setup and approval, run from `components/backend`:

```sh
npm run seed
```

This inserts January 13–17, 2025 fixtures for zones 43, 161, and 231: 183 demand
observations, 360 predictions, and 120 shared weather reports. The fixed simulated
time is January 15 at 12:00 New York (`17:00Z`). Earlier demand is complete, the
current hour is a partial zero, and future hours have predictions but no actuals.
Future weather is available. All values are fictional.

Rerunning skips existing keys without changing their values. No rows are deleted.

## Start the frontend

In another terminal, from the repository root:

```sh
cd components/frontend
npm ci
npm run dev
```

Open the printed Vite URL and go to `/explorer` or `/overview`. January 13–17 has
seeded data for zones 43, 161, and 231. Other dates/zones show no data. All Zones
sums zones with stored data and displays coverage (for example, 3 of 69 zones).
Select a chart hour to compare its stored prediction and available observations.
The Vite development proxy forwards `/api` to port 3001. Stop the API to check the
error/retry states. Errors never switch to generated data.

The weather adapter currently supports the seed's complete FM-15 clear-sky reports.
It converts wind from m/s to km/h. Other report types/conditions remain unsupported.
If `.env.local` overrides `VITE_DEMO_NOW`, use `2025-01-15T12:00:00-05:00` to match
this demo. Restart Vite after changing environment settings.

## Query the API

| GET endpoint | Query parameters |
| --- | --- |
| `/api/demand` | `start`, `end`, optional `zoneId` |
| `/api/weather` | `start`, `end` |
| `/api/predictions` | `start`, `end`, optional `zoneId` |

Use timestamps with an explicit UTC offset. `start` is inclusive; `end` is exclusive.
Responses are JSON arrays of stored rows. Missing data returns `[]`, not zero-filled
rows. Invalid parameters return 400, unknown routes 404, and unexpected errors 500.

Demand rows contain `pickup_hour`, `zone_id`, `trip_count`, and `is_final`.
`is_final: false` means partial; `true` means finalized. Partial counts are displayed
as stored, without reconstructing progress within the hour. The upstream publisher
controls which events have been emitted for the simulation.

```sh
curl 'http://127.0.0.1:3001/api/weather?start=2025-01-15T05:00:00Z&end=2025-01-16T05:00:00Z'
curl 'http://127.0.0.1:3001/api/demand?start=2025-01-15T05:00:00Z&end=2025-01-16T05:00:00Z&zoneId=43'
```

## Check the backend

```sh
npm test
```

Builds TypeScript and runs validation tests without contacting PostgreSQL.
