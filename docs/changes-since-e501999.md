# Changes since e501999 (inclusive)

This document records every change from commit `e501999` up to and including
the commit that last updated this file, all made on 2026-12-10. It covers:

- **Every file changed in git**, grouped by component and described file by
  file.
- **Reference sections:** container images, configuration, procedures.
- **Cluster operations not captured in git:** Helm releases, HDFS data,
  database state and cleanup.
- **Known issues**, including documentation that is now out of date.

Commit references are given in brackets, e.g. [e501999]. To see the full
code change, run:

```bash
git diff e501999^..HEAD
```

## Contents

1. [Commits](#commits)
2. [How the system works now](#how-the-system-works-now)
   - [Realignment with the architecture diagram](#realignment-with-the-architecture-diagram)
3. [Database](#database-database)
4. [Backend](#backend-componentsbackend)
5. [Frontend](#frontend-componentsfrontend)
6. [Taxi producer](#taxi-producer-componentstaxi-live)
7. [Weather forecast](#weather-forecast-componentsweather-forecast)
8. [Live streaming](#live-streaming-componentslive-streaming)
9. [Kafka archive](#kafka-archive-componentslive-archive)
10. [Spark SQL](#spark-sql-componentsspark-sql)
11. [Spark ML](#spark-ml-componentsspark-ml)
12. [Helm chart](#helm-chart-deployhelmtaxi-platform)
13. [Deployment profiles and guides](#deployment-profiles-and-guides-deploy-readmemd)
14. [Container images](#container-images)
15. [Configuration reference](#configuration-reference)
16. [Procedures](#procedures)
17. [Cluster operations log](#cluster-operations-log)
18. [Current data state](#current-data-state)
19. [Known issues](#known-issues)

## Commits

| Commit | Summary | Files |
|---|---|---|
| `e501999` | Add shared simulation clock with reset, Postgres-side hour closing, historical demand publishing and Kafka archive | 69 |
| `11677eb` | Smooth demand charts with monotone curves | 3 |
| `b6816ee` | Restore backend image tag to 0.3.3 | 1 |
| `07e7d65` | Extend forecast horizon to 7 days and score forecasts per issue time | 5 |
| `9bb3362` | Add backfill model cutoff so the first simulated day gets predictions | 2 |
| `8f606d4` | Train per-zone weekly pattern with holiday flag on a 2-year window | 4 |
| `d9013f9`, `51d8945`, `37c8c96` | This change log; README image-tag correction | 1–2 |
| `57bb645`, `9907fb4` | Reset-aware NOAA replay, stale docs, frontend `0.3.5` | 8, 2 |
| realignment commit | Realignment with the architecture diagram: Avro, NOAA stream, Open-Meteo in the prediction service, training preparation | many |

`e501999` bundles work done earlier that day: a shared simulation clock,
replay of archived forecasts, PostgreSQL-side hour closing, a reset button,
fixes for how the dashboard renders hours, loading of historical actuals into
PostgreSQL, and a Kafka-to-HDFS archive. It also contains the JDBC driver
fix in Spark SQL that made the historical load work.

## How the system works now

This describes the system after the [realignment with the architecture
diagram](#realignment-with-the-architecture-diagram). Sections further down that
describe the forecast replay through Kafka document how it worked before that.

```
                    ┌────────────── simulation_clock (PostgreSQL) ───────────────┐
                    │  simulated_at, anchored_at, running, speed, generation     │
                    └───▲───────────────▲───────────────────▲──────────────▲─────┘
        GET/PATCH/reset │               │ GET /api/simulation│              │ SQL
        via backend API │               │                    │              │
   Dashboard ───────────┘     Taxi producer           NOAA replay     ml-predict (Spark)
   (frontend)                 (taxi-continuous)       (noaa-replay)   ├─ Open-Meteo Previous Runs API
                              HDFS /raw/taxi          HDFS /raw/weather│  → ml_ready_weather_forecasts
                                   │ taxi-pickups (Avro)   │ weather-observations (Avro)
                                   ▼                       ▼          └─ scores each new forecast
                            Kafka ─┬───────────────────────┤             → demand_predictions
                                   │                       │                  ▲ models
              live-streaming (Spark)                Kafka archive (Spark)     │
              ├─ taxi → apply_taxi_pickup_batch()   → HDFS /live_archive      │
              │         → hourly_demand                                        │
              └─ weather → apply_weather_observation_batch()                   │
                        → weather_observations, weather_hourly_observations    │
                                   │                                           │
              ml-training-prep (:50, Spark SQL) → HDFS /processed/features-metric
                                                   → ml-train (:00) → HDFS /models/…-metric
   historical-demand hook (Spark SQL): HDFS features 2017–2024 → hourly_demand, weather_observations
```

**Clock.**
- A single clock row in PostgreSQL defines simulated time: while running,
  `simulated_at + (now − anchored_at) × speed`.
- It starts paused at **2025-01-01 00:00 New York time** (`2025-01-01T05:00Z`).
- The dashboard starts, pauses, changes speed and resets through the backend.

**Producers (Kafka, Avro).**
- The taxi producer publishes each trip once simulated time passes its pickup
  time (`taxi-pickups`).
- The NOAA replay publishes each hourly Central Park observation once simulated
  time passes its time (`weather-observations`).

**Streaming.**
- Spark turns taxi events into per-zone, per-hour increments. PostgreSQL adds them
  up and decides when an hour is final: 10 minutes of event time after it ends.
- Spark passes weather reports to PostgreSQL, which stores them and averages each
  hour once a report from a later hour arrives.

**Predictions.**
- The prediction service fetches the forecasts that exist at the simulated time
  from Open-Meteo's Previous Runs API (1- to 7-day leads) and stores them.
- It predicts all 69 zones for each forecast issue time, with the newest model
  trained only on data from before that issue time.
- Every hour gets up to 7 predictions, revised daily. The dashboard shows the
  newest one known at the simulated time.

**Retraining.**
- Ten minutes before each hourly training run, the preparation job appends the
  closed simulated hours (final demand + observed weather) to the feature table.
- Training publishes a new model once a week of new hours exists.

**Resets.**
- A reset increments `generation` and deletes the run's rows from 2025 on.
- Producers start over with fresh checkpoints; the stream and the prediction
  service drop anything from an older generation.
- The preparation job deletes the simulated years from the feature table and the
  models trained on them.
- Historical rows and models (through 2024) are kept.

## Realignment with the architecture diagram

The deployment differed from the architecture diagram: Kafka carried archived
**forecasts**, observed weather was not streamed at all, the prediction service never
called Open-Meteo, events were JSON, and the retraining loop had no data source. This
change makes the deployment follow the diagram. Decisions made with the team:

| Question | Decision |
|---|---|
| Where do forecasts come from? | The prediction service fetches them from Open-Meteo, driven by the simulation clock (as in the diagram). |
| When are predictions made? | Whenever a new forecast exists (every simulated hour, 7 leads). |
| Observed weather | Streamed from NOAA through Kafka; PostgreSQL averages each closed hour. |
| Retraining weather | Observed weather (as in 2017–2024); the preparation job runs in Helm and handles resets. |
| Event format | Avro. |

### Event format: Avro

- New schemas in `deploy/helm/taxi-platform/files/avro/`:
  - `taxi_pickup.avsc` (`taxi.events.TaxiPickup`): `event_id`, `event_type`,
    `simulation_generation` (int), `tpep_pickup_datetime` (`local-timestamp-micros`, New
    York clock time as in the TLC file), `VendorID` and `PULocationID` (nullable int).
  - `weather_observation.avsc` (`taxi.events.WeatherObservation`): `event_id`,
    `event_type`, `simulation_generation`, `observed_at` (`timestamp-micros`, UTC),
    `report_type`, nullable `temperature_c`, `precipitation_mm`, `relative_humidity_pct`,
    `wind_speed_mps`, `present_weather`, `sky_conditions`.
- Messages are plain Avro binary without a Schema Registry header; no registry is
  deployed. Producer and consumer read the same schema files.
- New template `templates/avro-schemas.yaml`: ConfigMap `taxi-platform-avro-schemas` with
  both files. Producers and the stream mount it at `/schemas` and set
  `AVRO_SCHEMA_DIR=/schemas`; outside the cluster the code falls back to the repository
  copy.
- New topics, because the old ones hold JSON: `pipeline.kafka.taxiTopic` is now
  `taxi-pickups` and `weatherTopic` is `weather-observations` (chart defaults and the
  local `docker-compose.yml`). The bootstrap hook creates them. The old JSON topics are
  no longer read; the Kafka archive keeps archiving every topic.

### Taxi producer (`components/Taxi-live`)

- `continuous.py`: each trip is encoded with `taxi_pickup.avsc` (fastavro
  `schemaless_writer`); the pickup time is sent as a naive datetime instead of an ISO
  string.
- `continuous.Dockerfile`: installs `fastavro==1.14.0`. Image `taxi-continuous:0.4.0`.
- `pod/continuous.yaml`: image `0.4.0`, mounts the schemas ConfigMap.
- `test_continuous.py`: decodes the Avro messages.
- `producer.py`: `--preview` still prints JSON, but publishing to Kafka now stops with a
  message pointing to `continuous.py` (the console producer can't send Avro).

### Weather (`components/weather-forecast`)

- `replay_noaa.py`: publishes FM-15 observations as Avro (`weather_observation.avsc`).
  The clock helpers it used to import from `replay_archive.py` are now part of it. It
  trims empty `present_weather`/`sky_conditions` to null.
- New `Replay.Dockerfile` (python 3.13, kafka-python, fastavro). Image
  `taxi-weather-replay:0.3.0`; `noaaReplay.image` is `0.3.0`.
- Removed: `replay_archive.py`, `Archive.Dockerfile`, `archive-replay.yaml` (the forecast
  replay through Kafka) and `download_archive.py` (the archive export). The prediction
  service now makes the same Previous Runs request itself.
- `README.md`: the replay section describes the NOAA replay; the Danish section on the
  daily real-calendar forecast job is unchanged except for the topic name.

### Database (`database/weather_stream.sql`, new)

- Table `weather_hourly_observations`: `hour` (timestamptz, primary key, whole UTC hour),
  `temperature`, `precipitation`, `humidity`, `wind_speed` (km/h), `reports`.
- Function `apply_weather_observation_batch(reports jsonb)`:
  1. Reads the clock generation (`FOR SHARE`).
  2. Inserts the batch's reports of that generation from 2025-01-01 00:00 New York on into
     `weather_observations` (`ON CONFLICT DO NOTHING`).
  3. Closes every hour from the first unclosed one up to the hour of the newest report:
     averages of the FM-15 reports, wind × 3.6. Closed hours are never changed.
- `database/README.md` explains how to apply it.

### Live streaming (`components/live-streaming`)

- `stream_to_postgres.py`:
  - Reads both topics with `from_avro(..., {"mode": "PERMISSIVE"})`: a message that
    doesn't match its schema becomes null and is dropped.
  - The taxi pickup time arrives as `timestamp_ntz` and is cast to `timestamp` (UTC
    session) before the New York → UTC conversion, so the hour logic is unchanged.
  - The weather stream replaces the forecast stream: it collects each micro-batch and calls
    `apply_weather_observation_batch`. Both streams share a small `call_with_json` helper.
  - Adds the `spark-avro` package; default topics are the new ones.
- `live-streaming-deployment.yaml`: image `taxi-streaming:0.2.0`, `spark-avro` package,
  new checkpoint `/checkpoints/live-streaming-avro` (so new stream IDs), schemas mounted,
  the pinned starting offsets for the old topics removed.
- `docker-compose.yml`: creates the new topics.

### Prediction service (`components/spark-ml`)

- New `open_meteo_forecasts.py`: requests the Previous Runs API (`gfs_global`, Central
  Park, the four variables at `_previous_day1` … `_previous_day7`) and returns forecasts
  with `issued_at = valid_hour − lead`. `PreviousRuns.issued_between(after, until,
  first_valid)` returns only forecasts issued after `after` and at or before `until` (the
  simulation time), which prevents lookahead. Days are cached; one request covers 16
  target days. Network errors are logged and retried after 60 s.
- `score_forecast_hours.py`: each loop first runs `ingest_forecasts`: reads the
  simulation time and the newest stored issue time, fetches what was issued in between,
  and inserts it into `ml_ready_weather_forecasts` in one transaction if the generation is
  unchanged. Scoring is unchanged.
- `Dockerfile`: copies the new module. Image `taxi-ml:0.3.0` (prediction and training).

### Training preparation (`components/spark-sql`, Helm)

- `prepare_training_observations.py`:
  - Weather comes from `weather_hourly_observations` (observed) instead of forecasts;
    `--any-forecast` is gone.
  - Only hours whose demand is final **and** whose weather is closed are added.
  - Resets: the generation is stored in `<out>/_live_generation`. When it changes, the job
    deletes the feature partitions from `--start` (2025) on and, with `--model-root`, the
    models `through-N` with N after 2025-01-01 00:00 New York; then it rebuilds. If the
    generation changes while it runs, nothing is written.
- Removed the standalone `prepare-training-cronjob.yaml`; new chart template
  `templates/ml-training-prep.yaml`: CronJob `taxi-platform-ml-training-prep`
  (`ml.trainingPrep`: enabled, `"50 * * * *"`), image `sparkSql.image`
  (`taxi-spark-sql:0.4.0`), same feature path and model root as training.
- `README.md` rewritten for the recurring job.

### Backend (`components/backend`)

- `src/simulation.ts`: a reset also deletes `weather_observations` and
  `weather_hourly_observations` from the reset time on. Image `taxi-backend:0.4.0`.

### Values

- Chart defaults: new topic names, `noaaReplay.image` `taxi-weather-replay:0.3.0`,
  `ml.trainingPrep`.
- `deploy/simulation-values.yaml`: `taxi-spark-sql:0.4.0`, `taxi-ml:0.3.0` (training and
  prediction), `noaaReplay.enabled: true`, backend `0.4.0`.
- `deploy/simulation.md` describes the new flow.

### Tested locally before deploying

With Kafka 3.9.1 and PostgreSQL 17 in Docker, all `database/*.sql` applied:

- **Taxi:** 3 hours of real January 2025 trips (23,069 events) published by
  `continuous.publish_month` as Avro, plus one event from an older generation and one
  non-Avro message. The stream's counts for Manhattan matched the Parquet file exactly
  (6,560 / 7,384 / 5,997); the old-generation event was dropped; the bad message didn't
  stop the stream; two hours were finalized for all 69 zones.
- **Weather:** `replay_noaa.replay` published 4 FM-15 reports (the FM-16 row was skipped).
  All 4 were stored, 3 hours were closed with wind converted to km/h, and the hour of the
  newest report stayed open.
- **Forecasts:** against the real Open-Meteo API, the first call stored 679 forecasts
  (issued 2024-12-25 05:00Z to 2025-01-01 05:00Z, the same set the archive used to give);
  a repeat stored nothing; after the clock moved 3 h 20 min, 21 more (7 per hour); none
  issued after the clock.
- **Training preparation:** the first run added 1 hour × 69 zones with the observed
  weather; a second run did nothing; after setting the generation to 1 it deleted the
  2025 partition and a 2025 model, kept the 2024 model, and rebuilt the hour.
- `test_continuous.py` passes; the chart renders with `helm template`.

### Deployed on the cluster (2026-12-16)

1. Checked that the prediction pod reaches `previous-runs-api.open-meteo.com`.
2. Applied `database/weather_stream.sql` to `taxi_demo`.
3. Deleted the Jobs `taxi-continuous` (JSON producer) and `taxi-forecast-replay`. The
   replay pod had already exited on node `leftover`, which never confirmed the deletion;
   its record was force-removed. Its PVC `taxi-forecast-replay-state` is left in place
   (unused).
4. Helm revision 22 failed: an earlier `kubectl set image` owned the backend image field.
   Revision 23 (`--force-conflicts`) deployed: backend `0.4.0`, prediction `taxi-ml:0.3.0`,
   NOAA replay Job, ConfigMap `taxi-platform-avro-schemas`, CronJob
   `taxi-platform-ml-training-prep`.
5. Applied `live-streaming-deployment.yaml` (`taxi-streaming:0.2.0`) and
   `pod/continuous.yaml` (`taxi-continuous:0.4.0`).
6. Reset to generation 7: the prediction service stored the 679 forecasts known at
   2025-01-01 00:00 New York and began scoring them.
7. Ran the clock at 60× for 3 simulated hours. On the cluster: the first two hours were
   final for all 69 zones with 6,560 and 7,384 pickups (the same as the TLC file), NOAA
   hours closed in `weather_hourly_observations`, 7 forecasts were added per simulated
   hour, and the stream logged no errors.
8. Reset again to generation 8 (paused at 2025-01-01 00:00 New York, 679 forecasts
   stored), so the run can be started from the dashboard.
9. Ran the training-prep CronJob once by hand: no closed simulated hours yet, so nothing
   to do; it recorded generation 8 in `_live_generation` and kept both 2024 models.

Images now deployed: `taxi-backend:0.4.0`, `taxi-frontend:0.3.5`, `taxi-ml:0.3.0`,
`taxi-spark-sql:0.4.0`, `taxi-streaming:0.2.0` (stream; the archive still runs `0.1.0`),
`taxi-continuous:0.4.0`, `taxi-weather-replay:0.3.0`.

## Database (`database/`)

All database changes are in [e501999]. Every file can be re-run safely
(`IF NOT EXISTS`, `CREATE OR REPLACE`).

### `simulation_clock.sql` (new)

The table `simulation_clock`: a single row, with `singleton boolean PRIMARY KEY CHECK (singleton)`.

| Column | Type | Meaning |
|---|---|---|
| `simulated_at` | `timestamptz` | Simulated time at the last anchor |
| `anchored_at` | `timestamptz` | Wall-clock time of the last anchor (default `statement_timestamp()`) |
| `running` | `boolean` | Default `false` |
| `speed` | `integer` | 1–3600, default 1 |
| `generation` | `integer` | Run counter, default 0; added with `ADD COLUMN IF NOT EXISTS` |

The row is seeded at `2025-01-01 00:00 America/New_York` if it doesn't exist
yet (`ON CONFLICT DO NOTHING`).

### `taxi_stream.sql` (new)

- **Table `taxi_stream_progress`:** `stream_id` (PK), `last_batch_id`
  (default −1), `latest_pickup`. It records the last Spark batch applied for
  each stream.
- **Index `hourly_demand_open_hours`:** a partial index on
  `hourly_demand(pickup_hour) WHERE NOT is_final`.
- **Function `apply_taxi_pickup_batch(stream_key text, batch_number bigint, increments jsonb)`.**
  Its input is a JSON array of `{hour_epoch, zone_id, trip_count, pickup_epoch, simulation_generation}`.
  In one transaction it:
  1. Reads the current `generation` (`FOR SHARE`) and drops increments from any
     other generation. If none are left, it returns.
  2. Locks the stream's progress row. If `batch_number <= last_batch_id`, the
     batch was already applied and it returns: Spark can retry a batch after
     PostgreSQL has committed it.
  3. Adds the counts to `hourly_demand`. It upserts with
     `trip_count = trip_count + EXCLUDED.trip_count`, but only for rows not yet
     final. Increments for hours that are already final, or more than
     70 minutes older than the newest pickup seen, are ignored.
  4. Moves the watermark forward to the newest pickup in the batch.
  5. **Closes hours:** every non-final hour whose start is at least 70 minutes
     before the watermark (that is, 10 minutes after it ends) gets a row for
     **every** zone in `taxi_zones`. Missing zones are inserted with 0, and all
     rows are marked `is_final = true`.
  6. Stores `last_batch_id` and `latest_pickup`.

### `forecast_schema.sql` (new)

`ml_ready_weather_forecasts`:

| Column | Type | Meaning |
|---|---|---|
| `valid_hour` | `timestamptz` | Target hour; must be a whole UTC hour |
| `issued_at` | `timestamptz` | When the forecast became available |
| `temperature` | `double precision` | °C |
| `precipitation` | `double precision` | mm |
| `humidity` | `double precision` | % |
| `wind_speed` | `double precision` | km/h |

The primary key is `(valid_hour, issued_at)`: one row per revision. A later
issue time adds a new row rather than replacing the old one.

### `notifications.sql` (changed)

Adds the statement trigger `weather_forecasts_notify` on
`ml_ready_weather_forecasts`, which sends `weather` on the backend's
`taxi_updates` channel. The README now refers to "the AFTER-statement
triggers" instead of three triggers.

### `README.md` (changed)

New sections:
- *Apply the forecast schema*, with the `psql` command.
- *Apply the taxi stream accumulator*.
- The note that `notifications.sql` needs both `schema.sql` and
  `forecast_schema.sql` applied first.

## Backend (`components/backend`)

Image `frederiklindandersen/taxi-backend:0.3.3`. All code changes are in
[e501999]. `11677eb` accidentally changed the tag to a non-existent `0.3.4`,
and [b6816ee] reverted it.

### `src/simulation.ts` (new)

- **`GET /api/simulation`** returns
  `{ asOf, running, speed, generation, timeZone: "America/New_York" }`.
  `asOf` is computed in SQL from the anchor, and the response is sent with
  `Cache-Control: no-store`.
- **`PATCH /api/simulation`**:
  - Body: `{ running?: boolean, speed?: integer 1–3600 }`. Anything else gets
    a 400.
  - It locks the row (`FOR UPDATE`) and re-anchors
    (`simulated_at = current simulated time`, `anchored_at = now`) before
    applying the change, so simulated time never jumps.
- **`POST /api/simulation/reset`**:
  - The body must be `{ "confirm": true }`; otherwise it returns 400.
  - In one transaction it:
    - sets the clock to `2025-01-01T05:00Z`, paused, at speed 1, with
      `generation + 1`;
    - deletes rows from that time onward in `hourly_demand` (`pickup_hour`),
      `demand_predictions` (`pickup_hour`) and `ml_ready_weather_forecasts`
      (`valid_hour`);
    - empties `taxi_stream_progress`.
  - It returns the new snapshot. Historical rows from before 2025 are kept.

### `src/weather.ts` (changed)

New `getWeatherForecasts(start, end)`. It returns
`valid_hour, issued_at, temperature, precipitation, wind_speed` for target
hours in `[start, end)`, and only revisions issued no later than the target
hour, ordered by target hour and then issue time.

### `src/server.ts` (changed)

- It registers the three simulation routes. PATCH and POST use
  `express.json({ limit: '1kb' })`.
- New route `GET /api/weather/forecasts?start&end`, which uses the existing
  query validation.

### `README.md` (changed)

New section *Shared simulation clock*: the migration, the endpoints, using
the GET endpoint as `SIMULATION_CLOCK_URL`, and publishing new image tags.

## Frontend (`components/frontend`)

Image `frederiklindandersen/taxi-frontend`: `0.3.3` [e501999], then `0.3.4`
[11677eb], then `0.3.5` (date-panel text fix). Everything not tagged [11677eb]
is from [e501999].

### Data loading and the clock

- **`src/services/simulation.ts` (new):**
  - `getSimulation`, `updateSimulation` (PATCH) and `resetSimulation` (POST
    with `{confirm: true}`).
  - The type `SimulationSnapshot` = `ClockSnapshot` + `running`, `speed`,
    `generation`.
- **`src/services/index.ts`:** the fixed mock clock (`VITE_DEMO_NOW`) is
  replaced by the backend clock: `clockService = { getCurrentTime: getSimulation }`.
  The `demandService` and `weatherService` objects are removed.
- **`src/services/contracts.ts`:** the `DemandService` and `WeatherService`
  interfaces are removed, and only `ClockService` remains.
- **`src/services/demand.ts`.** Loading and "what was known at the simulated
  time" are now separate steps:
  - `fetchDemand(range)` fetches `/api/demand` and `/api/predictions` for the
    range once. It doesn't depend on the clock.
  - `demandAt(snapshot, asOf)` filters on the client:
    - An observation is hidden until its hour has started.
    - A final count is shown only after its hour has ended.
    - For each zone-hour, the prediction shown is the newest one issued by
      `asOf` (and no later than the hour itself).
  - Moving the clock forward therefore needs no new fetch.
- **`src/services/weather.ts`.** It switched from NOAA observations to
  forecasts:
  - `fetchWeatherForecasts(date)` fetches `/api/weather/forecasts` for the
    day's intervals.
  - `weatherAt(snapshot, asOf)` picks, for each hour, the newest revision
    issued by `asOf` and by the hour's start.
  - The earlier adapter only supported clear-sky NOAA reports; it is removed.
- **`src/types/weather.ts`:**
  - `WeatherCondition` and `WeatherResponse` are removed.
  - `HourlyWeather` gains `issuedAt`, and its values are now `number | null`.
  - The daily summary fields are nullable and `conditions` is removed.
- **`src/types/demand.ts`:** the request/response wrapper types are removed
  (`HourlyDemandRequest`, `HourlyDemandResponse`, `EvaluationResponse`).
- **`src/hooks/use-explorer-data.ts`:**
  - The clock query polls every 2 s (`refetchInterval: 2000`).
  - Demand and weather queries are keyed by date **and generation**, not by
    `asOf`. They use `select` with `demandAt`/`weatherAt`, so the cached data
    is re-filtered as the clock moves instead of fetched again.
  - The function now takes `generation`.
- **`src/hooks/use-overview-data.ts`:** same pattern, using
  `summarizeDemand(demandAt(...))`, keyed by range and generation.
- **`src/lib/explorer-daily.ts`:** the daily weather summary skips missing
  values and returns `null` when a measure has no data at all.
- **`nginx.conf.template`:** a new `location = /api/events` proxies the
  backend's server-sent events with HTTP/1.1, an empty `Connection` header,
  `proxy_buffering off` and a 60 s read timeout. Without this, live
  invalidation can't reach the browser.

### Pages and components

- **`src/components/simulation-controls.tsx` (new)**, added to the sidebar in
  `app-layout.tsx`. It shows:
  - the simulated time in New York, plus running or paused and the speed;
  - Start/Pause, a speed field (1–3600) with *Set speed*, and **Reset
    simulation**, behind a `window.confirm` dialog.
  - After any change it updates the cached clock and invalidates the
    `demand` and `weather` queries.
- **`src/pages/demand-explorer.tsx`, `src/pages/overview.tsx`:**
  - They use `SimulationSnapshot`.
  - Their content is remounted per **generation** rather than per `asOf`, so
    filters and selections survive clock ticks and only reset on a
    simulation reset.
  - The header shows "Simulation time".
  - Loading and error texts say "simulation clock".
  - When a date has no taxi data, the explorer still shows the daily weather
    forecast.
- **`src/components/explorer/hourly-chart.tsx`:**
  - [e501999] It takes `asOf` and splits incomplete hours into the **current
    hour** (open dot: simulated time inside the hour) and **awaiting final
    count** (grey dot: the hour has ended but isn't final yet). Before, every
    incomplete hour looked active, so several hours at once appeared current.
  - [e501999] Each hour's value spans its whole band. Before, it was plotted
    at the hour's end, which left 00:00–01:00 empty.
  - [11677eb] One point per hour at the band center, joined by a `monotone`
    curve, instead of a flat step per hour. The two partial-hour dot series
    share the same data array, and `partialData` is removed.
- **`src/components/explorer/hour-information.tsx`:** status labels "Current
  hour" and "Awaiting final count", with matching explanations. A late hour
  can still receive pickups, and forecast comparisons use the final count.
- **`src/components/explorer/weather-information.tsx`:**
  - It is titled "Manhattan weather forecast".
  - It shows the newest Central Park forecast for the selected hour, and when
  it became available (New York time).
  - The daily view shows the temperature range, the total precipitation and
    the mean wind, with "—" for missing values.
  - Condition icons are removed.
- **`src/components/overview/demand-charts.tsx`:** [11677eb] the daily
  predicted and observed lines use `type="monotone"`.

### Docs

- **`README.md`:** the `VITE_DEMO_NOW` instructions are replaced by a pointer
  to the backend clock migration.
- **`docs/data-services.md`:** rewritten for `fetchDemand`/`demandAt` and
  `fetchWeatherForecasts`/`weatherAt`, covering clock polling and
  server-sent-event invalidation, and when observations are visible.

## Taxi producer (`components/Taxi-live`)

All changes are in [e501999]. Image
`frederiklindandersen/taxi-continuous:0.3.0`, based on
`frederiklindandersen/taxi-replay:0.1.0` (previously `emilslotsvang/...`).

### `continuous.py`

- **New `SharedReplayClock`:**
  - It polls `SIMULATION_CLOCK_URL` at most once per second and retries while
    the backend is unreachable.
  - `wait(pickup)` blocks until the clock is running and simulated time is at
    or past the trip's New York pickup time.
  - It raises `ReplayReset` if the generation changes while it waits.
- **`replay(...)`** (split out of `main`):
  - It plays the monthly files `yellow_tripdata_YYYY-MM.parquet` from
    `HDFS_RAW_TAXI_PATH`, starting with 2025-01.
  - It uses a checkpoint per generation: `checkpoint-<generation>.json`
    (generation 0 keeps `checkpoint.json`).
  - The checkpoint stores month, pickup time and row number. It is written
    after Kafka acknowledges a group of messages, so a restart resumes where
    it left off.
- **Each event carries `simulation_generation`.**
- **`main` loop:** pick the current generation and replay. On `ReplayReset`,
  or once the input is used up, wait for a new generation and start again
  from January 2025.
- Without `SIMULATION_CLOCK_URL`, the old standalone replay with its own
  clock and `--set-speed` still works. With the URL set, `--set-speed` is
  rejected: speed is controlled through the API.

### `pod/continuous.yaml`

- Image `taxi-continuous:0.3.0`.
- Environment variable `SIMULATION_CLOCK_URL=http://taxi-platform-backend:3001/api/simulation`.
- A new PVC `taxi-continuous-state-simulation`, replacing
  `taxi-continuous-state`, so the simulation doesn't inherit the old
  standalone progress.

### Other files

- **`continuous.Dockerfile`:** base image moved to
  `frederiklindandersen/taxi-replay:0.1.0`.
- **`README.md`** (Danish): describes the shared clock, the
  `docker buildx --platform linux/amd64` build, and that speed is controlled
  from the dashboard when `SIMULATION_CLOCK_URL` is set.

## Weather forecast (`components/weather-forecast`)

### `download_archive.py` (new [e501999], changed [07e7d65])

*Removed in the [realignment](#realignment-with-the-architecture-diagram).*

- It exports Central Park forecasts (40.7829, −73.9654, model `gfs_global`)
  from Open-Meteo's Previous Runs API, in 30-day chunks.
- Fields: `temperature_2m`, `relative_humidity_2m`, `precipitation` and
  `wind_speed_10m`, at each lead (`<field>_previous_day<N>`).
- Each output line is one JSON `weather.forecast` event:
  - `event_id` = `central-park/<target>/lead-<N>d`;
  - `forecast_for` is the target hour, in New York local time with its offset;
  - `fetched_at` = target − N days (UTC);
  - `availability_basis: "open-meteo-fixed-lead"`;
  - plus the four values.
- Rows are sorted by `fetched_at`, then target, and leads where every value
  is missing are skipped.
- `LEAD_DAYS`: `(1, 2)` [e501999], then **`1..7`** [07e7d65]. That gives a
  7-day prediction horizon instead of 48 hours.
- Usage: `python3 download_archive.py --start 2025-01-01 --end 2026-09-30 > forecast_archive.jsonl`.

### `replay_archive.py`, `Archive.Dockerfile`, `archive-replay.yaml` (new [e501999])

*Removed in the [realignment](#realignment-with-the-architecture-diagram).*

- **`replay_archive.py`:**
  - It reads the archive. It validates that each timestamp has an offset,
    that each forecast is issued no later than its target, and that the file
    is ordered by issue time.
  - It groups forecasts by issue time. For each group it waits until the
    clock is running and past the issue time, sends every event to
    `KAFKA_WEATHER_TOPIC` with `simulation_generation`, waits for all Kafka
    acknowledgements, then writes the checkpoint atomically.
  - The checkpoint is per generation: `last-issue-<generation>.txt`.
  - If the generation changes it stops, and starts over with the new
    generation.
  - Forecasts issued before the clock's start time are sent at once when the
    clock first runs. That is how the lead-2 to lead-7 forecasts for the first
    days arrive.
- **`Archive.Dockerfile`:** `python:3.13-slim` with `kafka-python==2.2.15`,
  running as user 10001. Image `frederiklindandersen/taxi-weather-replay:0.2.0`.
- **`archive-replay.yaml`:**
  - PVC `taxi-forecast-replay-state`, 1 Gi.
  - Job `taxi-forecast-replay`, using service account `taxi-replay`.
  - The init container `load-archive` (`taxi-replay:0.1.0`) copies
    `FORECAST_ARCHIVE_PATH` (`/raw/weather/forecast_archive.jsonl`) out of
    HDFS through `kubectl exec` into the NameNode, into an `emptyDir`.
  - The container `replay` runs
    `--archive=/archive/forecasts.jsonl --checkpoint=/state/last-issue.txt`.
  - **The archive is read once at pod start. To use a new archive, delete and
    re-create the Job.**

### `replay_noaa.py` (new [e501999])

- It replays NOAA LCD hourly `FM-15` reports for Central Park as
  `weather.observation` events, on the shared clock.
- NOAA times are local standard time (UTC−5 all year) and are converted to
  UTC.
- `"T"` (trace) precipitation becomes 0.0.
- It is only used by the optional `noaaReplay` Helm template, which is
  disabled.
- **Reset support (fixed after the change log was first written).**
  - As written in [e501999], it called `wait_until_issued(clock_url, observed)`
    with two arguments. The repo's `replay_archive.py` (and image
    `taxi-weather-replay:0.2.0`) take three, so it only worked with the older
    `0.1.0` image. Its events also carried no generation.
  - It now mirrors the forecast replay: it reads the generation from the
    clock and tags every event with `simulation_generation`.
  - It keeps a checkpoint per generation (`last-observation-<generation>.txt`).
  - It stops when the clock moves to a new generation, and replays from the
    start for the new run.
  - The chart default `noaaReplay.image` is now `taxi-weather-replay:0.2.0`.
  - Tested locally with a fake clock and a stub Kafka producer: `FM-15`
    reports only, trace precipitation becomes 0, the checkpoint advances, and
    a reset stops it early.

### `README.md` (changed [e501999], [07e7d65])

New sections on exporting and replaying the archive. It describes the
1- to 7-day leads [07e7d65].

## Live streaming (`components/live-streaming`)

All changes are in [e501999]. The image moved from a ConfigMap-mounted script
on `apache/spark:4.0.0-python3` to the packaged
`frederiklindandersen/taxi-streaming:0.1.3`.

### `stream_to_postgres.py`

**Taxi stream.**
- Spark's windowed aggregation is removed: no watermark, no `window`, no
  append mode.
- Each microbatch (`maxOffsetsPerTrigger`, default 200,000) is reduced to
  `(hour_epoch, zone_id, simulation_generation) → trip_count, max pickup_epoch`.
- It is sent to `apply_taxi_pickup_batch` with the stream ID and Spark's
  batch ID.
- Pickup times are New York local time and are converted to UTC epoch
  seconds. `try_to_timestamp` drops unparsable rows.

**Weather stream.**
- It now reads `weather.forecast` events instead of NOAA observations, and
  keeps only rows whose timestamps have offsets and whose target is a whole
  hour.
- It writes through a staging table into `ml_ready_weather_forecasts`,
  joined with the current generation under a share lock, with
  `ON CONFLICT DO NOTHING`. Revisions from older runs are dropped, and an
  existing revision is never overwritten.
- `weather_observations` is no longer written by the stream.

**Other changes.**
- Separate checkpoints: `TAXI_CHECKPOINT_DIR` (default
  `<CHECKPOINT_DIR>/taxi-increments`) and `<CHECKPOINT_DIR>/weather-forecasts`.
- Separate first-start offsets: `STARTING_OFFSETS` and
  `WEATHER_STARTING_OFFSETS`.
- `TAXI_STREAM_ID` defaults to the checkpoint path.

### `Dockerfile` (new)

`FROM apache/spark:4.0.0-python3`; copies the script to
`/opt/taxi-streaming/`.

### `live-streaming-deployment.yaml`

- Image `taxi-streaming:0.1.3`. The script ConfigMap mount is removed.
- `CHECKPOINT_DIR=hdfs://taxi-platform-namenode:8020/checkpoints/hourly-demand-simulation`.
- `STARTING_OFFSETS={"taxi-events":{"0":288487}}` and
  `WEATHER_STARTING_OFFSETS={"weather-events":{"0":1368}}`: the Kafka
  positions where the clean simulation started. They are only used on the
  very first start; after that the checkpoints decide.

### `README.md`

Rewritten for PostgreSQL-side accumulation and closing, forecast revisions,
schema prerequisites, image publishing, and moving over from the old stream.

## Kafka archive (`components/live-archive`)

All changes are in [e501999].

### `archive_to_hdfs.py` (new)

- A Spark Structured Streaming job.
- It subscribes to every non-internal topic (`subscribePattern ^(?!__).+$`),
  in practice `taxi-events` and `weather-events`.
- It starts at the earliest offset with `failOnDataLoss=true`, and keeps
  Kafka headers.
- It writes Parquet to `/live_archive`, partitioned by `topic` and
  `ingest_date` (the UTC date when archived), every minute.
- Columns: `topic`, `partition`, `offset`, `key`, `value` (original bytes),
  `headers`, `kafka_timestamp`, `timestampType`, `archived_at`.
- Checkpoint: `/checkpoints/live-archive`.

### `README.md`, `weather-cutover.md` (new)

- **`README.md`:** the archive layout, how to read it, retention caveats, and
  that it is enabled in the simulation profile.
- **`weather-cutover.md`:** how to switch Helm to real-calendar predictions
  with `live-weather-values.yaml`: suspend `central-park-forecast`, stop
  `taxi-forecast-replay`, then upgrade with both values files.

## Spark SQL (`components/spark-sql`)

All changes are in [e501999]. Image `frederiklindandersen/taxi-spark-sql:0.3.1`.
`0.3.0` had the JDBC bug.

### `publish_historical_demand.py` (new)

- It publishes final hourly pickup counts from the HDFS feature snapshot
  (`--features`, for years `--start-year` to `--end-year`, which must end
  before 2025) into `hourly_demand`.
- It takes the advisory lock `(147801, 1)` and fails if another run holds it.
- It records progress in `historical_demand_publication(snapshot, year)`, so
  years already published are skipped.
- **Per year:**
  1. Load into the UNLOGGED table `historical_demand_staging`.
  2. Convert New York pickup hours to UTC. The hour skipped at the
     spring-forward clock change is dropped, so it doesn't collide with 03:00.
  3. In one transaction, upsert into `hourly_demand` as final, **only for
     hours before 2025-01-01 05:00Z**, and record the year as published.
- On the cluster it loaded 2017–2024: 4,838,280 zone-hours.

### `features.py`

- **New `postgres_connect(spark, url, props)`.**
  - `Class.forName` and `DriverManager`, called through py4j, use the system
    classloader, which can't see JDBC jars added with `--packages`. That made
    the historical hook fail with `ClassNotFoundException: org.postgresql.Driver`
    (Helm revision 15).
  - The new helper creates `org.postgresql.Driver` through py4j, which uses
    the context classloader, and calls `driver.connect()` directly.
- `postgres_execute` uses it too.

### Other files

- **`Dockerfile`:** also copies `publish_historical_demand.py`.
- **`prepare-training-cronjob.yaml`:** recurring PostgreSQL → HDFS features
  are written to `$(HDFS_ML_FEATURES_PATH)` (the trainer's path) instead of
  `/processed/features`.
- **`README.md`:** build tag example updated.

## Spark ML (`components/spark-ml`)

Images: training `taxi-ml:0.1.0` → `0.2.0` [e501999] → `0.2.4` [8f606d4].
Scorer `0.2.1` [e501999] → `0.2.2` [07e7d65] → `0.2.4` [8f606d4]. `0.2.3`
[9bb3362] was used only for the first backfill training run.

### `score_forecast_hours.py`: PostgreSQL-triggered scorer

**[e501999] Reset check.** It reads the generation together with the
forecast, and before inserting re-checks it under `FOR SHARE`. If a reset
happened in between, the results are discarded.

**[07e7d65] One batch per issue time.** Each loop:
1. Lists the published models. With none, it sleeps `--poll-seconds`
   (default 5).
2. `NEXT_ISSUE`: the oldest `issued_at`, at or after the oldest model's
   cutoff, that still has a forecast missing predictions for any zone, and
   whose forecast was issued no later than its target hour and before real
   time now.
3. `READY_FORECASTS`: every unscored forecast with that `issued_at`. With
   1- to 7-day leads, that is seven target hours one day apart.
4. Picks the newest model with `cutoff <= issued_at`. It loads that model
   only when it differs from the one already in memory.
5. Builds features for `[min target, max target + 1h)` and keeps only the
   rows that have a forecast. The span has gaps, since the targets are a day
   apart.
6. Predicts and inserts `(pickup_hour, zone_id, issued_at, "through-<cutoff>", prediction)`
   for every hour and zone in one transaction, with `ON CONFLICT DO NOTHING`.
   Scored hours come back from Spark as epoch seconds, so they don't depend
   on the process time zone.
7. Logs `Scored N hours (first to last) issued at … with through-… for 69 zones`.

Because it keeps the loaded model in memory by path, **restart the scorer
after replacing a model with the same `through-<cutoff>` name.**

### `score_open_meteo.py` (new [e501999])

- The scorer for the optional real-calendar profile
  (`ml.prediction.source=open-meteo`).
- Each run it fetches the current 7-day Central Park forecast with
  `forecast.py`, stores it in `ml_ready_weather_forecasts`, picks a model
  with `select_model`, and inserts predictions for every hour and zone.
- It is not used in the simulation.

### `train_pickup_model.py`: training

**[9bb3362] `--through <ISO time with offset>`.**
- It filters the features to hours before that time and trains once.
- It ignores newer published models and the `--min-new-hours` check.
- The model is published as `through-<last hour + 1h>`. A time without a
  UTC offset is rejected.

**[8f606d4] Better model.**

| Aspect | Before | After |
|---|---|---|
| Categories (one-hot) | `zone_id`, `month`, `weekday`, `hour_of_day`, each separate | `zone_weekday_hour` (combined) and `month` |
| Extra features | weather values + missing flags | the same + `holiday` (0/1) |
| Training data | everything in the feature snapshot (2017+) | `--history-days` (default 730) before the newest hour |
| Regression | `regParam=0.1`, default `maxIter` | `regParam=0.01`, `maxIter=200` |

- `zone_weekday_hour` is `CONCAT_WS('_', zone_id, weekday, hour_of_day)`.
  Weekday is Spark `dayofweek` with Sunday = 1, matching the scorer.
- `holiday` is 1.0 when the New York date of `pickup_hour` is one of:
  - New Year's Day, MLK Day, Presidents' Day, Memorial Day, Juneteenth,
    Independence Day, Labor Day, Columbus Day, Veterans Day;
  - Thanksgiving and the day after;
  - Christmas Eve, Christmas Day, New Year's Eve.
  - The list covers 2009–2035.
- Both are computed **inside the saved pipeline** (`SQLTransformer`), so the
  scorer doesn't have to supply them.

**Evaluation metrics.** Unchanged: MAE on the last `--validation-hours`
(default 24) hours, against a zone × weekday × hour average. Both use the
same rolling window, so the baseline also became stronger.

**Experiment behind the change.** Trained on data up to 2024-11-06 and tested
on the last 8 weeks of 2024: 92,736 zone-hours, Thanksgiving and Christmas
included. Lower MAE (pickups per zone-hour) is better.

| Variant | MAE |
|---|---|
| Previous model (separate effects, all data since 2017) | 46.4 |
| Zone × weekday × hour average, since 2017 | 28.3 |
| Zone × weekday × hour average, since 2023 | 16.8 |
| Linear with combined category, all data since 2017 | 29.5 |
| Linear with combined category, since 2023 | 16.9 |
| … with log target | 17.9 |
| … with log target and holiday flag | 17.2 |
| **… with holiday flag (deployed)** | **16.8** |
| Gradient-boosted trees (depth 8, 40 iterations), since 2023 | 18.6 |

- The biggest gains come from the rolling window (older demand levels and
  the 2020 collapse hurt) and from the per-zone weekly pattern.
- Weather adds little on top of that pattern.
- The deployed model is only slightly better than the matching average
  baseline.

### `README.md`

- [e501999]: the PostgreSQL scorer contract.
- [07e7d65]: batching per issue time.
- [8f606d4]: the model description, the rolling window, `--through` and the
  experiment result.
- Image tags corrected later (chart default scorer `0.2.1`, simulation
  `0.2.4`).

## Helm chart (`deploy/helm/taxi-platform`)

All changes are in [e501999].

### New templates

- **`templates/historical-demand.yaml`** runs when
  `sparkSql.enabled && sparkSql.publishHistoricalDemand`:
  - A Job `<release>-publish-historical-demand`, run as a
    `post-install,post-upgrade` hook (weight 2,
    `before-hook-creation` delete policy, `backoffLimit: 0`).
  - It runs `spark-submit --master=local[2] --driver-memory=2g --packages=org.postgresql:postgresql:42.7.4 /app/publish_historical_demand.py`
    against `<hdfs><sparkSql.outputPath>` for `startYear`–`endYear`.
  - Memory 3 Gi.
  - **It runs on every upgrade**; years already published are skipped in
    seconds.
- **`templates/live-archive.yaml`** runs when `liveArchive.enabled`:
  - A ConfigMap with `files/archive_to_hdfs.py`, and a Deployment
    `<release>-live-archive` with the `Recreate` strategy.
  - The image is `liveArchive.image` (`taxi-streaming:0.1.0`), running
    `spark-submit --master local[2]` with the Kafka connector.
  - Memory 2 Gi; ephemeral storage 1–2 Gi.
  - A script checksum annotation rolls the pods when the script changes.
- **`templates/noaa-replay.yaml`** runs when `noaaReplay.enabled`:
  - A ConfigMap with `files/replay_noaa.py`, and a PVC
    `<release>-noaa-replay-state` kept with `helm.sh/resource-policy: keep`.
  - A Job whose init container copies `LCD_USW00094728_<year>.csv` for each
    `noaaReplay.years` from HDFS. The replay then runs on the clock.
- **`templates/ml-open-meteo.yaml`** runs when prediction is enabled with
  `source=open-meteo`: a CronJob `<release>-open-meteo-predict` on
  `ml.prediction.schedule`, running `score_open_meteo.py` with
  `forecast.py`.
- **`files/`** holds symlinks to `archive_to_hdfs.py`, `forecast.py`,
  `replay_noaa.py` and `score_open_meteo.py`, so the chart embeds the
  component scripts. Helm logs "found symbolic link in path" on every run,
  which is expected.

### Changed templates

- **`templates/ml-prediction.yaml`:**
  - It fails rendering unless `ml.prediction.source` is `postgres` or
    `open-meteo`.
  - The PostgreSQL scorer Deployment is rendered only for `postgres`.
- **`templates/pipeline-config.yaml`:**
  - `POSTGRES_WEATHER_TABLE` is removed.
  - It adds `HDFS_ML_FEATURES_PATH`, which defaults to
    `ml.training.featuresPath`, then `sparkSql.outputPath`.

### `values.yaml` (chart defaults)

- `pipeline.postgresql.weatherTable` is removed.
- `sparkSql`: `publishHistoricalDemand: false`; image `taxi-spark-sql:0.3.0`.
- `ml.image`: `taxi-ml:0.2.0`.
- `ml.prediction`: `source: postgres`, `schedule: "0 * * * *"`, image
  `taxi-ml:0.2.1`. It stays disabled by default.
- New `liveArchive` (disabled; `taxi-streaming:0.1.0`).
- New `noaaReplay` (disabled; service account `taxi-replay`; loader
  `taxi-replay:0.1.0`; image `taxi-weather-replay:0.1.0`, later `0.2.0`
  for the NOAA fix; years 2025 and
  2026).
- Backend and frontend images moved from `mikkel1510/*:v2` to
  `frederiklindandersen/taxi-backend:0.3.3` and `taxi-frontend:0.3.3`.

## Deployment profiles and guides (`deploy/`, `README.md`)

### `deploy/simulation-values.yaml` (new [e501999]; the profile the cluster runs)

```yaml
sparkSql:   image taxi-spark-sql:0.3.1, publishHistoricalDemand: true,
            outputPath /processed/features-metric
ml:         image taxi-ml:0.2.4
  training: featuresPath /processed/features-metric, suspend: false,
            modelRoot /models/pickup-regression-metric
  prediction: enabled, source postgres, image taxi-ml:0.2.4, database taxi_demo
liveArchive: enabled
noaaReplay:  disabled
backend:    taxi-backend:0.3.3
frontend:   taxi-frontend:0.3.5
```

Image tag history in this file: spark-sql `0.3.0` → `0.3.1`; frontend
`0.3.3` → `0.3.4` [11677eb] → `0.3.5`; backend briefly `0.3.4` [11677eb], then back to
`0.3.3` [b6816ee]; prediction `0.2.1` → `0.2.2` [07e7d65] → `0.2.4`
[8f606d4]; training `0.2.0` → `0.2.4` [8f606d4].

### `deploy/live-weather-values.yaml` (new [e501999])

An overlay: `liveArchive.enabled`, `noaaReplay.enabled: false`, and
`ml.prediction.source: open-meteo` (real-calendar forecasts and hourly
scoring). See `components/live-archive/weather-cutover.md`.

### `deploy/simulation.md` (new [e501999], extended [9bb3362], [8f606d4])

- The rollout guide: prerequisites (taxi zones, the `taxi-replay` service
  account, the forecast archive in HDFS), database migrations, Helm upgrade,
  the streaming Deployment, and starting the producers.
- A *Backfill model for the first simulated week* section, with the one-off
  command that creates the `--through 2024-12-25` training Job from the
  CronJob. It needs a training image of `0.2.3` or newer.

### `README.md` (root) [e501999]

A link to the simulation deployment guide.

## Container images

All images live in the `frederiklindandersen` Docker account and are built
for `linux/amd64`.

| Image | Tag in use | Built from | Used by |
|---|---|---|---|
| `taxi-frontend` | 0.3.5 | `components/frontend` | Helm frontend |
| `taxi-backend` | 0.3.3 | `components/backend` | Helm backend |
| `taxi-continuous` | 0.3.0 | `components/Taxi-live/continuous.Dockerfile` | Job `taxi-continuous` |
| `taxi-weather-replay` | 0.2.0 | `components/weather-forecast/Archive.Dockerfile` | Job `taxi-forecast-replay` |
| `taxi-replay` | 0.1.0 | (existing) | Init containers that copy files from HDFS |
| `taxi-streaming` | 0.1.3 | `components/live-streaming` | Deployment `live-streaming` |
| `taxi-streaming` | 0.1.0 | (existing) | Helm live archive (script from ConfigMap) |
| `taxi-spark-sql` | 0.3.1 | `components/spark-sql` | Helm feature build and historical publish hooks |
| `taxi-ml` | 0.2.4 | `components/spark-ml` | Helm training CronJob, scorer, backfill Jobs |

Intermediate tags pushed along the way: `taxi-spark-sql:0.3.0` (JDBC bug),
`taxi-ml:0.2.1` to `0.2.3`.

## Configuration reference

New or changed environment variables:

| Variable | Component | Meaning |
|---|---|---|
| `SIMULATION_CLOCK_URL` | taxi producer, forecast replay, NOAA replay | Backend `GET /api/simulation` URL |
| `FORECAST_ARCHIVE_PATH` | `archive-replay.yaml` init container | HDFS path of the forecast archive |
| `STARTING_OFFSETS` / `WEATHER_STARTING_OFFSETS` | live streaming | First-start Kafka offsets per topic |
| `CHECKPOINT_DIR` / `TAXI_CHECKPOINT_DIR` | live streaming | Checkpoint root; taxi increment checkpoint |
| `TAXI_STREAM_ID` | live streaming | Key in `taxi_stream_progress` |
| `TAXI_MAX_OFFSETS_PER_TRIGGER` | live streaming | Microbatch cap (default 200,000) |
| `HDFS_ML_FEATURES_PATH` | pipeline ConfigMap | Trainer feature path (recurring preparation writes here) |
| `POSTGRES_WEATHER_TABLE` | pipeline ConfigMap | **Removed** |
| `VITE_DEMO_NOW` | frontend | **No longer used** (backend clock instead) |

New command-line options for `train_pickup_model.py`:
- `--history-days N` (default 730);
- `--through <ISO time with offset>`.

## Procedures

**Start the simulation.** Use Start on the dashboard, or:

```bash
kubectl --context bd-gr-02-context -n bd-gr-02 exec deployment/taxi-platform-backend -- \
  node -e 'fetch("http://localhost:3001/api/simulation",{method:"PATCH",headers:{"content-type":"application/json"},body:JSON.stringify({running:true,speed:300})}).then(r=>r.text()).then(console.log)'
```

**Reset the simulation.** Use the dashboard button, or `POST /api/simulation/reset`
with `{"confirm":true}`. The producers pick up the new generation by themselves.

**Load a new forecast archive:**
1. Export it with `download_archive.py`.
2. Upload it to `/raw/weather/forecast_archive.jsonl` (keep the old file).
3. Delete the `taxi-forecast-replay` Job.
4. Reset the simulation.
5. Re-apply `components/weather-forecast/archive-replay.yaml`.

**Retrain models after a change to training:**
1. Run the Helm upgrade with the new `taxi-ml` image.
2. Move the old model root aside.
3. Delete the simulation predictions.
4. Create the regular training Job from the CronJob and the backfill Job
   (see `deploy/simulation.md`).
5. Restart `taxi-platform-ml-predict`. The scorer then re-scores every
   forecast.

**Deploy:**

```bash
helm upgrade --install taxi-platform deploy/helm/taxi-platform \
  --kube-context bd-gr-02-context --namespace bd-gr-02 \
  --reset-then-reuse-values --wait --timeout 15m -f deploy/simulation-values.yaml
```

The producer Jobs and the streaming Deployment are applied separately with
`kubectl apply`. Jobs are immutable, so delete one before applying its new
version.

## Cluster operations log

Namespace `bd-gr-02`, kube context `bd-gr-02-context`. Times are local (CET).

| Helm rev. | Time | What happened |
|---|---|---|
| 11 | 14:08 | Clean simulation rollout: database migrations, cleared simulation rows, new streaming checkpoint and offsets, clock reset, metric feature build; first `through-1735707600` model trained |
| 12–13 | 14:23–14:28 | Intermediate rollouts during the shared-clock and dashboard bug-fix work (contents not recorded separately) |
| 14 | 14:43 | PostgreSQL-side accumulation and closing of hours; weather panel shows the latest forecast; streaming cut over by replaying retained Kafka events |
| 15 | 14:58 | **Failed:** the historical publish hook crashed with `ClassNotFoundException: org.postgresql.Driver` |
| 16 | 15:04 | JDBC fix (`taxi-spark-sql:0.3.1`); historical 2017–2024 loaded (4,838,280 zone-hours); Reset-button frontend `0.3.3` live |
| 17 | 15:16 | Smoothed charts (`taxi-frontend:0.3.4`). The backend tag was mistakenly `0.3.4`, which doesn't exist; pulls failed until the backend Deployment was put back on `0.3.3` by hand |
| 18 | 15:22 | Re-deployed with the corrected backend tag, so the release matches the repo |
| 19 | 15:32 | Batch scorer `taxi-ml:0.2.2` |
| 20 | 16:03 | `taxi-ml:0.2.4` for training and scoring |
| 21 | later | `taxi-frontend:0.3.5` with the corrected date-panel text |

Other operations, in order:

1. **Producers.** Replaced the `taxi-continuous` and `taxi-forecast-replay`
   Jobs with the clock-aware images (`0.3.0` and `0.2.0`). Applied
   `live-streaming-deployment.yaml` with `taxi-streaming:0.1.3`.
2. **Removed an unknown archiver.** The `live-event-archiver` Deployment and
   its ConfigMap `live-event-archiver-script` had been applied with `kubectl`
   at 13:09 UTC; their origin is unknown and they weren't in the repo. It ran
   a second archive into `/live_archive` with a different layout (partitioned
   by `archive_date`); none of its output was committed. Copies of both
   manifests were saved to a temporary folder before deletion, which won't
   survive cleanup.
3. **Full reset to generation 1**, keeping source data, features, models,
   taxi zones and the historical rows.
4. **Cleanup:**
   - Old finished or failed Jobs: `taxi-preview-*`, `taxi-publish-rqsck`,
     `weather-forecast-*`, `taxi-ml-train-metric-initial`.
   - Pods: the stuck `taxi-import` (ContainerStatusUnknown for 10 days) and
     an orphaned Spark executor pod.
   - Unused HDFS checkpoints: `/checkpoints/hourly-demand` and
     `/checkpoints/live-event-archiver`.
5. **7-day archive.**
   - Renamed `/raw/weather/forecast_archive.jsonl` to
     `forecast_archive_2day_leads.jsonl` (12.2 MB, 30,622 forecasts).
   - Uploaded the new 1- to 7-day archive (42.8 MB, 107,177 forecasts,
     15,311 per lead, targets 2025-01-01 to 2026-09-30).
   - Reset to generation 2 and re-created the forecast replay.
   - During this rollout the backend missed its health checks once and was
     restarted by Kubernetes.
6. **Backfill model (first version).** The Job
   `taxi-ml-train-backfill-20241225` (`taxi-ml:0.2.3`,
   `--through 2024-12-25T00:00:00-05:00`) published `through-1735102800`
   with the old model design. Jan 1 got predictions.
7. **New models.**
   - Moved `/models/pickup-regression-metric` to
     `/models/pickup-regression-metric-additive-backup`.
   - Deleted 63,756 simulation predictions.
   - Trained the Jobs `taxi-ml-train-regular-v2` and
     `taxi-ml-train-backfill-20241225` (re-created) with `0.2.4`.
   - Restarted the scorer, which re-scored every forecast.
8. **Clock.** Ran briefly at speed 300 to verify, then paused.

## Current data state

**HDFS:**
- `/raw/taxi`: monthly yellow-taxi files.
- `/raw/weather`:
  - `LCD_USW00094728_2025.csv` and `LCD_USW00094728_2026.csv` (NOAA);
  - `forecast_archive.jsonl` (1- to 7-day leads);
  - `forecast_archive_2day_leads.jsonl` (backup).
- `/historical`: unchanged.
- `/processed/features` (chart default; kept) and
  `/processed/features-metric` (what the simulation trains on).
- `/models/pickup-regression` (chart default; kept) and
  `/models/pickup-regression-metric`.
- `/models/pickup-regression-metric-additive-backup`: the previous models.
- `/live_archive/topic=*/ingest_date=*`: the Kafka archive, which includes
  earlier runs.
- `/checkpoints/hourly-demand-simulation` and `/checkpoints/live-archive`.

**Models** (`/models/pickup-regression-metric`):

| Version | Trained on data through | Used for forecasts issued | Holdout (24 h) | Model MAE | Baseline MAE |
|---|---|---|---|---|---|
| `through-1735102800` | 2024-12-25 00:00 New York | 2024-12-25 to 2024-12-31 | 2024-12-24 | 18.3 (old design: 55.1) | 19.3 |
| `through-1735707600` | 2025-01-01 00:00 New York | 2025-01-01 onward | 2024-12-31 | 23.6 (old design: 47.0) | 24.0 |

**PostgreSQL** (`taxi_demo`):
- `hourly_demand` holds the final historical rows for 2017–2024 plus the
  simulation's rows.
- `ml_ready_weather_forecasts` and `demand_predictions` hold generation-2
  simulation data.
- The clock is at generation 2, **paused at 2025-01-01 06:20 New York time**.
- Every forecast issued from 2024-12-25 onward has been scored.

## Known issues

- **The backend restarted once after missed health checks.** Even
  `/healthz`, which does no database work, timed out, so the Node process
  was blocked. A large API response is suspected but not confirmed. Look at
  the backend logs before "Shutting down the Taxi API" if it happens again.
- **Spark jobs log a `configmaps is forbidden` error at shutdown.** The
  service account can't delete Spark's executor ConfigMaps. The jobs still
  complete.
- **Resolved:** the hourly training CronJob only logged "Waiting for more completed hours"
  because nothing extended the feature table; `taxi-platform-ml-training-prep` now does.
- **The model is barely better than its baseline.** Weather forecasts add
  little on top of the zone × weekday × hour pattern. Possible next steps:
  recent-demand (lag) features, or a model per zone group.
- **`/live_archive` contains events from earlier simulation runs.** Each
  carries its `simulation_generation`.
- **Resolved after the change log was first written:**
  - The NOAA replay bug; see [Weather forecast](#weather-forecast-componentsweather-forecast).
  - Out-of-date documentation and UI text:
    - The frontend date panel said "Future intervals show predictions only for
      the fixed demo snapshot". It now says "Future intervals show the latest
      predictions issued by the simulation time" (`date-controls.tsx`).
      Deployed in `taxi-frontend:0.3.5` (Helm revision 21).
    - `components/frontend/docs/data-services.md`: the clock contract
      includes `generation`; hours are finalized by PostgreSQL
      (`apply_taxi_pickup_batch`), not Spark; the mock clock row says it is
      unused by the app.
    - `components/live-streaming/README.md`: intentional resets use the reset
      endpoint and generations instead of a fresh checkpoint and stream ID.
    - Build examples now show the deployed tags: `taxi-continuous:0.3.0`,
      `taxi-spark-sql:0.3.1`, `taxi-streaming:0.1.3`.
