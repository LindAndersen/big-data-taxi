"""
Spark Structured Streaming: Kafka -> PostgreSQL.

Reads the replayed taxi trips from Kafka (producer: components/Taxi-live), counts pickups
per Manhattan zone per hour and writes each finished hour to the backend's hourly_demand
table (schema: database/schema.sql).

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
# Where to start reading the first time (no checkpoint yet): "earliest", "latest" or
# a JSON offset like {"taxi-events":{"0":1234}}
STARTING_OFFSETS = os.environ.get("STARTING_OFFSETS", "earliest")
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
STAGING_TABLE = "hourly_demand_staging"  # created by this job, holds one micro-batch

# The JSON fields we use from each Kafka message. Other fields are ignored.
TAXI_SCHEMA = "tpep_pickup_datetime STRING, PULocationID INT"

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


def write_hours(batch, batch_id):
    """foreachBatch: insert the finished zone-hours, or overwrite them if they exist.
    Overwriting makes a re-run batch (after a crash) harmless."""
    if batch.isEmpty():
        # Most batches close no hour. Skip them: every INSERT on hourly_demand, even an
        # empty one, fires the backend's change notification.
        return
    batch.write.jdbc(PG_URL, STAGING_TABLE, mode="overwrite",
                     properties={**PG_PROPS, "truncate": "true"})
    run_sql(f"""
        INSERT INTO {DEMAND_TABLE} (pickup_hour, zone_id, trip_count, is_final)
        SELECT pickup_hour, zone_id, trip_count, true FROM {STAGING_TABLE}
        ON CONFLICT (pickup_hour, zone_id)
        DO UPDATE SET trip_count = EXCLUDED.trip_count, is_final = true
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

query = (
    hourly.writeStream
    # Append mode: each zone-hour is written once, when the watermark has passed the hour.
    .outputMode("append")
    .foreachBatch(write_hours)
    .option("checkpointLocation", f"{CHECKPOINTS}/taxi")
    .trigger(processingTime="10 seconds")
    .start()
)

print(f"Streaming {TAXI_TOPIC} -> {DEMAND_TABLE}", flush=True)
query.awaitTermination()
