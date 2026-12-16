# Spark SQL

One-time batch job (`build_features.py`) that turns the historical data into
1. the training feature table for the MLlib component, and
2. the history the live side needs in PostgreSQL (with `--postgres`).

Both outputs are built from the same cleaned hourly counts and weather, so they always agree.
The feature logic is in `features.py`, shared with the recurring job that adds new
(2025+) simulated hours with observed weather from Postgres to the training table.

**In:**  `/historical/taxi` (monthly Yellow Taxi parquet), `/historical/weather` (NOAA LCD CSV per year),
`/historical/reference/taxi_zone_lookup.csv`
**Out:** `/processed/features` (parquet, partitioned by `year`), and with `--postgres` the tables below

### `/processed/features`

One row per Manhattan zone per hour. Hours with no trips are included with `trip_count = 0`.

| Column | Type | Meaning |
|---|---|---|
| `zone_id` | int | Pickup zone (69 Manhattan zones) |
| `pickup_hour` | timestamp_ntz | Hour the trips started in (plain local clock time, no time zone, so it reads the same in any session) |
| `year`, `month` | int | Calendar fields (`year` is also the partition folder) |
| `weekday` | int | 1 = Sunday ... 7 = Saturday |
| `hour_of_day` | int | 0-23 |
| `trip_count` | long | **Label:** pickups in that zone and hour |
| `temperature` | double | Degrees C |
| `precipitation` | double | Trace ("T") counted as 0.0 |
| `humidity` | double | Relative humidity, % |
| `wind_speed` | double | km/h (NOAA reports m/s; converted to match the Open-Meteo forecasts) |

### PostgreSQL (with `--postgres`)

Appends to the tables defined in `database/schema.sql` (database `taxi_demo`):

| Table | What this job writes |
|---|---|
| `hourly_demand` | `pickup_hour` (timestamptz), `zone_id`, `trip_count`, `is_final = TRUE`. Only zone-hours with trips. |
| `weather_observations` | One row per NOAA `FM-15` report: `observed_at` (timestamptz), `report_type`, `temperature_c`, `precipitation_mm`, `relative_humidity_pct`, `wind_speed_mps`, `present_weather`, `sky_conditions` |

- **Times:** our data is New York clock time; it is converted to real instants with the zone
  name `America/New_York`, so daylight saving is handled (UTC-5 in winter, UTC-4 in summer).
  Never use a fixed `-05` offset.
- **Shared tables:** the job never truncates. It deletes its own rows for the loaded years,
  then appends, so re-runs don't duplicate. `--postgres` refuses `--end-year` 2025 or later,
  so the live data is never touched.
- Connection settings: `POSTGRES_HOST`, `POSTGRES_PORT` (pipeline ConfigMap),
  `POSTGRES_USER`, `POSTGRES_PASSWORD` (Secret `taxi-platform-postgresql`) and
  `POSTGRES_DB=taxi_demo` (set in the job yaml, because the ConfigMap says `taxi`).

Notes
- Default range is 2017-2024. Zone IDs (`PULocationID`) do not exist in the 2009 to mid-2016 files, which only have pickup coordinates.
- Only hourly `FM-15` weather reports are used; missing hours are filled with the last known reading
  (in the feature table only; Postgres gets the hours that were actually reported).
- All weather is metric. The job stops if a weather year's mean temperature is above 30, which
  would mean an imperial (Fahrenheit) LCD export.
- Each taxi month is read and aggregated on its own, so schema differences between years do not matter.
- 2025 is kept out of `/historical`; it is the data replayed by the streaming part.

## Run locally (small sample)

```console
python3 -m venv .venv && source .venv/bin/activate   # fish: activate.fish
pip install -r requirements.txt                      # needs Java 17+
python build_features.py --start-year 2023 --end-year 2023
```

Defaults read from `data/` and write to `out/features` (both git-ignored). Needs one taxi parquet,
the matching weather CSV and `taxi_zone_lookup.csv` in `data/`. Without `--postgres` no database is needed.

## Publish and deploy with Helm

From the repository root, publish the image tag configured in the chart's
`sparkSql.image` value. Use a new tag and update that value for later releases.

```sh
docker buildx build --platform linux/amd64 --push \
  -t frederiklindandersen/taxi-spark-sql:0.4.0 components/spark-sql
helm upgrade --install taxi-platform deploy/helm/taxi-platform
```

The Helm job uses the scripts packaged in the image. It does not pass `--postgres` yet. The historical files must
already be in HDFS when the job creates a fresh snapshot. An existing snapshot
with `_SUCCESS` is reused. If the output directory exists without `_SUCCESS`,
the job fails and leaves it available for inspection. For a private Docker Hub
image, list the existing Kubernetes pull secret in `sparkSql.imagePullSecrets`.

## Run the standalone job in the cluster

The standalone Job runs the script in the public `apache/spark`
image and mounts the scripts from a ConfigMap (re-create it whenever a script changes):

```console
kubectl -n bd-gr-02 create configmap build-features-script \
    --from-file=build_features.py=build_features.py --from-file=features.py=features.py \
    --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f build-features-job.yaml
kubectl -n bd-gr-02 logs -f job/build-features
kubectl -n bd-gr-02 delete job build-features     # before re-running
```

`build-features-job.yaml` is set up for 2017–2024 and writes `/processed/features` plus the
Postgres tables `hourly_demand` and `weather_observations` (database `taxi_demo`).
Change the year range and output path for a smaller run. The job runs Spark in
local mode inside one pod. The standalone job overwrites its output path.

## Recurring job: new observations for retraining

`prepare_training_observations.py` adds the simulated hours observed since the last run to
the training feature table, so the MLlib job retrains on history + new data. The Helm chart
runs it as the CronJob `taxi-platform-ml-training-prep` (`ml.trainingPrep`, at :50 every
hour, ten minutes before training) with this component's image, on the table and model
root the training job uses (`/processed/features-metric` and
`/models/pickup-regression-metric` in the simulation profile).

**In:** Postgres `hourly_demand` (final hours only) and `weather_hourly_observations`
(observed NOAA weather per closed hour, written by the weather stream, already in the
training units), read over JDBC with a query so Postgres only returns the new hours. Times
are converted from timestamptz to New York clock time in the query.
**Out:** appended to the feature table, same schema and same feature logic (`features.py`).

- **Weather = observations**, like 2017–2024, so the whole table uses one definition. The
  model still predicts from forecasts.
- **Which hours:** from the hour after the newest one already in the table (or `--start`,
  default 2025-01-01, on the first run) up to, but not including, the newest final hour in
  `hourly_demand`, and only through the newest closed weather hour. A run with nothing new
  does nothing.
- **Resets:** the live years (>= `--start`) belong to one simulation generation, recorded in
  `<out>/_live_generation`. When the generation changes, the job deletes those partitions and
  the models in `--model-root` trained after `--start` (`through-N` with N after
  2025-01-01 00:00 New York), then rebuilds from the new run. The 2017–2024 data and models
  are kept. If a reset happens while the job runs, nothing is written.
- Manhattan is filtered again here.
- Hours with no weather before them are dropped with a warning.
- `--dry-run` shows the new rows without writing them.

```console
kubectl -n bd-gr-02 create job --from=cronjob/taxi-platform-ml-training-prep prepare-manual
kubectl -n bd-gr-02 logs -f job/prepare-manual
```
