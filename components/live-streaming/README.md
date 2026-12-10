# Live streaming

[stream_to_postgres.py](stream_to_postgres.py) is a Spark Structured Streaming job that reads the
replayed taxi trips from Kafka (`taxi-events`, producer: [Taxi-live](../Taxi-live)), counts pickups
per Manhattan zone per hour and writes them to the backend's `hourly_demand` table in the
`taxi_demo` database (schema: `database/schema.sql`).

Weather is not streamed: it's historical and is loaded straight into `weather_observations`.

## How it works

- Trips are counted by the hour they **happened** in, not when they arrived, so replay speed doesn't matter.
- An hour is written once it's finished: when a trip 10 minutes past its end arrives (the watermark).
  Later trips for that hour are ignored, so **replays must move forward in time**.
- Only zones in the backend's `taxi_zones` table (Manhattan) are kept.
- `pickup_hour` is stored as a UTC instant (the trips are New York clock time).
- Rows are upserted with `is_final = true`, so a re-run batch or an existing row is simply overwritten.
- Progress is saved in a checkpoint, so a restarted job continues where it stopped.

## Run in the cluster

```console
kubectl -n bd-gr-02 create configmap live-streaming-script \
    --from-file=stream_to_postgres.py --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f live-streaming-deployment.yaml
kubectl -n bd-gr-02 logs -f deploy/live-streaming
```

After changing the script, re-run the first command and `kubectl -n bd-gr-02 rollout restart deploy/live-streaming`.
`STARTING_OFFSETS` in the Deployment is only used before a checkpoint exists. To start over, delete the
Deployment and the HDFS checkpoint (`/checkpoints/hourly-demand`).

## Run locally

Needs Docker, Python and Java 17+. Apply the backend's schema (`database/`, on the `postgresql` branch
until it is merged) to the local Postgres first.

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
