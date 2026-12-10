# Changes since e501999

Covers commits `e501999` to `d9013f9` on `main` (2026-12-10), including
`e501999` itself, grouped by component. It also records the cluster operations
that are not in git. Commit references are in brackets.

| Commit | Summary |
|---|---|
| `e501999` | Add shared simulation clock with reset, Postgres-side hour closing, historical demand publishing and Kafka archive |
| `11677eb` | Smooth demand charts with monotone curves |
| `b6816ee` | Restore backend image tag to 0.3.3 |
| `07e7d65` | Extend forecast horizon to 7 days and score forecasts per issue time |
| `9bb3362` | Add backfill model cutoff so the first simulated day gets predictions |
| `8f606d4` | Train per-zone weekly pattern with holiday flag on a 2-year window |
| `d9013f9` | Document changes since e501999 by component (this file) |

## Overview

The platform now runs as one replayable simulation:

- **Shared clock.** A simulation clock in PostgreSQL starts at
  2025-01-01 00:00 New York time. The dashboard can start, pause, speed up and
  reset it.
- **Producers on the clock.** The taxi producer releases trips when the clock
  reaches their pickup time. The forecast replay releases archived Central Park
  forecasts when the clock reaches their issue time.
- **Kafka → PostgreSQL.** Spark streams both topics into PostgreSQL.
  PostgreSQL accumulates pickup counts and closes hours itself.
- **Predictions.** The scorer predicts all 69 zones for every forecast
  revision: up to 7 days ahead, revised daily.
- **Historical actuals.** Pickup counts for 2017–2024 are loaded into
  PostgreSQL, so earlier dates show observed pickups.
- **Kafka archive.** Every Kafka record is archived to HDFS as Parquet.
- **Resets.** Each reset starts a new *generation*, and every component ignores
  data from older generations.

## Database (`database/`)

All from `e501999`.

- **`simulation_clock.sql`.**
  - A single-row table: `simulated_at`, `anchored_at`, `running`, `speed`
    (1–3600) and `generation`.
  - Current simulated time = `simulated_at + (now − anchored_at) × speed`
    while running.
  - It is created paused at 2025-01-01 00:00 New York time.
- **`taxi_stream.sql`.** The function `apply_taxi_pickup_batch(stream, batch, increments)`:
  - It ignores increments from other simulation generations.
  - It skips batches already applied. `taxi_stream_progress` stores the last
    batch id, so a Spark retry is not counted twice.
  - It adds counts to open (`is_final = false`) `hourly_demand` rows.
  - It closes every hour that ends 10 minutes or more before the newest
    replayed pickup (that is, ≥ 70 minutes after its start). Closing marks the
    hour final and fills absent zones with explicit zeros.
  - It adds a partial index on open hours.
- **`forecast_schema.sql`.** `ml_ready_weather_forecasts`: one row per UTC
  target hour and issue time (Celsius, mm, %, km/h).
- **`notifications.sql`.** Inserts, updates and deletes on
  `ml_ready_weather_forecasts` notify the backend's `weather` channel.
- The README documents the order for applying the schema files.

## Taxi producer (`components/Taxi-live`)

All from `e501999`.

- **Shared clock.** When `SIMULATION_CLOCK_URL` is set, `continuous.py` polls
  the backend clock (`SharedReplayClock`) and releases each trip once
  simulated time passes its New York pickup time. Speed is controlled only
  through the API.
- **Reset.** Each event carries `simulation_generation`. When the generation
  changes, the producer stops and starts again from January 2025 with its own
  checkpoint file (`checkpoint-<generation>.json`).
- **Kubernetes Job** (`pod/continuous.yaml`): uses image
  `taxi-continuous:0.3.0`, a new state PVC `taxi-continuous-state-simulation`
  and the clock URL. Its base image moved to `frederiklindandersen/taxi-replay`.

## Weather forecast (`components/weather-forecast`)

- **Forecast archive export** (`download_archive.py`):
  - It downloads Central Park forecasts from Open-Meteo's Previous Runs API
    (GFS) as JSON Lines.
  - Each forecast's issue time is the target hour minus its lead time.
  - Leads were 1–2 days [e501999] and are now 1–7 days [07e7d65], giving a
    7-day prediction horizon revised once a day.
- **Archive replay** (`replay_archive.py`, `Archive.Dockerfile`,
  `archive-replay.yaml`) [e501999]:
  - An init container copies the archive from HDFS.
  - The replay publishes each issue time's forecasts to `weather-events` once
    the running clock passes that time, tagged with the generation.
  - It checkpoints per generation.
  - Image `taxi-weather-replay:0.2.0`.
- **NOAA observation replay** (`replay_noaa.py`) [e501999]: replays Central
  Park NOAA hourly observations on the shared clock as `weather.observation`
  events. It's only used by the optional live-weather profile and is disabled
  in the simulation.
- The README documents archive export and replay.

## Live streaming (`components/live-streaming`)

All from `e501999`. Image `taxi-streaming:0.1.3`.

- **Taxi stream.**
  - Spark no longer windows and closes hours itself.
  - Each microbatch is reduced to per-zone, per-hour increments plus the
    newest pickup time.
  - Those are sent to `apply_taxi_pickup_batch`, so PostgreSQL accumulates the
    counts and decides when an hour is final.
  - Microbatches are capped at 200,000 offsets.
- **Weather stream.** It now reads `weather.forecast` events (not NOAA
  observations) and inserts them into `ml_ready_weather_forecasts`. Rows from
  other generations are dropped, and existing revisions are kept as-is.
- **Packaging.** It is a packaged image (new `Dockerfile`) instead of a script
  mounted from a ConfigMap.
- **Kafka starting point.** It uses a new checkpoint
  `/checkpoints/hourly-demand-simulation` with starting offsets for both
  topics.

## Kafka archive (`components/live-archive`)

All from `e501999`.

- **`archive_to_hdfs.py`.**
  - It subscribes to every non-internal topic and writes each record to HDFS
    as Parquet at `/live_archive/topic=<topic>/ingest_date=<date>`.
  - Each record keeps its original key and value bytes, headers, partition,
    offset and Kafka timestamp.
  - It runs once a minute, checkpointing in `/checkpoints/live-archive`.
- `weather-cutover.md` describes switching to the NOAA replay and live
  Open-Meteo scoring (`deploy/live-weather-values.yaml`).

## Spark SQL (`components/spark-sql`)

All from `e501999`. Image `taxi-spark-sql:0.3.1`.

- **Historical demand publishing** (`publish_historical_demand.py`):
  - It loads finalized hourly pickup counts for 2017–2024 from the HDFS
    feature snapshot into `hourly_demand`.
  - It goes year by year through a staging table, and only for hours before
    2025-01-01 New York time.
  - It skips years already published and uses an advisory lock against
    concurrent runs.
  - It runs as a Helm post-install/upgrade hook. On the cluster it loaded
    4,838,280 zone-hours.
- **JDBC fix** (`features.py`):
  - `Class.forName` and `DriverManager`, called through py4j, can't see a JDBC
    driver added with `--packages`.
  - The new `postgres_connect` creates the driver directly instead.
  - This fixed the failing hook, and `postgres_execute` uses it too.
- The recurring PostgreSQL → HDFS feature preparation writes to the trainer's
  feature path (`HDFS_ML_FEATURES_PATH`).

## Spark ML (`components/spark-ml`)

Images: training `taxi-ml:0.1.0` → `0.2.0` [e501999] → `0.2.4`; scorer
`0.2.1` [e501999] → `0.2.2` [07e7d65] → `0.2.4` [8f606d4].

### Scorer (`score_forecast_hours.py`)

- **Reset safety** [e501999]: before inserting, it re-checks the simulation
  generation under a share lock and drops results from a previous run.
- **Batch per issue time** [07e7d65]:
  - It takes the oldest issue time that still has unscored forecasts and loads
    all of its forecasts: with 7 leads, seven target hours one day apart.
  - It builds features for that span and keeps only the hours that have a
    forecast.
  - It inserts all predictions in one transaction.
  - That is one Spark job per issue time instead of one per hour, so it keeps
    up at speed 300.
  - Hours come back from Spark as epoch seconds, so they don't depend on the
    process time zone.
- **Unchanged:** model choice (the newest model trained through the issue
  time), and forecasts issued before the oldest model's cutoff are skipped.

### Live Open-Meteo scorer (`score_open_meteo.py`) [e501999]

- An alternative for the optional live-weather profile: an hourly CronJob
  fetches the current 7-day forecast, stores it and scores every hour.
- It is not used in the simulation.

### Training (`train_pickup_model.py`)

- **`--through <ISO time with offset>`** [9bb3362]: trains once on hours
  before that time, ignoring newer models and the `--min-new-hours` check.
  It's used for the backfill model that makes the first simulated day
  predictable.
- **Better model** [8f606d4]:
  - The separate zone, weekday and hour categories are replaced by **one
    combined zone × weekday × hour category**, so each zone has its own weekly
    rhythm. Month stays as its own category.
  - A **US-holiday flag** is added: federal holidays plus Christmas Eve, New
    Year's Eve and the day after Thanksgiving, by New York date.
  - Both are computed inside the saved pipeline, so the scorer needs no extra
    inputs.
  - A **rolling window** `--history-days` (default 730) trains only on the
    last 2 years.
  - `regParam` goes from 0.1 to 0.01, with `maxIter` 200.

Accuracy on the last 8 weeks of 2024 (mean absolute error, pickups per
zone-hour; lower is better):

| Variant | MAE |
|---|---|
| Previous model (separate effects, all data since 2017) | 46.4 |
| Zone × weekday × hour average, since 2017 | 28.3 |
| Zone × weekday × hour average, since 2023 | 16.8 |
| New model without holiday flag, since 2023 | 16.9 |
| **New model with holiday flag, since 2023 (deployed)** | **16.8** |
| New model without holiday flag, log target | 17.9 |
| New model with holiday flag, log target | 17.2 |
| Gradient-boosted trees, since 2023 | 18.6 |

Most of the gain comes from the rolling window and the per-zone weekly
pattern. Weather adds little on top of that pattern, and the model is only
slightly better than the matching average baseline.

## Backend (`components/backend`)

All from `e501999`. Image `taxi-backend:0.3.3`. (`11677eb` wrongly bumped the
tag to a non-existent `0.3.4`; `b6816ee` reverted it.)

- **`GET /api/simulation`**: current simulated time, running state, speed and
  generation.
- **`PATCH /api/simulation`**: start or pause, or set speed (1–3600). It
  re-anchors the clock so simulated time stays continuous.
- **`POST /api/simulation/reset`** (`{"confirm": true}`):
  - In one transaction, it resets the clock to 2025-01-01 00:00 New York time,
    paused at speed 1, and increments the generation.
  - It deletes simulated `hourly_demand`, `demand_predictions` and
    `ml_ready_weather_forecasts` rows from that time onward. Historical
    2017–2024 rows stay.
  - It clears the stream progress.
- **`GET /api/weather/forecasts`**: forecast revisions per target hour,
  issued no later than the hour starts.

## Frontend (`components/frontend`)

Image `taxi-frontend:0.3.3` [e501999] → `0.3.4` [11677eb].

- **Simulation controls** (`simulation-controls.tsx`) [e501999]: the sidebar
  shows the simulated New York time, with Start/Pause, a speed field and
  **Reset simulation**, which asks for confirmation first.
- **Live updates without page reloads** [e501999]:
  - The clock is polled every 2 seconds.
  - Data is fetched per date and generation, then filtered to "what was known
    at the simulated time" on the client (`demandAt`, `weatherAt`). Charts and
    numbers update in place.
  - nginx proxies the `/api/events` server-sent events stream unbuffered.
- **What an hour shows at the simulated time** [e501999]:
  - Observations are hidden until the hour has started.
  - Final counts are only shown once the hour is over.
  - Each hour shows the newest prediction issued by the simulated time.
- **Hour states** [e501999]: the hourly chart separates the *current hour*
  from hours *awaiting a final count* (closed by time but not yet finalized),
  so several hours no longer look active at once. Each hour's value now spans
  its whole band; before, it was plotted at the end of the hour, which left
  00:00–01:00 empty.
- **Manhattan weather** [e501999]: it shows the newest Central Park forecast
  available at the simulated time for the selected hour, with its issue time,
  instead of observed conditions.
- **Smoother charts** [11677eb]:
  - The hourly chart plots one point per hour at the band center, joined by a
    `monotone` curve, instead of a flat step per hour.
  - The daily trend lines use the same curve type.
- Demand and weather types and the service layer were simplified around
  these PostgreSQL-backed endpoints. The docs (`docs/data-services.md`,
  README) were updated.

## Deployment (`deploy/`)

- **New Helm templates** [e501999]:
  - `historical-demand.yaml`: the historical publish hook.
  - `live-archive.yaml`: the Kafka-to-HDFS archive.
  - `noaa-replay.yaml` and `ml-open-meteo.yaml`: the optional live-weather
    profile.
  - `ml-prediction.yaml` gained `ml.prediction.source`, either `postgres` or
    `open-meteo`.
  - `files/` holds symlinks to the component scripts the chart embeds.
- **`values.yaml`** [e501999]:
  - Images moved to the `frederiklindandersen` Docker account.
  - New sections `liveArchive` and `noaaReplay`, plus prediction source and
    schedule settings.
  - `sparkSql.publishHistoricalDemand`.
  - The unused `weatherTable` setting was removed.
- **`simulation-values.yaml`** (the profile the cluster runs):
  - Feature path `/processed/features-metric` and model root
    `/models/pickup-regression-metric`.
  - Training enabled, prediction from PostgreSQL, Kafka archive enabled,
    historical publish enabled.
  - Images in its latest version: `taxi-spark-sql:0.3.1`, `taxi-ml:0.2.4`
    (training and prediction), `taxi-backend:0.3.3`, `taxi-frontend:0.3.4`.
- **`live-weather-values.yaml`** [e501999]: an overlay that turns on NOAA
  replay and live Open-Meteo scoring.
- **`simulation.md`**:
  - The rollout guide: migrations, Helm, producers [e501999].
  - A *Backfill model for the first simulated week* section [9bb3362],
    updated for `0.2.4` [8f606d4].

## Cluster operations (not in git)

Namespace `bd-gr-02`. Helm release `taxi-platform` revisions 15–20.

- **Failed upgrade, fixed.** Revision 15 failed on the historical publish hook
  (the JDBC bug). After the fix, revision 16 loaded 2017–2024.
- **Producers.** Both producers were replaced with the clock-aware images, and
  the simulation was reset.
- **Cleanup.**
  - Removed an extra `live-event-archiver` Deployment that wasn't in the repo,
    and its ConfigMap. Its output never reached `/live_archive`.
  - Removed old finished or failed Jobs (`taxi-preview-*`, `taxi-publish`,
    `weather-forecast-*`, the initial training Job), the stuck `taxi-import`
    pod and an orphaned Spark executor pod.
  - Removed the unused HDFS checkpoints `/checkpoints/hourly-demand` and
    `/checkpoints/live-event-archiver`.
- **Forecast archive.** Regenerated with 1- to 7-day leads for target hours
  from 2025-01-01 to 2026-09-30: 107,177 forecasts, 15,311 per lead. The new
  archive is at `/raw/weather/forecast_archive.jsonl`. The previous 1- to 2-day
  archive is kept as `/raw/weather/forecast_archive_2day_leads.jsonl`.
- **Models** in `/models/pickup-regression-metric`:
  - `through-1735707600` (data through 2025-01-01 00:00 New York): the regular
    model. Its 24-hour check (2024-12-31) went from 47.0 to 23.6, against a
    baseline of 24.0.
  - `through-1735102800` (data through 2024-12-25 00:00 New York): the
    backfill model. Its 24-hour check (2024-12-24) went from 55.1 to 18.3,
    against a baseline of 19.3.
  - The previous models were moved to `/models/pickup-regression-metric-additive-backup`.
- **Simulation state.**
  - Generation 2.
  - All forecasts from 2024-12-25 onward are scored with the new models.
  - The clock is paused at 2025-01-01 06:20 New York time.

## Known issues

- During the 7-day rollout the backend missed its liveness checks and was
  restarted once. Even `/healthz`, which does no database work, timed out, so
  the Node process was blocked; a large API response is suspected but not
  confirmed.
- Spark training jobs log a `configmaps is forbidden` error at shutdown. The
  service account cannot delete Spark's executor ConfigMaps. The jobs still
  complete.
- `/live_archive` still contains Kafka events from earlier simulation runs.
  They carry their generation, so they can be told apart.
