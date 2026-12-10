# Live streaming

[stream_to_postgres.py](stream_to_postgres.py) is a Spark Structured Streaming job with two streams
from Kafka into the backend's tables in the `taxi_demo` database (schema: `database/schema.sql`):

- **Taxi:** replayed taxi trips (`taxi-events`, producer: [Taxi-live](../Taxi-live)). Counts pickups
  per Manhattan zone per hour and writes them to `hourly_demand`.
- **Weather:** replayed NOAA Central Park observations (`weather-events`, `event_type`
  `weather.observation`). Each report is written to `weather_observations`. Emil's Open-Meteo
  forecasts on the same topic are ignored. [replay_weather.py](replay_weather.py) shows the message
  format; in the cluster nothing sends these messages yet.

## How it works

- Trips are counted by the hour they **happened** in, not when they arrived, so replay speed doesn't matter.
- An hour is written once it's finished: when a trip 10 minutes past its end arrives (the watermark).
  Later trips for that hour are ignored, so **replays must move forward in time**.
- Only zones in the backend's `taxi_zones` table (Manhattan) are kept.
- `pickup_hour` is stored as a UTC instant (the trips are New York clock time).
- Weather needs no window or watermark: each report is already one row, written as it arrives.
  NOAA times are local standard time (UTC-5 all year) and are stored as UTC.
- Rows are upserted (hours with `is_final = true`), so a re-run batch or an existing row is simply overwritten.
- Progress is saved in a checkpoint, so a restarted job continues where it stopped.

## Demo

```console
components/live-streaming/demo.sh
```

Runs the whole pipeline on your laptop in about 2 minutes, without touching the cluster: local
Kafka and Postgres with the backend's schema, the streaming job, and the real taxi producer
replaying 15 Jan 2025, 16:00-19:00 at 300x, plus the NOAA weather reports of those hours. It shows
`hourly_demand` filling up hour by hour and `weather_observations` report by report, then cleans
up. Needs Docker, Java 17+ and Python 3; the first run downloads the TLC January 2025 file
(~60 MB) and the NOAA 2025 Central Park file (~7 MB) into `data/`.

## Run in the cluster

```console
kubectl -n bd-gr-02 create configmap live-streaming-script \
    --from-file=stream_to_postgres.py --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f live-streaming-deployment.yaml
kubectl -n bd-gr-02 logs -f deploy/live-streaming
```

After changing the script, re-run the first command and `kubectl -n bd-gr-02 rollout restart deploy/live-streaming`.
`STARTING_OFFSETS` in the Deployment is only used before a checkpoint exists. To start over, delete the
Deployment and the HDFS checkpoint (`/checkpoints/hourly-demand`). Weather starts at the beginning of
`weather-events` (`WEATHER_STARTING_OFFSETS`, default `earliest`).

## Run locally

Needs Docker, Python and Java 17+. Apply the backend's schema (`database/`) to the local Postgres first.

```console
docker compose up -d                 # Kafka on localhost:9092, Postgres on localhost:55432
docker compose exec postgres createdb -U taxi taxi_demo
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/schema.sql
docker compose exec -T postgres psql -U taxi -d taxi_demo < ../../database/seed_zones.sql
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python stream_to_postgres.py        # on VPN: SPARK_LOCAL_IP=127.0.0.1 python stream_to_postgres.py
```

To send data, pipe the output of `producer.py --preview` (see its README) into
`docker compose exec -T kafka /opt/kafka/bin/kafka-console-producer.sh --bootstrap-server localhost:9092 --topic taxi-events`.
Start over with `docker compose down -v && rm -rf out`.
