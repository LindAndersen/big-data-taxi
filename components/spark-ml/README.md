# Hourly pickup model

The cluster's `/processed/features` Parquet dataset already has one row per
zone and completed hour, including zero-pickup hours. The Helm training job
reads it directly.

## Optional preparation from pickup-level inputs

Use `prepare_hourly.py` when the source feeds contain individual pickups and
weather measurements. On the existing cluster dataset, start at
[Train the pickup-count model](#train-the-pickup-count-model).

| Parquet path | Required columns |
| --- | --- |
| `/processed/taxi` | `zone_id` (int), `pickup_timestamp` (timestamp), one row per pickup |
| `/processed/weather` | `weather_timestamp` (timestamp), `temperature`, `precipitation`, `humidity`, `wind_speed` (numeric) |

Weather can include `zone_id` (int) for zone-specific readings. Without that
column, all zones share the same weather feed. Publish one reading per timestamp
and zone (or per timestamp for a shared feed). Timestamps represent instants.

Run the job after the upstream writer confirms that both feeds have committed
the records needed for the requested range. `--complete-through` is the
exclusive upper bound, so a value of 15:00 includes 14:00–15:00. The replay
orchestrator supplies this bound from committed progress. Supply the full list
of zones to predict for, including ones with no pickups in the range.

### Run preparation

For local runs, use Python 3.10+ and Java 17+. Install Spark and the Python
dependencies with `python -m pip install pyspark==4.1.4 -r components/spark-ml/requirements.txt`.

To publish the cluster image, run this from the repository root with a registry
the cluster can pull from and the platform used by its nodes.

```sh
IMAGE='<registry>/taxi-ml:0.1.0'
docker buildx build --platform linux/amd64 --push -t "$IMAGE" components/spark-ml
```

The image supplies Spark 4.1.4 and packages the scripts under `/opt/taxi-ml`.
Use the published tag for `spark.kubernetes.container.image` and submit a
script with an image-local URI such as `local:///opt/taxi-ml/train_pickup_model.py`.

The default paths resolve through Spark's Hadoop filesystem configuration.
Pass fully qualified paths when the default filesystem differs from the
processed data filesystem.

```sh
spark-submit components/spark-ml/prepare_hourly.py \
  --taxi hdfs://taxi-platform-namenode:8020/processed/taxi \
  --weather hdfs://taxi-platform-namenode:8020/processed/weather \
  --output hdfs://taxi-platform-namenode:8020/processed/hourly_features \
  --start 2025-01-01T00:00Z \
  --complete-through 2025-01-08T00:00Z \
  --zones 42 43 44
```

Each run replaces the output snapshot with the supplied range. Use a dedicated
output path separate from the input datasets. To extend a snapshot, keep the
same start and advance the completion bound. Use one writer per output path.

### Preparation output

`zone_id`, `pickup_hour`, `year`, `month`, `weekday`, `hour_of_day`,
`trip_count`, `temperature`, `precipitation`, `humidity`, `wind_speed`.

The hour key is a timestamp bucketed in UTC, and the calendar fields default
to New York local time. Set `--calendar-timezone` to use a different zone.
Weekday runs from Sunday (1) to Saturday (7), matching the cluster dataset.

Weather comes from the latest measurement at or before the hour starts,
within `--weather-max-age-minutes` (30 by default). Missing or stale weather
leaves the weather fields null while preserving the pickup count. Precipitation
is the value reported by that reading in source units. Hourly precipitation
totals require knowing the source field's measurement convention.

## Train the pickup-count model

The trainer defaults to the cluster dataset at `/processed/features`. The
sampled cluster partition stores `pickup_hour` as `timestamp_ntz`. Pass
`--pickup-hour-timezone` with the timezone confirmed by the data producer
(for example, `UTC` if those wall-clock values represent UTC). Set
`--calendar-timezone` on the prediction job to match the timezone the producer
used for `month`, `weekday`, and `hour_of_day`. A wall-clock timestamp cannot distinguish
the two occurrences of an hour when local clocks fall back.

If using the preparation job, pass its separate output path explicitly and
run the trainer after preparation finishes publishing a snapshot. It can
be invoked repeatedly by the cluster orchestrator. By default it waits for 168
distinct completed hours on the first run and for 168 additional hours after the
latest published model on subsequent runs. Keep the historical hours in the
input snapshot so each update can train on them. Schedule preparation and training
sequentially because preparation replaces the input snapshot.

```sh
spark-submit components/spark-ml/train_pickup_model.py \
  --features hdfs://taxi-platform-namenode:8020/processed/features \
  --pickup-hour-timezone America/New_York \
  --model-root hdfs://taxi-platform-namenode:8020/models/pickup-regression \
  --min-new-hours 168 \
  --validation-hours 24
```

For the optional preparation job's UTC timestamps, use its output path and
omit `--pickup-hour-timezone`. Use a fresh model root if you trained a model
before the switch to `wind_speed` and Sunday-first weekdays.

The model is a ridge regression (`regParam=0.01`) with a combined
zone × weekday × hour category, so each zone has its own weekly rhythm, plus
month, a US-holiday flag and the four weather values. The combined category and
the holiday flag are computed inside the saved pipeline from `zone_id`,
`weekday`, `hour_of_day` and `pickup_hour`, so the scorer needs no extra inputs.
Missing weather gets a filled value and a separate missingness indicator. The
pipeline clips predictions to zero or above.

Training uses a rolling window of the last `--history-days` days (default 730)
before the newest hour. Older demand levels (pre-2023 volumes, the 2020
collapse) made the model markedly worse. On the last 8 weeks of 2024 the MAE
went from 46.4 (separate zone/weekday/hour effects, all data since 2017) to
16.8 pickups per zone-hour.

`--through <ISO time with offset>` trains once on hours before that time,
ignoring newer published models. Use it to publish a backfill model for
forecasts issued before the regular models' cutoff; see
[the simulation guide](../../deploy/simulation.md).

The job holds out the latest completed hours and reports mean absolute error
in pickups per zone-hour. The baseline uses the training mean for the same
zone, weekday, and hour, falling back to the overall training mean for unseen
combinations. After evaluation the job refits on the full snapshot.

Each published version is a `through-<epoch-seconds>` directory under the model
root. The timestamp is the exclusive UTC completion bound. The directory holds
the Spark `PipelineModel` under `model/` and the holdout results under
`metrics/`. A repeat run over the same snapshot leaves the existing version
in place. Cluster scheduling and forecast serving are separate from this job.

## Predict pickups from weather forecasts

### Fetch forecasts on the simulation clock and score them

`score_forecast_hours.py` is the prediction service (`taxi-platform-ml-predict`). On every
loop it first fetches the forecasts that exist at the current simulation time, then scores
the ones without predictions.

**Fetching** ([open_meteo_forecasts.py](open_meteo_forecasts.py)): Open-Meteo's
[Previous Runs API](https://open-meteo.com/en/docs/previous-runs-api) stores what the GFS
model (`gfs_global`) forecast for each hour 1 to 7 days in advance, for Central Park
(40.7829, −73.9654): `temperature_2m`, `precipitation`, `relative_humidity_2m` and
`wind_speed_10m`, at `_previous_day1` … `_previous_day7`.

- A forecast with lead N for target hour V counts as issued at V − N days; Open-Meteo
  doesn't publish the exact run time.
- The API returns every lead for every hour, including leads that would be in the future of
  the simulation. The service only stores forecasts issued at or before the simulation time
  and after the newest one already stored, so each simulated hour adds seven forecasts (one
  per lead).
- At the start of a run (2025-01-01 00:00 New York, also after every reset) it stores all
  forecasts already issued for the coming week, so the first simulated day has predictions.
- Results are cached by target day, and one request covers 16 days, so Open-Meteo is called
  about once per two simulated weeks. If it can't be reached, the service logs it, keeps
  scoring what it has and retries a minute later. The pod needs HTTPS access to
  `previous-runs-api.open-meteo.com`.
- Forecasts are inserted only if the simulation generation hasn't changed meanwhile.

**Scoring:** when idle it checks PostgreSQL every five seconds.
It takes the oldest issue time with unscored forecasts and scores all of its
target hours at once (with 1- to 7-day leads, seven hours a day apart) across
all zones in `public.taxi_zones`, using the latest published model trained
through that issue time or earlier. The worker keeps the model loaded between
batches. It inserts all the estimates for an issue time in one transaction into
`public.demand_predictions`. A retry leaves existing estimates intact.
A newer issue time creates a new revision for the same target hour.

Apply [the forecast schema](../../database/README.md#apply-the-forecast-schema) first.
The service fills `public.ml_ready_weather_forecasts` itself; the dashboard reads the same
table. Each row is an immutable Central Park forecast for a target hour and issue time.

| Columns | Contract |
|---|---|
| `valid_hour` | `timestamptz` at the start of the target UTC hour |
| `issued_at` | `timestamptz` when the forecast was available in the prediction timeline |
| `temperature`, `precipitation`, `humidity`, `wind_speed` | `double precision` in the units and intervals used to train the model |

Expose only revisions that are ready to score. A row represents the whole
hour and can have null weather values if the source reported them missing.
The scorer uses the model's existing missing-weather handling. It skips
revisions issued after the target hour starts or before the earliest
available model's training cutoff. `hourly_demand.is_final` can be used
separately to evaluate predictions when actuals are available.

After the forecast relation is available, set `ml.prediction.enabled=true`
when upgrading the chart. The chart's default scorer image is `frederiklindandersen/taxi-ml:0.2.1`; the
simulation profile uses `0.3.0`, which fetches the forecasts from Open-Meteo itself
(`0.2.4` scored forecasts that arrived through Kafka). Set `ml.prediction.image` when publishing a newer tag.
`ml.prediction.database` defaults to `taxi_demo`. The scorer uses the
platform's PostgreSQL connection configuration and credentials.

### Score a forecast snapshot from HDFS

`predict_pickups.py` consumes hourly forecast Parquet from
`/processed/weather_forecasts` by default. A forecast producer must publish
these columns:

| Column | Meaning |
| --- | --- |
| `valid_hour` (timestamp) | UTC hour boundary for the hour being forecast |
| `issued_at` (timestamp) | When the forecast became available to the pipeline |
| `temperature`, `precipitation`, `humidity`, `wind_speed` (numeric) | Forecast values using the training features' units and measurement conventions |
| `zone_id` (optional int) | Zone for the forecast. Omit the column for a shared forecast. |

Publish one row per valid hour, issuance time, and zone (or per valid hour and
issuance time for a shared feed). The job uses the most recent eligible
forecast for each target zone-hour and the latest model whose training cutoff
is at or before `--as-of`. The start is inclusive and the end is exclusive.
Use the same calendar timezone and zone list as hourly preparation.

```sh
spark-submit --py-files components/spark-ml/prepare_hourly.py \
  components/spark-ml/predict_pickups.py \
  --forecasts hdfs://taxi-platform-namenode:8020/processed/weather_forecasts \
  --model-root hdfs://taxi-platform-namenode:8020/models/pickup-regression \
  --output hdfs://taxi-platform-namenode:8020/processed/pickup_predictions \
  --as-of 2025-01-08T20:30Z \
  --start 2025-01-09T00:00Z \
  --end 2025-01-10T00:00Z \
  --zones 42 43 44
```

The output is a Parquet snapshot with `zone_id`, `pickup_hour`, `prediction`,
`forecast_issued_at`, `prediction_as_of`, and `model_complete_through_epoch`.
A null `forecast_issued_at` identifies a prediction made through the model's
missing-weather fallback. The prediction is a nonnegative estimate and may be
fractional. Reuse an output path to replace a snapshot or choose a separate
path for each run to keep prediction history.

This job expects the forecast dataset to be available when invoked. The
training job currently validates against observed weather. To measure
forecast-driven accuracy, score archived forecasts using the intended
prediction lead time and compare the results to completed pickup counts.
