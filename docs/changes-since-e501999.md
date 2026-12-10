# Changes since e501999

Covers commits `11677eb` to `8f606d4` on `main` (2026-12-10), grouped by
component, plus the cluster operations that are not in git. Commit `e501999`
itself (shared simulation clock, reset, Postgres-side hour closing, historical
demand publishing, Kafka archive) is the starting point and is not repeated
here.

| Commit | Summary |
|---|---|
| `11677eb` | Smooth demand charts with monotone curves |
| `b6816ee` | Restore backend image tag to 0.3.3 |
| `07e7d65` | Extend forecast horizon to 7 days and score forecasts per issue time |
| `9bb3362` | Add backfill model cutoff so the first simulated day gets predictions |
| `8f606d4` | Train per-zone weekly pattern with holiday flag on a 2-year window |

## Frontend (`components/frontend`)

Image: `taxi-frontend:0.3.3` → `0.3.4`.

- **Hourly demand chart** (`src/components/explorer/hourly-chart.tsx`): each
  hour was drawn as a flat step across its band (two points per hour). It now
  plots one point per hour at the band center, joined by a `monotone` curve,
  which is smooth without overshooting the real values. The current-hour and
  "awaiting final count" markers use the same points, so the separate
  `partialData` series is gone. Hour selection and keyboard navigation are
  unchanged.
- **Daily demand chart** (`src/components/overview/demand-charts.tsx`): the
  predicted and completed-day observed lines use `type="monotone"` too.

## Backend (`components/backend`)

No code changes. `11677eb` accidentally bumped the backend tag to a
non-existent `0.3.4` together with the frontend; `b6816ee` restored `0.3.3`.

## Weather forecast (`components/weather-forecast`)

- **7-day forecast horizon** (`download_archive.py`): `LEAD_DAYS` changed from
  `(1, 2)` to `1..7`. The Open-Meteo Previous Runs archive now yields seven
  forecasts per target hour, issued 7, 6, … 1 days before it. Predictions
  therefore reach 7 days ahead and are revised once a day, instead of 48 hours
  ahead with two revisions.
- The README describes the 1- to 7-day leads.
- The replay itself (`replay_archive.py`) is unchanged; it reads whatever
  archive is in HDFS when its pod starts.

## Spark ML (`components/spark-ml`)

Image: training `taxi-ml:0.2.0` → `0.2.4`, scorer `taxi-ml:0.2.1` → `0.2.4`
(intermediate tags `0.2.2` and `0.2.3` were deployed along the way).

### Scorer (`score_forecast_hours.py`)

- **Scores per issue time instead of per forecast hour.** It takes the oldest
  issue time that still has unscored forecasts, loads all of its forecasts
  (with 7 leads: seven target hours, one day apart), builds features for that
  span, keeps only the hours that have a forecast, and inserts all predictions
  in one transaction. One Spark job per issue time instead of one per hour, so
  it keeps up with the 7× forecast volume at simulation speed 300.
- Scored hours are returned from Spark as epoch seconds, so the inserted
  `pickup_hour` does not depend on the Python process time zone.
- Behaviour otherwise unchanged: model choice (newest model trained through the
  issue time), skipping forecasts issued before the oldest model's cutoff, and
  the simulation-generation check before inserting.

### Training (`train_pickup_model.py`)

- **Combined zone × weekday × hour category** replaces the separate zone,
  weekday and hour-of-day categories, so each zone has its own weekly rhythm.
  Month is kept as its own category.
- **US-holiday flag**: federal holidays plus Christmas Eve, New Year's Eve and
  the day after Thanksgiving (2009–2035), evaluated on the New York date.
- The combined category and the holiday flag are computed **inside the saved
  pipeline** from `zone_id`, `weekday`, `hour_of_day` and `pickup_hour`, so the
  scorer needed no changes to supply them.
- **Rolling training window** `--history-days` (default 730): only the last two
  years before the newest hour are used.
- Lighter regularization: `regParam` 0.1 → 0.01, `maxIter` 200.
- **`--through <ISO time with offset>`**: trains once on hours before that time,
  ignoring newer published models and the `--min-new-hours` check. Used for the
  backfill model below.

Measured on the last 8 weeks of 2024 (mean absolute error, pickups per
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
pattern. Weather adds little on top of that pattern, and the new model is only
slightly better than the matching average baseline.

## Deployment (`deploy/`)

- `simulation-values.yaml`: frontend `0.3.4`, backend `0.3.3`, training and
  prediction images `taxi-ml:0.2.4`.
- `simulation.md`: new section *Backfill model for the first simulated week*,
  with the one-off command that creates the `--through 2024-12-25` training
  Job from the training CronJob.
- Helm chart templates are unchanged.

## Cluster operations (not in git)

Namespace `bd-gr-02`. Helm release `taxi-platform` revisions 17–20.

- **HDFS forecast archive**: regenerated with 1- to 7-day leads for target
  hours from 2025-01-01 to 2026-09-30: 107,177 forecasts, 15,311 per lead.
  The new archive is at `/raw/weather/forecast_archive.jsonl`. The previous
  1- to 2-day archive was kept as `/raw/weather/forecast_archive_2day_leads.jsonl`.
- **Models** in `/models/pickup-regression-metric`:
  - `through-1735707600` (data through 2025-01-01 00:00 New York): the regular
    model. Its 24-hour check (2024-12-31) went from 47.0 to 23.6, against a
    baseline of 24.0.
  - `through-1735102800` (data through 2024-12-25 00:00 New York): a backfill
    model, so the forecasts issued Dec 25–31 can be scored without lookahead.
    That makes 2025-01-01 the first simulated day with predictions. Its
    24-hour check (2024-12-24) went from 55.1 to 18.3, against a baseline of 19.3.
  - The previous models were moved to `/models/pickup-regression-metric-additive-backup`.
- **Simulation**: reset to generation 2 for the 7-day archive. Simulation
  predictions were deleted and rescored with the new models. The clock is
  paused at 2025-01-01 06:20 New York time.
- **Earlier cleanup** (same day, before this range): an extra
  `live-event-archiver` Deployment that was not in the repo was removed. Old
  finished jobs and the unused HDFS checkpoints `/checkpoints/hourly-demand`
  and `/checkpoints/live-event-archiver` were also removed.

## Known issues

- During the 7-day rollout the backend missed its liveness checks and was
  restarted once. Even `/healthz`, which does no database work, timed out, so
  the Node process was blocked; a large API response is suspected but not
  confirmed.
- Spark training jobs log a `configmaps is forbidden` error at shutdown. The
  service account cannot delete Spark's executor ConfigMaps. The jobs still
  complete.
