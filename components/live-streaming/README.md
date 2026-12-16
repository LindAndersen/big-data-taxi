# Live streaming

[stream_to_postgres.py](stream_to_postgres.py) is a Spark Structured Streaming job with two streams
from Kafka into the `taxi_demo` database:

- **Taxi:** replayed taxi trips (`taxi-pickups`, producer: [Taxi-live](../Taxi-live)). Counts pickups
  per Manhattan zone per hour and writes them to `hourly_demand`.
- **Weather:** NOAA Central Park observations (`weather-observations`, producer:
  [replay_noaa.py](../weather-forecast/replay_noaa.py)). Each report is stored in
  `weather_observations`, and PostgreSQL averages every closed hour into
  `weather_hourly_observations` for retraining. 2017–2024 observations come from the
  [batch job](../spark-sql).

Both topics carry plain Avro binary (no Schema Registry header) written with the schemas
in [`deploy/helm/taxi-platform/files/avro`](../../deploy/helm/taxi-platform/files/avro).
The job reads them with `from_avro` in `PERMISSIVE` mode, so a message that doesn't match
its schema is dropped instead of stopping the stream. In the cluster the schemas come from
the chart's `taxi-platform-avro-schemas` ConfigMap (`AVRO_SCHEMA_DIR=/schemas`); locally the
repository copy is used.

Forecasts don't pass through this job: the prediction service fetches them from Open-Meteo
(see [spark-ml](../spark-ml/README.md)).

## How it works

- Trips are counted by the hour they **happened** in, not when they arrived, so replay speed doesn't matter.
- Spark groups each microbatch by zone and pickup hour. PostgreSQL adds those
  counts to the open hour and commits immediately, so the dashboard can show
  pickups while the hour is still open.
- PostgreSQL finalizes an observed hour when the latest pickup timestamp reaches
  10 minutes after the hour ends. Finalized counts stay fixed and omitted zones
  are written with zero pickups.
- Only zones in the backend's `taxi_zones` table (Manhattan) are kept.
- `pickup_hour` is stored as a UTC instant (the trips are New York clock time).
- Weather reports are passed to `apply_weather_observation_batch`
  ([weather_stream.sql](../../database/weather_stream.sql)). It stores the reports of the
  current generation and closes every hour before the newest report's hour: the average
  temperature, precipitation and humidity, and wind converted from m/s to km/h (the
  training units). A closed hour is never changed again.
- Progress is saved in a checkpoint, so a restarted job continues where it stopped.
  PostgreSQL records the last applied Spark batch with the counts in one transaction
  so retries of a committed batch do not add pickups again.

## Run in the cluster

Apply the [forecast schema](../../database/README.md#apply-the-forecast-schema),
[taxi accumulator](../../database/README.md#apply-the-taxi-stream-accumulator),
[weather accumulator](../../database/README.md#apply-the-weather-stream-accumulator),
and [change notifications](../../database/README.md#apply-change-notifications)
to `taxi_demo` first. From this directory, publish the image named in the
Deployment and apply the manifest.

```console
docker buildx build --platform linux/amd64 --push \
    -t frederiklindandersen/taxi-streaming:0.2.0 .
kubectl apply -f live-streaming-deployment.yaml
kubectl -n bd-gr-02 logs -f deploy/live-streaming
```

After changing the script, publish a new image tag and update the Deployment.
The Avro topics are new, so the Deployment reads them from the earliest offset with
fresh checkpoints (`/checkpoints/live-streaming-avro`). The old JSON topics
(`taxi-events`, `weather-events`) are no longer read; their records stay in the
[live archive](../live-archive). `STARTING_OFFSETS` and `WEATHER_STARTING_OFFSETS` only
apply to a first start without a checkpoint.

For an intentional reset, use the dashboard's Reset button or
`POST /api/simulation/reset`. It increments the simulation generation and
clears `taxi_stream_progress`; the stream keeps its checkpoint and PostgreSQL
drops increments and observations from older generations, so no new checkpoint or
stream ID is needed.

## Run locally

Needs Docker, Python and Java 17+. Apply the backend's schema (`database/`) to the local Postgres first.

```console
docker compose up -d                 # Kafka on localhost:9092, Postgres on localhost:55432
docker compose exec postgres createdb -U taxi taxi_demo
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/schema.sql
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/forecast_schema.sql
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/simulation_clock.sql
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/taxi_stream.sql
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/weather_stream.sql
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/notifications.sql
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/seed_zones.sql
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python stream_to_postgres.py        # on VPN: SPARK_LOCAL_IP=127.0.0.1 python stream_to_postgres.py
```

To send data, run the producers against `localhost:9092` with a simulation clock URL:
`continuous.py` (topic `taxi-pickups`) and `replay_noaa.py` (topic `weather-observations`).
The console producer can't send Avro, so `producer.py` only previews trips now.
Start over with `docker compose down -v && rm -rf out`.
