"""
Spark Structured Streaming: Kafka -> PostgreSQL.

Two streams, both written to PostgreSQL:
- taxi:    replayed taxi trips (producer: components/Taxi-live). Sends microbatch
           increments to PostgreSQL, which accumulates pickups and finalizes hours.
- weather: Central Park forecast revisions, written to ml_ready_weather_forecasts
           as they arrive.

Run locally:  python stream_to_postgres.py      (see README.md)
In cluster:   live-streaming-deployment.yaml   (settings come from environment variables)
"""
import json
import os

import pyspark
from pyspark.sql import SparkSession, functions as F

# Settings. The defaults match docker-compose.yml; in the cluster they come from the
# chart's pipeline ConfigMap, the Postgres Secret and the Deployment.
KAFKA = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
TAXI_TOPIC = os.environ.get("KAFKA_TAXI_TOPIC", "taxi-events")
WEATHER_TOPIC = os.environ.get("KAFKA_WEATHER_TOPIC", "weather-events")
# Where to start reading the first time (no checkpoint yet): "earliest", "latest" or
# a JSON offset like {"taxi-events":{"0":1234}}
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
FORECAST_TABLE = "public.ml_ready_weather_forecasts"
# Created by this job, each holds one micro-batch before it is upserted
FORECAST_STAGING = "weather_forecast_generation_staging"

# The JSON fields we use from each Kafka message. Other fields are ignored.
TAXI_SCHEMA = "tpep_pickup_datetime STRING, PULocationID INT, simulation_generation INT"
FORECAST_SCHEMA = """event_type STRING, forecast_for STRING, fetched_at STRING,
    temperature_c DOUBLE, precipitation_mm DOUBLE, humidity_pct DOUBLE,
    wind_speed_kmh DOUBLE, simulation_generation INT"""

spark = (
    SparkSession.builder.appName("live-streaming")
    .master("local[2]")
    # Kafka connector + Postgres driver (when started with spark-submit, pass --packages instead)
    .config("spark.jars.packages",
            f"org.apache.spark:spark-sql-kafka-0-10_2.13:{pyspark.__version__},"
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


def upsert(batch, staging, sql):
    """Copy a micro-batch to a staging table, then insert it into the backend's table
    with `sql` (INSERT ... ON CONFLICT DO UPDATE). Overwriting existing rows makes a
    re-run batch (after a crash) harmless."""
    if batch.isEmpty():
        # Most batches have nothing new. Skip them: every INSERT on the backend's tables,
        # even an empty one, fires its change notification.
        return
    batch.write.jdbc(PG_URL, staging, mode="overwrite",
                     properties={**PG_PROPS, "truncate": "true"})
    connection = postgres_connection()
    try:
        connection.createStatement().execute(sql)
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
    connection = postgres_connection()
    try:
        statement = connection.prepareStatement("SELECT public.apply_taxi_pickup_batch(?, ?, ?::jsonb)")
        try:
            statement.setString(1, TAXI_STREAM_ID)
            statement.setLong(2, batch_id)
            statement.setString(3, json.dumps([row.asDict() for row in increments]))
            statement.execute()
        finally:
            statement.close()
    finally:
        connection.close()


FORECAST_COLUMNS = ("valid_hour", "issued_at", "temperature", "precipitation",
                    "humidity", "wind_speed")


def write_forecasts(batch, batch_id):
    """Keep the original values for each committed forecast revision."""
    cols = ", ".join(FORECAST_COLUMNS)
    upsert(batch, FORECAST_STAGING, f"""
        WITH clock AS MATERIALIZED (
            SELECT generation FROM public.simulation_clock WHERE singleton FOR SHARE
        )
        INSERT INTO {FORECAST_TABLE} ({cols})
        SELECT {cols} FROM {FORECAST_STAGING} AS stage
        JOIN clock ON stage.simulation_generation = clock.generation
        ON CONFLICT (valid_hour, issued_at) DO NOTHING
    """)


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
    .select(F.from_json(F.col("value").cast("string"), TAXI_SCHEMA).alias("msg"))
    .select(
        F.try_to_timestamp("msg.tpep_pickup_datetime").alias("pickup_ts"),  # New York clock time
        F.col("msg.PULocationID").alias("zone_id"),
        F.coalesce(F.col("msg.simulation_generation"), F.lit(0)).alias("simulation_generation"),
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

def forecast_rows(messages):
    """Parse each forecast revision with its original timestamp offsets."""
    offset = r"(Z|[+-]\d{2}:\d{2})$"
    return (
        messages.select(F.from_json(F.col("value").cast("string"), FORECAST_SCHEMA).alias("msg"))
        .where(F.col("msg.event_type") == "weather.forecast")
        .select("msg.*")
        .where(F.col("forecast_for").rlike(offset) & F.col("fetched_at").rlike(offset))
        .select(
            F.try_to_timestamp("forecast_for").alias("valid_hour"),
            F.try_to_timestamp("fetched_at").alias("issued_at"),
            F.col("temperature_c").alias("temperature"),
            F.col("precipitation_mm").alias("precipitation"),
            F.col("humidity_pct").alias("humidity"),
            F.col("wind_speed_kmh").alias("wind_speed"),
            F.coalesce(F.col("simulation_generation"), F.lit(0)).alias("simulation_generation"),
        )
        .where(F.col("issued_at").isNotNull()
               & (F.col("valid_hour") == F.date_trunc("hour", "valid_hour")))
    )


forecasts = forecast_rows(
    spark.readStream.format("kafka")
    .option("kafka.bootstrap.servers", KAFKA)
    .option("subscribe", WEATHER_TOPIC)
    .option("startingOffsets", WEATHER_STARTING_OFFSETS)
    .load()
)

(
    trips.writeStream
    .foreachBatch(write_pickup_increments)
    .option("checkpointLocation", TAXI_CHECKPOINT)
    .trigger(processingTime="10 seconds")
    .start()
)
(
    forecasts.writeStream
    .foreachBatch(write_forecasts)
    .option("checkpointLocation", f"{CHECKPOINTS}/weather-forecasts")
    .trigger(processingTime="10 seconds")
    .start()
)

print(f"Streaming {TAXI_TOPIC} -> {DEMAND_TABLE} and {WEATHER_TOPIC} -> {FORECAST_TABLE}",
      flush=True)
spark.streams.awaitAnyTermination()
