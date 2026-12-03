import argparse
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pyspark.sql import SparkSession, functions as F

WEATHER_COLUMNS = ("temperature", "precipitation", "humidity", "wind_speed")


def utc_timestamp(value):
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            raise ValueError
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected a timestamp with an explicit UTC offset") from error
    return timestamp.astimezone(timezone.utc)


def utc_hour(value):
    timestamp = utc_timestamp(value)
    if timestamp.minute or timestamp.second or timestamp.microsecond:
        raise argparse.ArgumentTypeError("expected a UTC hour boundary, such as 2025-01-01T14:00Z")
    return timestamp


def zone_hours(spark, zones, start, end):
    hours = spark.range(int(start.timestamp()), int(end.timestamp()), 3600).select(
        F.timestamp_seconds("id").alias("pickup_hour")
    )
    zone_frame = spark.createDataFrame([(zone,) for zone in zones], "zone_id int")
    return hours.crossJoin(zone_frame)


def calendar_columns(calendar_timezone):
    local_hour = F.from_utc_timestamp("pickup_hour", calendar_timezone)
    return (
        F.year(local_hour).alias("year"),
        F.month(local_hour).alias("month"),
        F.dayofweek(local_hour).alias("weekday"),
        F.hour(local_hour).alias("hour_of_day"),
    )


def prepare_hourly(spark, taxi, weather, zones, start, end, weather_max_age, calendar_timezone):
    spark.conf.set("spark.sql.session.timeZone", "UTC")
    pickups = (
        taxi.where((F.col("pickup_timestamp") >= start) & (F.col("pickup_timestamp") < end))
        .groupBy("zone_id", F.date_trunc("hour", "pickup_timestamp").alias("pickup_hour"))
        .count()
        .withColumnRenamed("count", "trip_count")
    )

    age = F.expr(f"INTERVAL {int(weather_max_age)} MINUTES")
    hour = F.expr("INTERVAL 1 HOUR")
    measured_at = F.col("weather_timestamp")
    measurement_hour = F.date_trunc("hour", measured_at)
    first_hour = F.when(measurement_hour == measured_at, measurement_hour).otherwise(measurement_hour + hour)
    first_hour = F.greatest(first_hour, F.lit(start))
    last_hour = F.least(F.date_trunc("hour", measured_at + age), F.lit(end) - hour)

    # Expand each measurement to only the hour starts it can inform.
    weather_keys = ["pickup_hour"]
    if "zone_id" in weather.columns:
        weather_keys.append("zone_id")
    hourly_weather = (
        weather.where((measured_at >= F.lit(start) - age) & (measured_at < end))
        .withColumn(
            "pickup_hour",
            F.explode(F.when(first_hour <= last_hour, F.sequence(first_hour, last_hour, hour))),
        )
        .groupBy(*weather_keys)
        .agg(
            F.max(
                F.struct(
                    measured_at,
                    *(F.col(name).cast("double").alias(name) for name in WEATHER_COLUMNS),
                )
            ).alias("reading")
        )
        .select(*weather_keys, *(F.col(f"reading.{name}").alias(name) for name in WEATHER_COLUMNS))
    )

    return (
        zone_hours(spark, zones, start, end)
        .join(pickups, ["zone_id", "pickup_hour"], "left")
        .fillna({"trip_count": 0})
        .join(hourly_weather, weather_keys, "left")
        .select(
            "zone_id",
            "pickup_hour",
            *calendar_columns(calendar_timezone),
            "trip_count",
            *WEATHER_COLUMNS,
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--taxi", default="/processed/taxi")
    parser.add_argument("--weather", default="/processed/weather")
    parser.add_argument("--output", default="/processed/hourly_features")
    parser.add_argument("--start", required=True, type=utc_hour)
    parser.add_argument("--complete-through", required=True, type=utc_hour)
    parser.add_argument("--zones", required=True, nargs="+", type=int)
    parser.add_argument("--weather-max-age-minutes", default=30, type=int)
    parser.add_argument("--calendar-timezone", default="America/New_York")
    args = parser.parse_args()

    if args.start >= args.complete_through:
        parser.error("--complete-through must be later than --start")
    if args.weather_max_age_minutes < 0:
        parser.error("--weather-max-age-minutes must be nonnegative")
    try:
        ZoneInfo(args.calendar_timezone)
    except (ValueError, ZoneInfoNotFoundError):
        parser.error("--calendar-timezone must be a valid IANA time zone")

    spark = SparkSession.builder.appName("taxi-hourly-features").getOrCreate()
    try:
        hourly = prepare_hourly(
            spark,
            spark.read.parquet(args.taxi),
            spark.read.parquet(args.weather),
            sorted(set(args.zones)),
            args.start,
            args.complete_through,
            args.weather_max_age_minutes,
            args.calendar_timezone,
        )
        hourly.write.mode("overwrite").parquet(args.output)
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
