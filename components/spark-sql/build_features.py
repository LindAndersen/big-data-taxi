"""
Spark SQL batch job (runs once): historical data -> PostgreSQL + training features.

Reads   <taxi-dir>/yellow_tripdata_YYYY-MM.parquet
        <weather-dir>/LCD_USW00094728_YYYY.csv      (NOAA LCD, Central Park)
        <zones>  (taxi_zone_lookup.csv)

Writes  <out>/year=YYYY/*.parquet   training features, one row per Manhattan zone per hour
        with --postgres also:
        Postgres <pg-taxi-table>     zone_id, pickup_hour, trip_count
                                     (same schema as live_taxi from the streaming job)
        Postgres <pg-weather-table>  observation_hour, temperature_c, humidity_pct,
                                     wind_speed_kmh, precipitation_mm
                                     (same units/names as weather_forecasts from the stream)

The cleaning is done once; both outputs are built from the same hourly counts and
weather, so Postgres and the training data always agree. The feature logic itself
lives in features.py (shared with prepare_training_observations.py).

The NOAA LCD export is metric (C, mm, %, wind in m/s). Wind is converted to km/h
so all weather uses the same units as the Open-Meteo forecasts (C, mm, %, km/h):
the model is trained in the same units it gets at prediction time. The job stops
if a weather file looks like it is in Fahrenheit (older LCD exports were imperial).

Local test (from the spark-sql folder, venv active; no Postgres needed):
    python build_features.py --start-year 2023 --end-year 2023

Cluster (paths are HDFS URLs, POSTGRES_* from the ConfigMap and Secret):
    python build_features.py \
        --taxi-dir hdfs://taxi-platform-namenode:8020/historical/taxi \
        --weather-dir hdfs://taxi-platform-namenode:8020/historical/weather \
        --zones hdfs://taxi-platform-namenode:8020/historical/reference/taxi_zone_lookup.csv \
        --out hdfs://taxi-platform-namenode:8020/processed/features \
        --start-year 2017 --end-year 2024 --strict --postgres
"""
import argparse
from functools import reduce

from pyspark.errors import AnalysisException
from pyspark.sql import SparkSession, functions as F

from features import (
    WEATHER_COLS,
    build_feature_table,
    hourly_spine,
    load_manhattan_zones,
    postgres_connection,
    postgres_row_count,
    write_postgres,
)


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--taxi-dir", default="data")
    p.add_argument("--weather-dir", default="data")
    p.add_argument("--zones", default="data/taxi_zone_lookup.csv")
    p.add_argument("--out", default="out/features")
    p.add_argument(
        "--skip-existing",
        action="store_true",
        help="skip a completed output and refuse to replace an incomplete output",
    )
    p.add_argument("--start-year", type=int, default=2017)
    p.add_argument("--end-year", type=int, default=2024)
    p.add_argument("--driver-memory", default="4g")
    p.add_argument("--cores", type=int, default=4,
                   help="parallel tasks in local mode (fewer = less memory)")
    p.add_argument(
        "--strict",
        action="store_true",
        help="fail if any taxi month or weather year is missing",
    )
    p.add_argument(
        "--postgres",
        action="store_true",
        help="also write hourly counts and weather to Postgres (POSTGRES_* env vars)",
    )
    p.add_argument("--pg-taxi-table", default="historical_taxi")
    p.add_argument("--pg-weather-table", default="weather_observations")
    return p.parse_args()


def to_num(col_name):
    """Strip stray flag characters, then convert; NULL if unparseable."""
    return F.regexp_replace(F.col(col_name), r"[^0-9.\-]", "").try_cast("double")


def load_weather(spark, weather_dir, years):
    """One cleaned row per hour from NOAA LCD: only hourly FM-15 reports,
    trace precipitation 'T' -> 0.0, wind m/s -> km/h."""
    frames, missing = [], []
    for y in years:
        path = f"{weather_dir}/LCD_USW00094728_{y}.csv"
        try:
            df = spark.read.csv(path, header=True)
        except AnalysisException:
            missing.append(y)
            continue
        precip = (
            F.when(F.trim(F.col("HourlyPrecipitation")) == "T", F.lit(0.0))
            .otherwise(to_num("HourlyPrecipitation"))
        )
        frames.append(
            df.where(F.trim(F.col("REPORT_TYPE")) == "FM-15").select(
                F.date_trunc("hour", F.try_to_timestamp(F.col("DATE"))).alias("hour"),
                to_num("HourlyDryBulbTemperature").alias("temperature"),  # C
                precip.alias("precipitation"),                             # mm
                to_num("HourlyRelativeHumidity").alias("humidity"),        # %
                (to_num("HourlyWindSpeed") * 3.6).alias("wind_speed"),     # m/s -> km/h
            )
        )
    if not frames:
        raise SystemExit("No weather files found - check --weather-dir")
    weather = (
        reduce(lambda a, b: a.unionByName(b), frames)
        .where(F.col("hour").isNotNull())
        .groupBy("hour")
        .agg(*[F.avg(c).alias(c) for c in WEATHER_COLS])
    )
    check_weather_units(weather)
    return weather, missing


def check_weather_units(weather):
    """Stop if a year looks like Fahrenheit: NYC's yearly mean is ~13 C but ~55 F."""
    yearly = (
        weather.groupBy(F.year("hour").alias("year"))
        .agg(F.avg("temperature").alias("mean_temp"))
        .collect()
    )
    suspicious = sorted(r["year"] for r in yearly if r["mean_temp"] is not None and r["mean_temp"] > 30)
    if suspicious:
        raise SystemExit(
            f"Weather years {suspicious} have a mean temperature above 30 - "
            "probably Fahrenheit (imperial LCD export). Re-download them in metric."
        )


def taxi_counts(spark, taxi_dir, manhattan, years):
    """Pickups per Manhattan zone per hour (only zone-hours with trips). Each
    monthly file is read and aggregated on its own, so column-type differences
    between years cannot break the read."""
    frames, missing = [], []
    for y in years:
        for m in range(1, 13):
            path = f"{taxi_dir}/yellow_tripdata_{y}-{m:02d}.parquet"
            try:
                df = spark.read.parquet(path)
            except AnalysisException:
                missing.append(f"{y}-{m:02d}")
                continue
            next_y, next_m = (y + 1, 1) if m == 12 else (y, m + 1)
            start = f"{y}-{m:02d}-01"
            end = f"{next_y}-{next_m:02d}-01"
            frames.append(
                df.select(
                    F.col("PULocationID").try_cast("int").alias("zone_id"),
                    F.col("tpep_pickup_datetime").try_cast("timestamp").alias("ts"),
                )
                .where((F.col("ts") >= start) & (F.col("ts") < end))
                .join(F.broadcast(manhattan), "zone_id")
                .groupBy("zone_id", F.date_trunc("hour", "ts").alias("hour"))
                .agg(F.count("*").alias("trip_count"))
            )
    if not frames:
        raise SystemExit("No taxi files found - check --taxi-dir")
    return reduce(lambda a, b: a.unionByName(b), frames), missing


def write_to_postgres(spark, counts, weather, args):
    """Historical counts and weather -> Postgres, in the streaming job's format."""
    url, props = postgres_connection()

    pg_counts = counts.select(
        "zone_id",
        F.col("hour").cast("timestamp_ntz").alias("pickup_hour"),
        "trip_count",
    )
    pg_weather = weather.select(
        F.col("hour").cast("timestamp_ntz").alias("observation_hour"),
        F.col("temperature").alias("temperature_c"),
        F.col("humidity").alias("humidity_pct"),
        F.col("wind_speed").alias("wind_speed_kmh"),
        F.col("precipitation").alias("precipitation_mm"),
    )
    write_postgres(pg_counts, args.pg_taxi_table, url, props)
    write_postgres(pg_weather, args.pg_weather_table, url, props)

    for table in (args.pg_taxi_table, args.pg_weather_table):
        print(f"Postgres {table}: {postgres_row_count(spark, table, url, props)} rows")


def main():
    args = parse_args()
    years = range(args.start_year, args.end_year + 1)

    builder = SparkSession.builder.appName("build-features")
    if args.postgres:
        # JDBC driver (ignored when spark-submit already got it via --packages)
        builder = builder.config("spark.jars.packages", "org.postgresql:postgresql:42.7.4")
    spark = (
        builder
        .master(f"local[{args.cores}]")
        .config("spark.driver.memory", args.driver_memory)
        .config("spark.sql.shuffle.partitions", "16")
        # treat all timestamps as plain local clock time (no DST shifts)
        .config("spark.sql.session.timeZone", "UTC")
        .getOrCreate()
    )

    if args.skip_existing:
        jvm = spark.sparkContext._jvm
        conf = spark.sparkContext._jsc.hadoopConfiguration()
        output = jvm.org.apache.hadoop.fs.Path(args.out)
        filesystem = output.getFileSystem(conf)
        if filesystem.exists(output):
            complete = filesystem.exists(jvm.org.apache.hadoop.fs.Path(output, "_SUCCESS"))
            spark.stop()
            if complete:
                print(f"Completed feature snapshot already exists at {args.out}")
                return
            raise SystemExit(f"Output exists without _SUCCESS: {args.out}")

    manhattan = load_manhattan_zones(spark, args.zones)
    weather, missing_weather = load_weather(spark, args.weather_dir, years)
    counts, missing_taxi = taxi_counts(spark, args.taxi_dir, manhattan, years)

    if args.strict and (missing_weather or missing_taxi):
        raise SystemExit(
            f"Missing input - weather years: {missing_weather}, "
            f"taxi months: {missing_taxi}"
        )

    # Both outputs are built from these, so compute them once.
    counts = counts.cache()
    weather = weather.cache()

    # Output 1: Postgres (history for the live side)
    if args.postgres:
        write_to_postgres(spark, counts, weather, args)

    # Output 2: training features in HDFS
    spine = hourly_spine(spark, f"{args.start_year}-01-01 00:00:00",
                         f"{args.end_year + 1}-01-01 00:00:00")
    features = build_feature_table(manhattan, spine, counts, weather)

    mode = "errorifexists" if args.skip_existing else "overwrite"
    features.write.mode(mode).partitionBy("year").parquet(args.out)

    # sanity checks, read back from what was actually written
    out = spark.read.parquet(args.out)
    print("rows written:", out.count())
    out.groupBy("year").agg(
        F.count("*").alias("rows"), F.sum("trip_count").alias("trips")
    ).orderBy("year").show(truncate=False)
    out.select(
        *[F.sum(F.col(c).isNull().cast("int")).alias(c) for c in WEATHER_COLS]
    ).show()
    out.select(
        *[F.round(F.avg(c), 2).alias(f"avg_{c}") for c in WEATHER_COLS]
    ).show()  # quick unit check: temperature in C, wind in km/h, precipitation in mm
    if missing_weather:
        print("WARNING missing weather years:", missing_weather)
    if missing_taxi:
        print(
            f"WARNING {len(missing_taxi)} taxi months missing "
            f"(their zone-hours are written as 0 trips): {missing_taxi[:12]}..."
        )
    spark.stop()


if __name__ == "__main__":
    main()
