# Live streaming

A Spark Structured Streaming job ([stream_to_postgres.py](stream_to_postgres.py)) that reads the two
Kafka topics and writes to PostgreSQL:

| Kafka topic | What the job does | Postgres table |
|---|---|---|
| `taxi-events` | Counts trips per zone per hour | `live_taxi (zone_id, pickup_hour, trip_count)` |
| `weather-events` | Passes each reading through unchanged | `weather_forecasts (observed_at, temperature, precipitation, humidity, wind_speed)` |

Spark creates the tables the first time it writes. Column names match the Spark SQL feature table,
so live counts can be compared with model predictions directly.

## Kafka messages (agree with the Replay team)

One JSON object per message. Times are plain New York clock time, as in the TLC and NOAA files.
Extra fields are ignored.

```json
{"pickup_at": "2025-01-15 17:03:22", "zone_id": 43}
{"observed_at": "2025-01-15 16:51:00", "temperature": 30.0, "precipitation": 0.0, "humidity": 54.0, "wind_speed": 9.0}
```

- `zone_id` is `PULocationID` from the taxi data.
- The weather fields are the same as in the Spark SQL job, in the raw NOAA units.

## How the taxi count works

1. **Event time:** trips are grouped by the hour they *happened* in (`pickup_at`), not when they
   arrived in Kafka. So it doesn't matter how fast the replay sends the data.
2. **Watermark (10 minutes):** Spark waits for trips up to 10 minutes late. Once it has seen a trip
   from 17:10 or later, the 16:00 hour is final and is written to Postgres (append mode). Trips that
   arrive later than that are ignored.
3. **Checkpoint:** Spark saves its Kafka position and the open counts in `out/checkpoints`, so a
   restarted job continues where it stopped.

Limitations, kept on purpose to keep it simple:

- An hour only shows up once it is finished, so there are no partial counts for the current hour.
- The job doesn't filter for Manhattan zones; send only Manhattan trips, or filter when reading.
- If the job crashes in the middle of writing a batch, that batch can be written twice.

## Try it locally

Needs Docker, Python 3.10+ and Java 17+.

```console
docker compose up -d
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python stream_to_postgres.py
```

In a second terminal, send some fake events and look at the result:

```console
python make_sample_events.py taxi | docker compose exec -T kafka \
    /opt/kafka/bin/kafka-console-producer.sh --bootstrap-server localhost:9092 --topic taxi-events
python make_sample_events.py weather | docker compose exec -T kafka \
    /opt/kafka/bin/kafka-console-producer.sh --bootstrap-server localhost:9092 --topic weather-events

docker compose exec postgres psql -U taxi -d taxi -c "SELECT * FROM live_taxi ORDER BY pickup_hour, zone_id"
```

The sample covers 16:00–19:00. Only 16:00 and 17:00 are written, because the 18:00 hour stays open
until a trip from 19:10 or later arrives.

Start over: stop the job, then `docker compose down -v && rm -rf out`.

## Run in the cluster

```console
kubectl -n bd-gr-02 create configmap live-streaming-script \
    --from-file=stream_to_postgres.py --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f live-streaming-deployment.yaml
kubectl -n bd-gr-02 logs -f deploy/live-streaming
```

After changing the script, re-run the first command, then `kubectl -n bd-gr-02 rollout restart deploy/live-streaming`.
The pod downloads the Kafka connector and the Postgres driver from Maven Central when it starts.
