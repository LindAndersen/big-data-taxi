"""
Spark Structured Streaming: Kafka -> PostgreSQL.

Two streams, both written to the backend's tables (schema: database/schema.sql):
- taxi:    replayed taxi trips (producer: components/Taxi-live). Counts pickups per
           Manhattan zone per hour and writes each finished hour to hourly_demand.
- weather: replayed NOAA weather observations from Central Park. Each observation is
           written to weather_observations as it arrives.

Run locally:  python stream_to_postgres.py      (see README.md)
In cluster:   live-streaming-deployment.yaml   (settings come from environment variables)
"""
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
WEATHER_TABLE = "weather_observations"
# Created by this job, each holds one micro-batch before it is upserted
DEMAND_STAGING = "hourly_demand_staging"
WEATHER_STAGING = "weather_observations_staging"

# The JSON fields we use from each Kafka message. Other fields are ignored.
TAXI_SCHEMA = "tpep_pickup_datetime STRING, PULocationID INT"
# weather-events also carries Emil's Open-Meteo forecasts; we only take event_type
# "weather.observation". observed_at is NOAA's DATE column: local *standard* time (UTC-5
# all year), so it is converted with a fixed 5 hours, not with daylight saving time.
WEATHER_SCHEMA = """event_type STRING, observed_at STRING, report_type STRING,
    temperature_c DOUBLE, precipitation_mm DOUBLE, relative_humidity_pct DOUBLE,
    wind_speed_mps DOUBLE, present_weather STRING, sky_conditions STRING"""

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


def run_sql(sql):
    """Run one SQL statement in Postgres, through the JDBC driver Spark already loaded."""
    props = spark._jvm.java.util.Properties()
    props.setProperty("user", PG_USER)
    props.setProperty("password", PG_PASSWORD)
    conn = spark._jvm.org.postgresql.Driver().connect(PG_URL, props)
    try:
        conn.createStatement().execute(sql)
    finally:
        conn.close()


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
    run_sql(sql)


def write_hours(batch, batch_id):
    """foreachBatch for taxi: write the finished zone-hours."""
    upsert(batch, DEMAND_STAGING, f"""
        INSERT INTO {DEMAND_TABLE} (pickup_hour, zone_id, trip_count, is_final)
        SELECT pickup_hour, zone_id, trip_count, true FROM {DEMAND_STAGING}
        ON CONFLICT (pickup_hour, zone_id)
        DO UPDATE SET trip_count = EXCLUDED.trip_count, is_final = true
    """)


WEATHER_COLUMNS = ["observed_at", "report_type", "temperature_c", "precipitation_mm",
                   "relative_humidity_pct", "wind_speed_mps", "present_weather", "sky_conditions"]


def write_weather(batch, batch_id):
    """foreachBatch for weather: write the new observations."""
    cols = ", ".join(WEATHER_COLUMNS)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in WEATHER_COLUMNS[2:])
    # A report sent twice in one batch would make ON CONFLICT fail, so keep one
    upsert(batch.dropDuplicates(["observed_at", "report_type"]), WEATHER_STAGING, f"""
        INSERT INTO {WEATHER_TABLE} ({cols}) SELECT {cols} FROM {WEATHER_STAGING}
        ON CONFLICT (observed_at, report_type) DO UPDATE SET {updates}
    """)


# Manhattan zones from the backend's taxi_zones table. Other zones are dropped, because
# hourly_demand only accepts zones that exist there.
manhattan = spark.read.jdbc(PG_URL, ZONES_TABLE, properties=PG_PROPS).select("zone_id").cache()

trips = (
    spark.readStream.format("kafka")
    .option("kafka.bootstrap.servers", KAFKA)
    .option("subscribe", TAXI_TOPIC)
    .option("startingOffsets", STARTING_OFFSETS)
    .load()
    .select(F.from_json(F.col("value").cast("string"), TAXI_SCHEMA).alias("msg"))
    .select(
        F.to_timestamp("msg.tpep_pickup_datetime").alias("pickup_ts"),  # New York clock time
        F.col("msg.PULocationID").alias("zone_id"),
    )
    .where(F.col("pickup_ts").isNotNull())
    .join(F.broadcast(manhattan), "zone_id")
)

hourly = (
    trips
    # Watermark: wait for trips up to 10 minutes late, then the hour is final.
    .withWatermark("pickup_ts", "10 minutes")
    # Group by the hour the trip *happened* in (event time), not when it arrived.
    .groupBy("zone_id", F.window("pickup_ts", "1 hour"))
    .agg(F.count("*").alias("trip_count"))
    .select(
        # New York clock time -> UTC instant, as hourly_demand.pickup_hour expects
        F.to_utc_timestamp("window.start", "America/New_York").alias("pickup_hour"),
        "zone_id",
        "trip_count",
    )
)

# Weather needs no window or watermark: each observation already is one row of
# weather_observations, so it is written as soon as it arrives.
weather = (
    spark.readStream.format("kafka")
    .option("kafka.bootstrap.servers", KAFKA)
    .option("subscribe", WEATHER_TOPIC)
    .option("startingOffsets", WEATHER_STARTING_OFFSETS)
    .load()
    .select(F.from_json(F.col("value").cast("string"), WEATHER_SCHEMA).alias("msg"))
    .where(F.col("msg.event_type") == "weather.observation")
    .select("msg.*")
    # NOAA local standard time -> UTC
    .withColumn("observed_at", F.to_timestamp("observed_at") + F.expr("INTERVAL 5 HOURS"))
    .where(F.col("observed_at").isNotNull() & F.col("report_type").isNotNull())
    .select(*WEATHER_COLUMNS)
)

(
    hourly.writeStream
    # Append mode: each zone-hour is written once, when the watermark has passed the hour.
    .outputMode("append")
    .foreachBatch(write_hours)
    .option("checkpointLocation", f"{CHECKPOINTS}/taxi")
    .trigger(processingTime="10 seconds")
    .start()
)
(
    weather.writeStream
    .foreachBatch(write_weather)
    .option("checkpointLocation", f"{CHECKPOINTS}/weather")
    .trigger(processingTime="10 seconds")
    .start()
)

print(f"Streaming {TAXI_TOPIC} -> {DEMAND_TABLE} and {WEATHER_TOPIC} -> {WEATHER_TABLE}",
      flush=True)
spark.streams.awaitAnyTermination()
