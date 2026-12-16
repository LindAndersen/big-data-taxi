"""
Spark Structured Streaming: Kafka -> PostgreSQL.

Two streams, both Avro (schemas in deploy/helm/taxi-platform/files/avro), both written
to PostgreSQL:
- taxi:    replayed taxi trips (producer: components/Taxi-live). Sends microbatch
           increments to PostgreSQL, which accumulates pickups and finalizes hours.
- weather: replayed NOAA Central Park observations (producer:
           components/weather-forecast/replay_noaa.py). PostgreSQL stores each report
           and closes the hourly averages (database/weather_stream.sql).

Run locally:  python stream_to_postgres.py      (see README.md)
In cluster:   live-streaming-deployment.yaml   (settings come from environment variables)
"""
import json
import os
from pathlib import Path

import pyspark
from pyspark.sql import SparkSession, functions as F
from pyspark.sql.avro.functions import from_avro

# Settings. The defaults match docker-compose.yml; in the cluster they come from the
# chart's pipeline ConfigMap, the Postgres Secret and the Deployment.
KAFKA = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
TAXI_TOPIC = os.environ.get("KAFKA_TAXI_TOPIC", "taxi-pickups")
WEATHER_TOPIC = os.environ.get("KAFKA_WEATHER_TOPIC", "weather-observations")
# AVRO_SCHEMA_DIR in the cluster (the chart's avro-schemas ConfigMap); the repo copy locally.
SCHEMAS = Path(os.environ.get("AVRO_SCHEMA_DIR") or
               Path(__file__).resolve().parents[2] / "deploy/helm/taxi-platform/files/avro")
# Where to start reading the first time (no checkpoint yet): "earliest", "latest" or
# a JSON offset like {"taxi-pickups":{"0":1234}}
STARTING_OFFSETS = os.environ.get("STARTING_OFFSETS", "earliest")
WEATHER_STARTING_OFFSETS = os.environ.get("WEATHER_STARTING_OFFSETS", "earliest")
CHECKPOINTS = os.environ.get("CHECKPOINT_DIR", "out/checkpoints")
TAXI_CHECKPOINT = os.environ.get("TAXI_CHECKPOINT_DIR", f"{CHECKPOINTS}/taxi-increments")
TAXI_STREAM_ID = os.environ.get("TAXI_STREAM_ID", TAXI_CHECKPOINT)
PG_URL = "jdbc:postgresql://{}:{}/{}".format(
    os.environ.get("POSTGRES_HOST", "localhost"),
    os.environ.get("POSTGRES_PORT", "55432"),
    os.environ.get("POSTGRES_DB", "taxi_demo"),
)
PG_USER = os.environ.get("POSTGRES_USER", "taxi")
PG_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "taxi")
PG_PROPS = {"user": PG_USER, "password": PG_PASSWORD, "driver": "org.postgresql.Driver"}

# The backend's tables (database/schema.sql)
DEMAND_TABLE = "hourly_demand"
ZONES_TABLE = "taxi_zones"
OBSERVATION_TABLE = "weather_observations"

# Kafka values are plain Avro binary written with these schemas (no registry header).
TAXI_SCHEMA = (SCHEMAS / "taxi_pickup.avsc").read_text()
WEATHER_SCHEMA = (SCHEMAS / "weather_observation.avsc").read_text()
# Records that do not match the schema become null and are dropped instead of failing.
AVRO_OPTIONS = {"mode": "PERMISSIVE"}

spark = (
    SparkSession.builder.appName("live-streaming")
    .master("local[2]")
    # Kafka connector + Postgres driver (when started with spark-submit, pass --packages instead)
    .config("spark.jars.packages",
            f"org.apache.spark:spark-sql-kafka-0-10_2.13:{pyspark.__version__},"
            f"org.apache.spark:spark-avro_2.13:{pyspark.__version__},"
            "org.postgresql:postgresql:42.7.4")
    # Run everything in UTC, so timestamps reach Postgres unchanged
    .config("spark.driver.extraJavaOptions", "-Duser.timezone=UTC")
    .config("spark.sql.session.timeZone", "UTC")
    .config("spark.sql.shuffle.partitions", "2")
    .getOrCreate()
)
spark.sparkContext.setLogLevel("WARN")


def postgres_connection():
    props = spark._jvm.java.util.Properties()
    props.setProperty("user", PG_USER)
    props.setProperty("password", PG_PASSWORD)
    return spark._jvm.org.postgresql.Driver().connect(PG_URL, props)


def call_with_json(function, *args):
    """Call a PostgreSQL function whose last argument is a JSON array of rows."""
    connection = postgres_connection()
    try:
        placeholders = ", ".join(["?"] * (len(args) - 1) + ["?::jsonb"])
        statement = connection.prepareStatement(f"SELECT {function}({placeholders})")
        try:
            for index, value in enumerate(args, start=1):
                if isinstance(value, int):
                    statement.setLong(index, value)
                else:
                    statement.setString(index, value)
            statement.execute()
        finally:
            statement.close()
    finally:
        connection.close()


def write_pickup_increments(batch, batch_id):
    """Reduce only this microbatch, then commit it with PostgreSQL's hour state."""
    increments = (
        batch.groupBy("hour_epoch", "zone_id", "simulation_generation")
        .agg(F.count("*").alias("trip_count"), F.max("pickup_epoch").alias("pickup_epoch"))
        .collect()
    )
    if not increments:
        return
    call_with_json("public.apply_taxi_pickup_batch", TAXI_STREAM_ID, batch_id,
                   json.dumps([row.asDict() for row in increments]))


def write_observations(batch, batch_id):
    """Store the reports; PostgreSQL closes the hourly averages. Re-running a batch
    after a crash is harmless: reports and closed hours are inserted only once."""
    reports = batch.collect()
    if reports:
        call_with_json("public.apply_weather_observation_batch",
                       json.dumps([row.asDict() for row in reports]))


# Manhattan zones from the backend's taxi_zones table. Other zones are dropped, because
# hourly_demand only accepts zones that exist there.
manhattan = spark.read.jdbc(PG_URL, ZONES_TABLE, properties=PG_PROPS).select("zone_id").cache()

trips = (
    spark.readStream.format("kafka")
    .option("kafka.bootstrap.servers", KAFKA)
    .option("subscribe", TAXI_TOPIC)
    .option("startingOffsets", STARTING_OFFSETS)
    .option("maxOffsetsPerTrigger", os.environ.get("TAXI_MAX_OFFSETS_PER_TRIGGER", "200000"))
    .load()
    .select(from_avro("value", TAXI_SCHEMA, AVRO_OPTIONS).alias("msg"))
    .select(
        # New York clock time (timestamp_ntz); the session time zone is UTC, so the cast
        # keeps the wall-clock value for to_utc_timestamp below.
        F.col("msg.tpep_pickup_datetime").cast("timestamp").alias("pickup_ts"),
        F.col("msg.PULocationID").alias("zone_id"),
        F.col("msg.simulation_generation").alias("simulation_generation"),
    )
    .where(F.col("pickup_ts").isNotNull())
    .join(F.broadcast(manhattan), "zone_id")
    .select(
        F.unix_seconds(F.to_utc_timestamp(F.date_trunc("hour", "pickup_ts"), "America/New_York")).alias("hour_epoch"),
        F.unix_seconds(F.to_utc_timestamp("pickup_ts", "America/New_York")).alias("pickup_epoch"),
        "zone_id",
        "simulation_generation",
    )
)

observations = (
    spark.readStream.format("kafka")
    .option("kafka.bootstrap.servers", KAFKA)
    .option("subscribe", WEATHER_TOPIC)
    .option("startingOffsets", WEATHER_STARTING_OFFSETS)
    .load()
    .select(from_avro("value", WEATHER_SCHEMA, AVRO_OPTIONS).alias("msg"))
    .where(F.col("msg.event_type") == "weather.observation")
    .select(
        (F.unix_micros("msg.observed_at") / 1_000_000).alias("observed_epoch"),
        "msg.report_type", "msg.temperature_c", "msg.precipitation_mm",
        "msg.relative_humidity_pct", "msg.wind_speed_mps", "msg.present_weather",
        "msg.sky_conditions", "msg.simulation_generation",
    )
    .where(F.col("observed_epoch").isNotNull())
)

(
    trips.writeStream
    .foreachBatch(write_pickup_increments)
    .option("checkpointLocation", TAXI_CHECKPOINT)
    .trigger(processingTime="10 seconds")
    .start()
)
(
    observations.writeStream
    .foreachBatch(write_observations)
    .option("checkpointLocation", os.environ.get(
        "WEATHER_CHECKPOINT_DIR", f"{CHECKPOINTS}/weather-observations"))
    .trigger(processingTime="10 seconds")
    .start()
)

print(f"Streaming {TAXI_TOPIC} -> {DEMAND_TABLE} and {WEATHER_TOPIC} -> {OBSERVATION_TABLE}",
      flush=True)
spark.streams.awaitAnyTermination()
