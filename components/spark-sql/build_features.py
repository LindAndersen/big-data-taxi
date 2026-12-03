"""
Spark SQL batch job: build the zone-per-hour training feature table.

Reads   <taxi-dir>/yellow_tripdata_YYYY-MM.parquet
        <weather-dir>/LCD_USW00094728_YYYY.csv
        <zones>  (taxi_zone_lookup.csv)
Writes  <out>/year=YYYY/*.parquet   (one row per Manhattan zone per hour)

Local test (from the spark-sql folder, venv active):
    python build_features.py --start-year 2023 --end-year 2023

Cluster (paths are HDFS URLs):
    python build_features.py \
        --taxi-dir hdfs://taxi-platform-namenode:8020/historical/taxi \
        --weather-dir hdfs://taxi-platform-namenode:8020/historical/weather \
        --zones hdfs://taxi-platform-namenode:8020/historical/reference/taxi_zone_lookup.csv \
        --out hdfs://taxi-platform-namenode:8020/processed/features \
        --start-year 2017 --end-year 2024 --strict
"""
import argparse
from functools import reduce

from pyspark.errors import AnalysisException
from pyspark.sql import SparkSession, Window, functions as F

WEATHER_COLS = ["temperature", "precipitation", "humidity", "wind_speed"]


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
    return p.parse_args()


def to_num(col_name):
    """Strip stray flag characters, then convert; NULL if unparseable."""
    return F.regexp_replace(F.col(col_name), r"[^0-9.\-]", "").try_cast("double")


def load_manhattan_zones(spark, zones_path):
    zones = spark.read.csv(zones_path, header=True)
    return zones.where(F.col("Borough") == "Manhattan").select(
        F.col("LocationID").try_cast("int").alias("zone_id")
    )


def load_weather(spark, weather_dir, years):
    """One cleaned row per hour: only hourly FM-15 reports, 'T' -> 0.0."""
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
                to_num("HourlyDryBulbTemperature").alias("temperature"),
                precip.alias("precipitation"),
                to_num("HourlyRelativeHumidity").alias("humidity"),
                to_num("HourlyWindSpeed").alias("wind_speed"),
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
    return weather, missing


def hourly_spine(spark, start_year, end_year):
    """Every hour in the range, so hours without trips/weather still exist."""
    return spark.sql(
        f"""
        SELECT explode(sequence(
            timestamp'{start_year}-01-01 00:00:00',
            timestamp'{end_year}-12-31 23:00:00',
            interval 1 hour)) AS hour
        """
    )


def fill_weather_gaps(spine, weather):
    """Left join weather onto every hour, carry the last reading forward."""
    w = Window.orderBy("hour").rowsBetween(Window.unboundedPreceding, 0)
    full = spine.join(weather, "hour", "left")
    for c in WEATHER_COLS:
        full = full.withColumn(c, F.last(c, ignorenulls=True).over(w))
    return full


def taxi_counts(spark, taxi_dir, manhattan, years):
    """Pickups per Manhattan zone per hour. Each monthly file is read and
    aggregated on its own, so column-type differences between years
    cannot break the read."""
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


def main():
    args = parse_args()
    years = range(args.start_year, args.end_year + 1)

    spark = (
        SparkSession.builder.appName("build-features")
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

    spine = hourly_spine(spark, args.start_year, args.end_year)
    weather_full = fill_weather_gaps(spine, weather)

    features = (
        manhattan.crossJoin(spine)  # every zone x every hour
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
