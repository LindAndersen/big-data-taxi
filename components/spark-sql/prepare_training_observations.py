"""
Spark SQL batch job (recurring): new live observations in PostgreSQL -> training features.

Run it before each retraining. Every run picks up the hours that have finished since the
last run and appends them to the same feature table build_features.py created, so the
MLlib job trains on history + everything observed since.

Reads   Postgres live_taxi          zone_id, pickup_hour, trip_count   (streaming job)
        Postgres weather_forecasts  forecast_hour, fetched_at_utc, temperature_c, ...
        <zones> taxi_zone_lookup.csv
        <out>   the existing feature table, to find the last hour already processed
Appends <out>/year=YYYY/*.parquet   one row per Manhattan zone per hour (same schema)

Weather: the 2025+ training data uses forecasts, since that is the only weather the live
side has. For each hour we take the newest forecast that was fetched *before* the hour
started - the most accurate forecast that could actually have been known then, so no
information from the future leaks into training.

Which hours: from the hour after the newest one already in <out> (or --start on the
first run) up to, but not including, the newest hour in live_taxi. The newest hour is
left for the next run in case the stream is still writing it.

Cluster (POSTGRES_* from the ConfigMap and Secret):
    python prepare_training_observations.py \
        --zones hdfs://taxi-platform-namenode:8020/historical/reference/taxi_zone_lookup.csv \
        --out hdfs://taxi-platform-namenode:8020/processed/features
"""
import argparse
from datetime import datetime, timedelta

from pyspark.errors import AnalysisException
from pyspark.sql import SparkSession, functions as F

from features import (
    WEATHER_COLS,
    build_feature_table,
    hourly_spine,
    load_manhattan_zones,
    postgres_connection,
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
    p.add_argument("--pg-taxi-table", default="live_taxi")
    p.add_argument("--pg-weather-table", default="weather_forecasts")
    p.add_argument("--any-forecast", action="store_true",
                   help="use the newest forecast per hour even if it was fetched after the hour "
                        "started (only for testing; leaks future information)")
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
    """Newest pickup_hour the stream has written, or None."""
    query = f"(SELECT max(pickup_hour) AS h FROM {table}) AS t"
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
    """Trips per zone per hour in [start, end). Postgres does the filtering."""
    return f"""(
        SELECT zone_id, pickup_hour, trip_count
        FROM {table}
        WHERE pickup_hour >= TIMESTAMP '{start}' AND pickup_hour < TIMESTAMP '{end}'
    ) AS t"""


def forecasts_query(table, start, end, any_forecast=False):
    """One forecast per hour in [start, end): the newest one fetched before the hour began.

    forecast_hour is New York clock time, fetched_at_utc is UTC, so both are turned into
    real instants (timestamptz) before comparing them."""
    issued_before = "" if any_forecast else (
        "AND (fetched_at_utc AT TIME ZONE 'UTC') "
        "<= (forecast_hour AT TIME ZONE 'America/New_York')"
    )
    return f"""(
        SELECT DISTINCT ON (forecast_hour)
               forecast_hour, temperature_c, precipitation_mm, humidity_pct, wind_speed_kmh
        FROM {table}
        WHERE forecast_hour >= TIMESTAMP '{start}' AND forecast_hour < TIMESTAMP '{end}'
          {issued_before}
        ORDER BY forecast_hour, fetched_at_utc DESC
    ) AS t"""


# --- Turning Postgres rows into the shapes features.py expects --------------------------

def counts_from_live(live, manhattan):
    """live_taxi rows -> zone_id, hour, trip_count (Manhattan only, one row per zone-hour).
    Manhattan is filtered here too, so this job is correct even if the stream is not.
    max() guards against a zone-hour written twice (e.g. after a stream restart)."""
    return (
        live.join(F.broadcast(manhattan), "zone_id")
        .groupBy("zone_id", F.col("pickup_hour").cast("timestamp").alias("hour"))
        .agg(F.max("trip_count").cast("long").alias("trip_count"))
    )


def weather_from_forecasts(forecasts):
    """weather_forecasts rows -> hour + WEATHER_COLS (same units as the training data)."""
    return forecasts.select(
        F.col("forecast_hour").cast("timestamp").alias("hour"),
        F.col("temperature_c").alias("temperature"),
        F.col("precipitation_mm").alias("precipitation"),
        F.col("humidity_pct").alias("humidity"),
        F.col("wind_speed_kmh").alias("wind_speed"),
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

    # 1. Which hours are new?
    last = last_processed_hour(spark, args.out, args.start)
    start = (last + timedelta(hours=1)).strftime(TS) if last else args.start
    newest = newest_live_hour(spark, url, props, args.pg_taxi_table)
    if newest is None:
        print(f"{args.pg_taxi_table} is empty - nothing to do")
        return spark.stop()
    end = newest.strftime(TS)  # exclusive: the newest hour waits for the next run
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
    forecasts = read_jdbc(spark, url, props,
                          forecasts_query(args.pg_weather_table, lookback, end, args.any_forecast))

    # 3. Same feature logic as the batch job
    counts = counts_from_live(live, manhattan)
    weather = weather_from_forecasts(forecasts)
    rows = new_feature_rows(spark, manhattan, counts, weather, start, end).cache()

    n_hours = (datetime.strptime(end, TS) - datetime.strptime(start, TS)).total_seconds() // 3600
    n_rows = rows.count()
    expected = int(n_hours) * manhattan.count()
    print(f"New rows: {n_rows} (expected {expected} = {int(n_hours)} hours x zones)")
    if n_rows < expected:
        print(f"WARNING {expected - n_rows} zone-hours dropped: no forecast for those hours "
              "or the hours before them")

    # 4. Append to the training table
    if args.dry_run:
        rows.orderBy("pickup_hour", "zone_id").show(10)
        print("Dry run - nothing written")
    elif n_rows:
        rows.write.mode("append").partitionBy("year").parquet(args.out)
        print(f"Appended to {args.out}")
    spark.stop()


if __name__ == "__main__":
    main()
