# Live streaming

[stream_to_postgres.py](stream_to_postgres.py) is a Spark Structured Streaming job with two streams
from Kafka into the `taxi_demo` database:

- **Taxi:** replayed taxi trips (`taxi-events`, producer: [Taxi-live](../Taxi-live)). Counts pickups
  per Manhattan zone per hour and writes them to `hourly_demand`.
- **Weather:** Central Park forecasts (`weather-events`, `event_type` `weather.forecast`,
  producer: [weather-forecast](../weather-forecast)). Each revision is written to
  `ml_ready_weather_forecasts` for prediction and recurring feature preparation.
  Historical observations are handled by the [batch job](../spark-sql).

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
- Each forecast revision is written as it arrives. The target hour and fetch time
  are stored as UTC instants. A duplicate target hour and fetch time keeps the
  original row, while a later fetch adds a new revision.
- Progress is saved in a checkpoint, so a restarted job continues where it stopped.
  PostgreSQL records the last applied Spark batch with the counts in one transaction
  so retries of a committed batch do not add pickups again.

## Run in the cluster

Apply the [forecast schema](../../database/README.md#apply-the-forecast-schema),
[taxi accumulator](../../database/README.md#apply-the-taxi-stream-accumulator),
and [change notifications](../../database/README.md#apply-change-notifications)
to `taxi_demo` first. From this directory, publish the image named in the
Deployment and apply the manifest.

```console
docker buildx build --platform linux/amd64 --push \
    -t frederiklindandersen/taxi-streaming:0.1.3 .
kubectl apply -f live-streaming-deployment.yaml
kubectl -n bd-gr-02 logs -f deploy/live-streaming
```

After changing the script, publish a new image tag and update the Deployment.
The forecast stream has its own `weather-forecasts` checkpoint and starts at the
earliest retained Kafka offset by default. The shared cluster Deployment pins
`STARTING_OFFSETS` and `WEATHER_STARTING_OFFSETS` to the clean simulation boundary.
Spark uses these offsets on the first start and uses its checkpoints on restarts.

The incremental taxi stream uses the new `taxi-increments` checkpoint. For
cutover from the older stream, verify Kafka still retains the simulation start
offset and that there are no existing partial counts from those offsets.
Re-reading that range rebuilds open counts while preserving finalized hours.
For an intentional reset, use the dashboard's Reset button or
`POST /api/simulation/reset`. It increments the simulation generation and
clears `taxi_stream_progress`; the stream keeps its checkpoint and PostgreSQL
drops increments and forecasts from older generations, so no new checkpoint or
stream ID is needed.

## Run locally

Needs Docker, Python and Java 17+. Apply the backend's schema (`database/`) to the local Postgres first.

```console
docker compose up -d                 # Kafka on localhost:9092, Postgres on localhost:55432
docker compose exec postgres createdb -U taxi taxi_demo
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/schema.sql
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/forecast_schema.sql
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/taxi_stream.sql
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/notifications.sql
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/seed_zones.sql
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python stream_to_postgres.py        # on VPN: SPARK_LOCAL_IP=127.0.0.1 python stream_to_postgres.py
```

To send data, pipe the output of `producer.py --preview` (see its README) into
`docker compose exec -T kafka /opt/kafka/bin/kafka-console-producer.sh --bootstrap-server localhost:9092 --topic taxi-events`.
For forecasts, pipe the output of `python ../weather-forecast/forecast.py` into the
same command with `--topic weather-events`.
Start over with `docker compose down -v && rm -rf out`.
