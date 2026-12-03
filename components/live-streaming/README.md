# Live streaming

[stream_to_postgres.py](stream_to_postgres.py) is a Spark Structured Streaming job that reads two Kafka
topics and writes to PostgreSQL:

| Topic (producer) | Postgres table |
|---|---|
| `taxi-events` ([Taxi-live](../Taxi-live)) | `live_taxi`: trips per zone per hour (`zone_id`, `pickup_hour`, `trip_count`) |
| `weather-events` ([weather-forecast](../weather-forecast)) | `weather_forecasts`: every hourly forecast as received |

## How it works

- Trips are counted by the hour they **happened** in, not when they arrived, so replay speed doesn't matter.
- An hour is written once it's finished: when a trip 10 minutes past its end arrives (the watermark).
  Later trips for that hour are ignored, so **replays must move forward in time**.
- Progress is saved in a checkpoint, so a restarted job continues where it stopped.
- Times are New York clock time, so `pickup_hour` and `forecast_hour` join directly.
- Forecasts are fetched daily, so each hour is stored several times. Use the newest:

```sql
SELECT DISTINCT ON (forecast_hour) * FROM weather_forecasts ORDER BY forecast_hour, fetched_at_utc DESC;
```

## Run in the cluster

```console
kubectl -n bd-gr-02 create configmap live-streaming-script \
    --from-file=stream_to_postgres.py --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f live-streaming-deployment.yaml
kubectl -n bd-gr-02 logs -f deploy/live-streaming
```

After changing the script, re-run the first command and `kubectl -n bd-gr-02 rollout restart deploy/live-streaming`.

## Run locally

Needs Docker, Python and Java 17+.

```console
docker compose up -d                 # Kafka on localhost:9092, Postgres on localhost:55432
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python stream_to_postgres.py
```

To send data, pipe the output of `producer.py --preview` or `forecast.py` (see their READMEs) into
`docker compose exec -T kafka /opt/kafka/bin/kafka-console-producer.sh --bootstrap-server localhost:9092 --topic <topic>`.
Start over with `docker compose down -v && rm -rf out`.
