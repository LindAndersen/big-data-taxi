import argparse
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pyspark.ml import PipelineModel
from pyspark.sql import SparkSession, functions as F

from prepare_hourly import WEATHER_COLUMNS, calendar_columns, utc_hour, utc_timestamp, zone_hours


def published_models(spark, model_root):
    conf = spark.sparkContext._jsc.hadoopConfiguration()
    root = spark._jvm.org.apache.hadoop.fs.Path(model_root)
    filesystem = root.getFileSystem(conf)
    versions = filesystem.listStatus(root) if filesystem.exists(root) else []
    return sorted(
        (int(match[1]), version.getPath().toString())
        for version in versions
        if version.isDirectory()
        and (match := re.fullmatch(r"through-(-?\d+)", version.getPath().getName()))
    )


def select_model(spark, model_root, as_of):
    eligible = [version for version in published_models(spark, model_root)
                if version[0] <= as_of.timestamp()]
    if not eligible:
        raise ValueError(f"No model in {model_root} trained through {as_of.isoformat()} or earlier")
    cutoff, path = max(eligible)
    return cutoff, PipelineModel.load(f"{path}/model")


def forecast_features(spark, forecasts, zones, start, end, as_of, calendar_timezone):
    spark.conf.set("spark.sql.session.timeZone", "UTC")
    keys = ["pickup_hour"]
    if "zone_id" in forecasts.columns:
        keys.append("zone_id")

    available = (
        forecasts.where(
            (F.col("valid_hour") >= start) & (F.col("valid_hour") < end) & (F.col("issued_at") <= as_of)
        )
        .withColumnRenamed("valid_hour", "pickup_hour")
        .groupBy(*keys)
        .agg(
            F.max(
                F.struct(
                    F.col("issued_at"),
                    *(F.col(name).cast("double").alias(name) for name in WEATHER_COLUMNS),
                )
            ).alias("forecast")
        )
        .select(
            *keys,
            F.col("forecast.issued_at").alias("forecast_issued_at"),
            *(F.col(f"forecast.{name}").alias(name) for name in WEATHER_COLUMNS),
        )
    )
    return (
        zone_hours(spark, zones, start, end)
        .join(available, keys, "left")
        .select(
            "zone_id",
            "pickup_hour",
            *calendar_columns(calendar_timezone),
            "forecast_issued_at",
            *WEATHER_COLUMNS,
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--forecasts", default="/processed/weather_forecasts")
    parser.add_argument("--model-root", default="/models/pickup-regression")
    parser.add_argument("--output", default="/processed/pickup_predictions")
    parser.add_argument("--as-of", required=True, type=utc_timestamp)
    parser.add_argument("--start", required=True, type=utc_hour)
    parser.add_argument("--end", required=True, type=utc_hour)
    parser.add_argument("--zones", required=True, nargs="+", type=int)
    parser.add_argument("--calendar-timezone", default="America/New_York")
    args = parser.parse_args()

    if not args.as_of <= args.start < args.end:
        parser.error("expected --as-of <= --start < --end")
    try:
        ZoneInfo(args.calendar_timezone)
    except (ValueError, ZoneInfoNotFoundError):
        parser.error("--calendar-timezone must be a valid IANA time zone")

    spark = SparkSession.builder.appName("taxi-pickup-predictions").getOrCreate()
    try:
        cutoff, model = select_model(spark, args.model_root, args.as_of)
        features = forecast_features(
            spark,
            spark.read.parquet(args.forecasts),
            sorted(set(args.zones)),
            args.start,
            args.end,
            args.as_of,
            args.calendar_timezone,
        )
        predictions = model.transform(features).select(
            "zone_id",
            "pickup_hour",
            "prediction",
            "forecast_issued_at",
            F.lit(args.as_of).alias("prediction_as_of"),
            F.lit(cutoff).cast("long").alias("model_complete_through_epoch"),
        )
        predictions.write.mode("overwrite").parquet(args.output)
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
