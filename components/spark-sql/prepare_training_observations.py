"""
Spark SQL batch job (recurring): new live observations in PostgreSQL -> training features.

Run it before each retraining. Every run picks up the hours that have finished since the
last run and appends them to the same feature table build_features.py created, so the
MLlib job trains on history + everything observed since.

Reads   Postgres hourly_demand                final counts (is_final), from database/schema.sql
        Postgres weather_hourly_observations  observed NOAA weather per closed hour, written
                                              by the weather stream (database/weather_stream.sql),
                                              already in the training units
        <zones> taxi_zone_lookup.csv
        <out>   the existing feature table, to find the last hour already processed
Appends <out>/year=YYYY/*.parquet   one row per Manhattan zone per hour (same schema)

Weather: observed weather, like the 2017-2024 history built by build_features.py, so
the whole table uses one definition. Only hours whose demand and weather are both
closed are added.

Resets: the simulation replays 2025 again after a reset, so the live part of the table
(years >= --start) belongs to one simulation generation, recorded in <out>/_live_generation.
When the generation changes, those partitions and the models trained on them
(<model-root>/through-N after --start) are deleted, and the table is rebuilt from the
new run.

Times: Postgres stores real instants (timestamptz). They are converted to New York
clock time in the SQL queries, which is what the feature table uses.

Which hours: from the hour after the newest one already in <out> (or --start on the
first run) up to, but not including, the newest final hour in hourly_demand. The newest
hour is left for the next run in case the stream is still writing it.

Cluster (POSTGRES_* from the ConfigMap and Secret):
    python prepare_training_observations.py \
        --zones hdfs://taxi-platform-namenode:8020/historical/reference/taxi_zone_lookup.csv \
        --out hdfs://taxi-platform-namenode:8020/processed/features
"""
import argparse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pyspark.errors import AnalysisException
from pyspark.sql import SparkSession, functions as F

from features import (
    NEW_YORK,
    build_feature_table,
    hourly_spine,
    load_manhattan_zones,
    postgres_connection,
    sql_ny_clock,
    sql_ny_instant,
)

TS = "%Y-%m-%d %H:%M:%S"
# Weather from up to this many hours before the range is read too, so the first
# hours of a run can be forward-filled like in the batch job.
WEATHER_LOOKBACK_HOURS = 24


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--zones", default="data/taxi_zone_lookup.csv")
    p.add_argument("--out", default="out/features")
    p.add_argument("--start", default="2025-01-01 00:00:00",
                   help="first hour to process when <out> has nothing from this point on yet")
    p.add_argument("--until", default=None,
                   help="optional exclusive upper bound, e.g. '2025-02-01 00:00:00'")
    p.add_argument("--pg-taxi-table", default="hourly_demand")
    p.add_argument("--pg-weather-table", default="weather_hourly_observations")
    p.add_argument("--model-root", default=None,
                   help="models trained on the feature table; live models are deleted on a reset")
    p.add_argument("--dry-run", action="store_true",
                   help="build and show the new rows, but do not write them")
    p.add_argument("--driver-memory", default="2g")
    p.add_argument("--cores", type=int, default=2)
    return p.parse_args()


# --- Which hours to process --------------------------------------------------------------

def last_processed_hour(spark, out, start):
    """Newest pickup_hour already in the feature table at or after start, or None.
    Filtering on the year partition first means only recent years are scanned."""
    try:
        existing = spark.read.parquet(out)
    except AnalysisException:
        return None
    start_dt = datetime.strptime(start, TS)
    row = (
        existing.where(F.col("year") >= start_dt.year)
        .where(F.col("pickup_hour") >= F.lit(start).cast("timestamp_ntz"))
        .agg(F.max("pickup_hour").alias("h"))
        .first()
    )
    return row["h"]


def newest_live_hour(spark, url, props, table):
    """Newest final pickup_hour the stream has written (New York clock time), or None."""
    query = f"(SELECT max({sql_ny_clock('pickup_hour')}) AS h FROM {table} WHERE is_final) AS t"
    return read_jdbc(spark, url, props, query).first()["h"]


# --- Reading from Postgres ---------------------------------------------------------------

def read_jdbc(spark, url, props, query):
    """Run a query in Postgres; timestamps without time zone stay timestamp_ntz."""
    return (
        spark.read.format("jdbc")
        .option("url", url)
        .option("dbtable", query)
        .option("preferTimestampNTZ", "true")
        .options(**props)
        .load()
    )


def counts_query(table, start, end):
    """Final trips per zone per hour in [start, end) (New York clock time).
    Postgres does the filtering and returns pickup_hour as New York clock time."""
    return f"""(
        SELECT zone_id, {sql_ny_clock('pickup_hour')} AS pickup_hour, trip_count
        FROM {table}
        WHERE is_final
          AND pickup_hour >= {sql_ny_instant(start)} AND pickup_hour < {sql_ny_instant(end)}
    ) AS t"""


def weather_query(table, start, end):
    """Observed weather per closed hour in [start, end); hour as New York clock time."""
    return f"""(
        SELECT {sql_ny_clock('hour')} AS weather_hour,
               temperature, precipitation, humidity, wind_speed
        FROM {table}
        WHERE hour >= {sql_ny_instant(start)} AND hour < {sql_ny_instant(end)}
    ) AS t"""


def newest_weather_hour(spark, url, props, table):
    """Newest closed weather hour (New York clock time), or None."""
    query = f"(SELECT max({sql_ny_clock('hour')}) AS h FROM {table}) AS t"
    return read_jdbc(spark, url, props, query).first()["h"]


def current_generation(spark, url, props):
    query = "(SELECT generation FROM public.simulation_clock WHERE singleton) AS t"
    return read_jdbc(spark, url, props, query).first()["generation"]


# --- Resets -------------------------------------------------------------------------------

def hadoop_path(spark, location):
    jvm = spark.sparkContext._jvm
    path = jvm.org.apache.hadoop.fs.Path(location)
    return path, path.getFileSystem(spark.sparkContext._jsc.hadoopConfiguration())


def start_generation(spark, out, model_root, start, generation):
    """Make the live part of the table belong to this generation (see the module doc)."""
    marker, fs = hadoop_path(spark, f"{out.rstrip('/')}/_live_generation")
    if fs.exists(marker):
        jvm = spark.sparkContext._jvm
        reader = jvm.java.io.BufferedReader(jvm.java.io.InputStreamReader(fs.open(marker), "UTF-8"))
        try:
            recorded = int(reader.readLine())
        finally:
            reader.close()
        if recorded == generation:
            return
    start_dt = datetime.strptime(start, TS)
    root, _ = hadoop_path(spark, out)
    if fs.exists(root):
        for status in fs.listStatus(root):
            name = status.getPath().getName()
            if name.startswith("year=") and int(name[5:]) >= start_dt.year:
                fs.delete(status.getPath(), True)
                print(f"New simulation generation {generation}: deleted {status.getPath()}")
    if model_root:
        live_from = int(start_dt.replace(tzinfo=ZoneInfo(NEW_YORK)).timestamp())
        models, model_fs = hadoop_path(spark, model_root)
        if model_fs.exists(models):
            for status in model_fs.listStatus(models):
                name = status.getPath().getName()
                if name.startswith("through-") and int(name[8:]) > live_from:
                    model_fs.delete(status.getPath(), True)
                    print(f"New simulation generation {generation}: deleted model {status.getPath()}")
    stream = fs.create(marker, True)
    try:
        stream.write(str(generation).encode())
    finally:
        stream.close()


# --- Turning Postgres rows into the shapes features.py expects --------------------------

def counts_from_live(live, manhattan):
    """hourly_demand rows -> zone_id, hour, trip_count (Manhattan only, one row per
    zone-hour). The table's primary key already allows one row per zone-hour; when clocks
    fall back, two real hours share one New York clock hour and are added together, like
    in the historical data."""
    return (
        live.join(F.broadcast(manhattan), "zone_id")
        .groupBy("zone_id", F.col("pickup_hour").cast("timestamp").alias("hour"))
        .agg(F.sum("trip_count").cast("long").alias("trip_count"))
    )


def weather_from_observations(weather):
    """Hourly observations -> hour + WEATHER_COLS. When clocks fall back, two real hours
    share one New York clock hour and are averaged."""
    return weather.groupBy(F.col("weather_hour").cast("timestamp").alias("hour")).agg(
        F.avg("temperature").alias("temperature"),
        F.avg("precipitation").alias("precipitation"),
        F.avg("humidity").alias("humidity"),
        F.avg("wind_speed").alias("wind_speed"),
    )


def new_feature_rows(spark, manhattan, counts, weather, start, end):
    """Feature rows for [start, end). Weather from the lookback window is used for
    forward-filling, then the lookback hours are dropped again."""
    lookback = (datetime.strptime(start, TS) - timedelta(hours=WEATHER_LOOKBACK_HOURS)).strftime(TS)
    spine = hourly_spine(spark, lookback, end)
    return build_feature_table(manhattan, spine, counts, weather).where(
        F.col("pickup_hour") >= F.lit(start).cast("timestamp_ntz")
    )


def main():
    args = parse_args()
    spark = (
        SparkSession.builder.appName("prepare-training-observations")
        .master(f"local[{args.cores}]")
        .config("spark.driver.memory", args.driver_memory)
        .config("spark.sql.shuffle.partitions", "8")
        # JDBC driver (ignored when spark-submit already got it via --packages)
        .config("spark.jars.packages", "org.postgresql:postgresql:42.7.4")
        # treat all timestamps as plain local clock time, like build_features.py
        .config("spark.sql.session.timeZone", "UTC")
        .getOrCreate()
    )
    url, props = postgres_connection()

    # 0. A reset starts the live part of the table (and its models) over.
    generation = current_generation(spark, url, props)
    start_generation(spark, args.out, args.model_root, args.start, generation)

    # 1. Which hours are new?
    last = last_processed_hour(spark, args.out, args.start)
    start = (last + timedelta(hours=1)).strftime(TS) if last else args.start
    newest = newest_live_hour(spark, url, props, args.pg_taxi_table)
    if newest is None:
        print(f"{args.pg_taxi_table} has no final hours yet - nothing to do")
        return spark.stop()
    end = newest.strftime(TS)  # exclusive: the newest hour waits for the next run
    weather_newest = newest_weather_hour(spark, url, props, args.pg_weather_table)
    if weather_newest is None:
        print(f"{args.pg_weather_table} has no closed hours yet - nothing to do")
        return spark.stop()
    end = min(end, (weather_newest + timedelta(hours=1)).strftime(TS))
    if args.until and args.until < end:
        end = args.until
    if start >= end:
        print(f"Nothing new: processed through {last}, newest live hour is {newest}")
        return spark.stop()
    print(f"Processing hours {start} up to (not including) {end}")

    # 2. Read them from Postgres
    lookback = (datetime.strptime(start, TS) - timedelta(hours=WEATHER_LOOKBACK_HOURS)).strftime(TS)
    manhattan = load_manhattan_zones(spark, args.zones)
    live = read_jdbc(spark, url, props, counts_query(args.pg_taxi_table, start, end))
    observed = read_jdbc(spark, url, props, weather_query(args.pg_weather_table, lookback, end))

    # 3. Same feature logic as the batch job
    counts = counts_from_live(live, manhattan)
    weather = weather_from_observations(observed)
    rows = new_feature_rows(spark, manhattan, counts, weather, start, end).cache()

    n_hours = (datetime.strptime(end, TS) - datetime.strptime(start, TS)).total_seconds() // 3600
    n_rows = rows.count()
    expected = int(n_hours) * manhattan.count()
    print(f"New rows: {n_rows} (expected {expected} = {int(n_hours)} hours x zones)")
    if n_rows < expected:
        print(f"WARNING {expected - n_rows} zone-hours dropped: no weather for those hours "
              "or the hours before them")

    # 4. Append to the training table
    if args.dry_run:
        rows.orderBy("pickup_hour", "zone_id").show(10)
        print("Dry run - nothing written")
    elif current_generation(spark, url, props) != generation:
        print("The simulation was reset while preparing - nothing written")
    elif n_rows:
        rows.write.mode("append").partitionBy("year").parquet(args.out)
        print(f"Appended to {args.out}")
    spark.stop()


if __name__ == "__main__":
    main()
