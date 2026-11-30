"""
Spark Structured Streaming: Kafka -> PostgreSQL.

  taxi-events    -> number of trips per zone per hour -> table live_taxi
  weather-events -> every weather reading as it is    -> table weather_forecasts

Run locally:  python stream_to_postgres.py      (see README.md)
In cluster:   live-streaming-deployment.yaml   (settings come from environment variables)
"""
import os

import pyspark
from pyspark.sql import SparkSession, functions as F

# Settings. The defaults match docker-compose.yml; in the cluster they come from the
# chart's pipeline ConfigMap and Postgres Secret.
KAFKA = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")
TAXI_TOPIC = os.environ.get("KAFKA_TAXI_TOPIC", "taxi-events")
WEATHER_TOPIC = os.environ.get("KAFKA_WEATHER_TOPIC", "weather-events")
TAXI_TABLE = os.environ.get("POSTGRES_TAXI_TABLE", "live_taxi")
WEATHER_TABLE = os.environ.get("POSTGRES_WEATHER_TABLE", "weather_forecasts")
CHECKPOINTS = os.environ.get("CHECKPOINT_DIR", "out/checkpoints")
PG_URL = "jdbc:postgresql://{}:{}/{}".format(
    os.environ.get("POSTGRES_HOST", "localhost"),
    os.environ.get("POSTGRES_PORT", "55432"),
    os.environ.get("POSTGRES_DB", "taxi"),
)
PG_PROPS = {
    "user": os.environ.get("POSTGRES_USER", "taxi"),
    "password": os.environ.get("POSTGRES_PASSWORD", "taxi"),
    "driver": "org.postgresql.Driver",
}

# Expected JSON in each Kafka message (see README.md). Extra fields are ignored.
TAXI_SCHEMA = "pickup_at STRING, zone_id INT"
WEATHER_SCHEMA = "observed_at STRING, temperature DOUBLE, precipitation DOUBLE, humidity DOUBLE, wind_speed DOUBLE"

spark = (
    SparkSession.builder.appName("live-streaming")
    .master("local[2]")
    # Kafka connector + Postgres driver (when started with spark-submit, pass --packages instead)
    .config("spark.jars.packages",
            f"org.apache.spark:spark-sql-kafka-0-10_2.13:{pyspark.__version__},"
            "org.postgresql:postgresql:42.7.4")
    # Treat all times as plain New York clock time, like the Spark SQL job does
    .config("spark.sql.session.timeZone", "UTC")
    .config("spark.sql.shuffle.partitions", "2")
    .getOrCreate()
)
spark.sparkContext.setLogLevel("WARN")


def read_kafka(topic, schema):
    """Stream of parsed JSON messages from one Kafka topic."""
    return (
        spark.readStream.format("kafka")
        .option("kafka.bootstrap.servers", KAFKA)
        .option("subscribe", topic)
        .option("startingOffsets", "earliest")
        .load()
        .select(F.from_json(F.col("value").cast("string"), schema).alias("msg"))
        .select("msg.*")
    )


def append_to(table):
    """foreachBatch function: append each micro-batch to a Postgres table.
    Spark creates the table the first time."""
    def write(batch, batch_id):
        batch.write.jdbc(PG_URL, table, mode="append", properties=PG_PROPS)
    return write


# --- Taxi: count trips per zone per hour -------------------------------------------------
trips = (
    read_kafka(TAXI_TOPIC, TAXI_SCHEMA)
    .withColumn("pickup_ts", F.to_timestamp("pickup_at"))
    .where(F.col("pickup_ts").isNotNull() & F.col("zone_id").isNotNull())
)

trip_counts = (
    trips
    # Watermark: wait for trips up to 10 minutes late, then the hour is final.
    .withWatermark("pickup_ts", "10 minutes")
    # Group by the hour the trip *happened* in (event time), not when it arrived.
    .groupBy("zone_id", F.window("pickup_ts", "1 hour"))
    .agg(F.count("*").alias("trip_count"))
    .select(
        "zone_id",
        F.col("window.start").cast("timestamp_ntz").alias("pickup_hour"),
        "trip_count",
    )
)

taxi_query = (
    trip_counts.writeStream
    # Append mode: each zone-hour is written once, when the watermark has passed the hour.
    .outputMode("append")
    .foreachBatch(append_to(TAXI_TABLE))
    .option("checkpointLocation", f"{CHECKPOINTS}/taxi")
    .trigger(processingTime="10 seconds")
    .start()
)

# --- Weather: pass every reading straight through ----------------------------------------
weather = (
    read_kafka(WEATHER_TOPIC, WEATHER_SCHEMA)
    .withColumn("observed_at", F.to_timestamp("observed_at").cast("timestamp_ntz"))
    .where(F.col("observed_at").isNotNull())
)

weather_query = (
    weather.writeStream
    .outputMode("append")
    .foreachBatch(append_to(WEATHER_TABLE))
    .option("checkpointLocation", f"{CHECKPOINTS}/weather")
    .trigger(processingTime="10 seconds")
    .start()
)

print(f"Streaming {TAXI_TOPIC} -> {TAXI_TABLE} and {WEATHER_TOPIC} -> {WEATHER_TABLE}", flush=True)
spark.streams.awaitAnyTermination()
