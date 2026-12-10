"""
Shared feature logic for the Spark SQL jobs.

Used by
    build_features.py                  one-time job:  /historical -> Postgres + /processed/features
    prepare_training_observations.py   recurring job: Postgres     -> /processed/features

Both jobs must build features the same way, so that the model is trained on
the same definitions it sees later. Anything that decides what a feature
*means* lives here; each job only reads its own sources and writes its outputs.

Conventions (shared with the streaming job, live-streaming/stream_to_postgres.py):
- Times are plain New York clock time (spark.sql.session.timeZone = UTC,
  stored as timestamp_ntz), truncated to the hour.
- Weather is metric: temperature in C, precipitation in mm, humidity in %,
  wind speed in km/h.
- One row per Manhattan zone per hour; hours without trips have trip_count 0.
"""
import os

from pyspark.sql import Window, functions as F

# Weather columns in the training feature table (names expected by spark-ml).
WEATHER_COLS = ["temperature", "precipitation", "humidity", "wind_speed"]


# --- Zones and time -----------------------------------------------------------------------

def load_manhattan_zones(spark, zones_path):
    """Manhattan zone IDs from taxi_zone_lookup.csv (same list the stream filters on)."""
    zones = spark.read.csv(zones_path, header=True)
    return zones.where(F.col("Borough") == "Manhattan").select(
        F.col("LocationID").try_cast("int").alias("zone_id")
    )


def hourly_spine(spark, start, end):
    """Every hour from start (inclusive) to end (exclusive), so hours without
    trips or weather still exist. start/end: 'YYYY-MM-DD HH:MM:SS' strings."""
    return spark.sql(
        f"""
        SELECT explode(sequence(
            timestamp'{start}',
            timestamp'{end}' - interval 1 hour,
            interval 1 hour)) AS hour
        """
    )


# --- Building the feature table ------------------------------------------------------------

def fill_weather_gaps(spine, weather):
    """Left join hourly weather onto every hour, carry the last reading forward.
    weather: one row per hour with columns hour + WEATHER_COLS."""
    w = Window.orderBy("hour").rowsBetween(Window.unboundedPreceding, 0)
    full = spine.join(weather, "hour", "left")
    for c in WEATHER_COLS:
        full = full.withColumn(c, F.last(c, ignorenulls=True).over(w))
    return full


def build_feature_table(zones, spine, counts, weather):
    """The training feature table: one row per zone per hour.

    zones:   zone_id
    spine:   hour (every hour in the range)
    counts:  zone_id, hour, trip_count (only zone-hours with trips)
    weather: hour + WEATHER_COLS (one row per hour, gaps allowed)
    """
    weather_full = fill_weather_gaps(spine, weather)
    return (
        zones.crossJoin(spine)  # every zone x every hour
        .join(counts, ["zone_id", "hour"], "left")
        .join(F.broadcast(weather_full), "hour", "left")
        .select(
            "zone_id",
            F.col("hour").cast("timestamp_ntz").alias("pickup_hour"),  # plain clock time, no zone
            F.year("hour").alias("year"),
            F.month("hour").alias("month"),
            F.dayofweek("hour").alias("weekday"),  # Sunday = 1
            F.hour("hour").alias("hour_of_day"),
            F.coalesce(F.col("trip_count"), F.lit(0)).alias("trip_count"),
            *WEATHER_COLS,
        )
        .dropna(subset=WEATHER_COLS)  # only hours before the first reading
    )


# --- PostgreSQL ---------------------------------------------------------------------------
# Tables are defined by database/schema.sql (database taxi_demo). Timestamps there are
# timestamptz (real instants, stored in UTC). Our data is New York clock time, so it is
# converted with the zone name - never a fixed offset like -05, which is wrong in summer
# (New York is UTC-4 during daylight saving time).
#
# Same environment variables as the streaming job. In the cluster they come from the
# taxi-platform-pipeline-config ConfigMap and the taxi-platform-postgresql Secret; the job
# yaml sets POSTGRES_DB=taxi_demo, where the schema lives.
# Needs the driver on the classpath: --packages org.postgresql:postgresql:42.7.4

NEW_YORK = "America/New_York"


def ny_clock_to_instant(col):
    """New York clock time -> the real instant (for writing timestamptz columns).
    With spark.sql.session.timeZone = UTC, JDBC then sends the correct UTC time."""
    return F.to_utc_timestamp(col, NEW_YORK)


def sql_ny_clock(col):
    """SQL: timestamptz column -> New York clock time (timestamp without time zone)."""
    return f"({col} AT TIME ZONE '{NEW_YORK}')"


def sql_ny_instant(clock_time):
    """SQL: a New York clock-time literal -> the real instant, to compare with timestamptz."""
    return f"(TIMESTAMP '{clock_time}' AT TIME ZONE '{NEW_YORK}')"


def postgres_connection():
    """(jdbc_url, properties) from the POSTGRES_* environment variables."""
    missing = [v for v in ("POSTGRES_HOST", "POSTGRES_USER", "POSTGRES_PASSWORD")
               if not os.environ.get(v)]
    if missing:
        raise SystemExit(f"Postgres settings missing from the environment: {missing}")
    url = "jdbc:postgresql://{}:{}/{}".format(
        os.environ["POSTGRES_HOST"],
        os.environ.get("POSTGRES_PORT", "5432"),
        os.environ.get("POSTGRES_DB", "taxi_demo"),
    )
    props = {
        "user": os.environ["POSTGRES_USER"],
        "password": os.environ["POSTGRES_PASSWORD"],
        "driver": "org.postgresql.Driver",
    }
    return url, props


def postgres_connect(spark, url, props):
    """Open a raw JDBC connection on the driver.

    Class.forName and DriverManager are caller-sensitive: called through py4j they
    use the system classloader, which cannot see jars added with --packages. py4j
    resolves `jvm.<class>` with the thread context classloader, which can, so build
    the driver directly and skip DriverManager."""
    jvm = spark.sparkContext._jvm
    driver = jvm.org.postgresql.Driver()
    info = jvm.java.util.Properties()
    info.setProperty("user", props["user"])
    info.setProperty("password", props["password"])
    conn = driver.connect(url, info)
    if conn is None:
        raise RuntimeError(f"PostgreSQL driver rejected URL {url}")
    return conn


def postgres_execute(spark, url, props, sql):
    """Run one SQL statement (e.g. DELETE) in Postgres; returns the affected row count."""
    conn = postgres_connect(spark, url, props)
    try:
        return conn.createStatement().executeUpdate(sql)
    finally:
        conn.close()


def append_postgres(df, table, url, props):
    """Append rows to an existing schema.sql table.

    Never overwrite or truncate: the tables are shared with the live system (stream,
    backend, ML). Callers delete their own old rows first to make re-runs safe.
    A few partitions = a few parallel connections, which Postgres handles fine."""
    (
        df.repartition(4)
        .write.option("batchsize", 10000)
        .jdbc(url, table, mode="append", properties=props)
    )


def postgres_row_count(spark, table, url, props, where="TRUE"):
    """Row count read back from Postgres, for the sanity checks."""
    query = f"(SELECT count(*) AS n FROM {table} WHERE {where}) AS t"
    return spark.read.jdbc(url, query, properties=props).first()["n"]
