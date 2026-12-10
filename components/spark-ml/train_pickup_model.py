import argparse
import json
import re
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pyspark.ml import Pipeline
from pyspark.ml.evaluation import RegressionEvaluator
from pyspark.ml.feature import OneHotEncoder, SQLTransformer, StringIndexer, VectorAssembler
from pyspark.ml.regression import LinearRegression
from pyspark.sql import SparkSession, functions as F
from pyspark.sql.types import TimestampNTZType

# Each zone gets its own weekly rhythm (zone x weekday x hour), plus a month effect.
CATEGORIES = ("zone_weekday_hour", "month")
WEATHER = ("temperature", "precipitation", "humidity", "wind_speed")
LABEL = "trip_count"
HOLIDAY_TIMEZONE = "America/New_York"


def _nth_weekday(year, month, weekday, n):
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7, weeks=n - 1)


def _last_weekday(year, month, weekday):
    last = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def holidays(first_year=2009, last_year=2035):
    """US federal holidays plus Christmas Eve, New Year's Eve and the day after Thanksgiving."""
    days = []
    for year in range(first_year, last_year + 1):
        thanksgiving = _nth_weekday(year, 11, 3, 4)
        days += [
            date(year, 1, 1), _nth_weekday(year, 1, 0, 3), _nth_weekday(year, 2, 0, 3),
            _last_weekday(year, 5, 0), date(year, 6, 19), date(year, 7, 4),
            _nth_weekday(year, 9, 0, 1), _nth_weekday(year, 10, 0, 2), date(year, 11, 11),
            thanksgiving, thanksgiving + timedelta(days=1),
            date(year, 12, 24), date(year, 12, 25), date(year, 12, 31),
        ]
    return sorted(set(days))


def model_pipeline():
    weather_values = [f"{name}_filled" for name in WEATHER]
    weather_flags = [f"{name}_missing" for name in WEATHER]
    expressions = []
    for name, value, flag in zip(WEATHER, weather_values, weather_flags):
        expressions.extend(
            [
                f"COALESCE(NANVL({name}, NULL), 0.0) AS {value}",
                f"CASE WHEN {name} IS NULL OR ISNAN({name}) THEN 1.0 ELSE 0.0 END AS {flag}",
            ]
        )
    holiday_dates = ", ".join(f"DATE'{day.isoformat()}'" for day in holidays())
    expressions.extend(
        [
            "CONCAT_WS('_', zone_id, weekday, hour_of_day) AS zone_weekday_hour",
            f"CASE WHEN TO_DATE(FROM_UTC_TIMESTAMP(pickup_hour, '{HOLIDAY_TIMEZONE}')) "
            f"IN ({holiday_dates}) THEN CAST(1.0 AS DOUBLE) ELSE CAST(0.0 AS DOUBLE) END AS holiday",
        ]
    )
    indexes = [f"{name}_index" for name in CATEGORIES]
    vectors = [f"{name}_vector" for name in CATEGORIES]
    return Pipeline(
        stages=[
            SQLTransformer(statement=f"SELECT *, {', '.join(expressions)} FROM __THIS__"),
            StringIndexer(inputCols=list(CATEGORIES), outputCols=indexes, handleInvalid="keep"),
            OneHotEncoder(inputCols=indexes, outputCols=vectors, dropLast=False),
            VectorAssembler(inputCols=vectors + weather_values + weather_flags + ["holiday"], outputCol="features"),
            LinearRegression(
                labelCol=LABEL, predictionCol="raw_pickup_prediction", regParam=0.01, solver="l-bfgs",
                maxIter=200,
            ),
            SQLTransformer(
                statement="SELECT *, GREATEST(raw_pickup_prediction, 0.0) AS prediction FROM __THIS__"
            ),
        ]
    )


def evaluate(pipeline, history, holdout):
    candidate = pipeline.fit(history)
    evaluator = RegressionEvaluator(labelCol=LABEL, metricName="mae")
    model_mae = evaluator.evaluate(candidate.transform(holdout))

    keys = ["zone_id", "weekday", "hour_of_day"]
    averages = history.groupBy(*keys).agg(F.avg(LABEL).alias("prediction"))
    mean_count = history.agg(F.avg(LABEL)).first()[0]
    baseline = holdout.join(averages, keys, "left").fillna({"prediction": mean_count})
    return {"model_mae": model_mae, "baseline_mae": evaluator.evaluate(baseline)}


def publish(spark, model, root, complete_through, metrics):
    jvm = spark._jvm
    conf = spark.sparkContext._jsc.hadoopConfiguration()
    path = jvm.org.apache.hadoop.fs.Path
    filesystem = root.getFileSystem(conf)
    staging = path(root, f".staging-{uuid4().hex}")
    destination = path(root, f"through-{complete_through}")
    try:
        model.save(path(staging, "model").toString())
        spark.createDataFrame([metrics]).coalesce(1).write.json(path(staging, "metrics").toString())
        # Publish model and metrics together. FileContext refuses to replace an existing version.
        context = jvm.org.apache.hadoop.fs.FileContext.getFileContext(filesystem.getUri(), conf)
        options = spark.sparkContext._gateway.new_array(jvm.org.apache.hadoop.fs.Options.Rename, 0)
        context.rename(filesystem.makeQualified(staging), filesystem.makeQualified(destination), options)
    finally:
        filesystem.delete(staging, True)


def train(spark, args):
    spark.conf.set("spark.sql.session.timeZone", "UTC")
    conf = spark.sparkContext._jsc.hadoopConfiguration()
    root = spark._jvm.org.apache.hadoop.fs.Path(args.model_root)
    filesystem = root.getFileSystem(conf)
    versions = filesystem.listStatus(root) if filesystem.exists(root) else []
    cutoffs = [
        int(match[1])
        for version in versions
        if version.isDirectory() and (match := re.fullmatch(r"through-(-?\d+)", version.getPath().getName()))
    ]

    features = spark.read.parquet(args.features).select(
        "pickup_hour", LABEL, "zone_id", "month", "weekday", "hour_of_day", *WEATHER
    )
    if isinstance(features.schema["pickup_hour"].dataType, TimestampNTZType):
        if args.pickup_hour_timezone is None:
            raise ValueError("--pickup-hour-timezone is required for timestamp_ntz pickup_hour values")
        features = features.withColumn(
            "pickup_hour",
            F.to_utc_timestamp(F.col("pickup_hour").cast("timestamp_ltz"), args.pickup_hour_timezone),
        )
    if args.through is not None:
        # A backfill model trained only on hours before a fixed cutoff, so forecasts
        # issued before the regular models' cutoffs can be scored without lookahead.
        features = features.where(F.col("pickup_hour").cast("long") < args.through)
    # Train on a rolling window: older demand levels (pre-2023, the 2020 collapse) hurt accuracy.
    last_epoch = features.agg(F.max(F.col("pickup_hour").cast("long"))).first()[0]
    if last_epoch is not None:
        features = features.where(
            F.col("pickup_hour").cast("long") > last_epoch - args.history_days * 86400
        )
    features.persist()
    try:
        hours = features.select("pickup_hour").distinct()
        new_hours = hours
        if cutoffs and args.through is None:
            new_hours = hours.where(F.col("pickup_hour").cast("long") >= max(cutoffs))
        if args.through is None and new_hours.limit(args.min_new_hours).count() < args.min_new_hours:
            print("Waiting for more completed hours.")
            return

        summary = hours.agg(
            F.count("*").alias("hour_count"),
            F.max(F.col("pickup_hour").cast("long")).alias("last_epoch"),
        ).first()
        if summary.hour_count <= args.validation_hours:
            print("Waiting for enough hours for both training and validation.")
            return
        validation_start_epoch = (
            hours.orderBy(F.desc("pickup_hour"))
            .limit(args.validation_hours)
            .agg(F.min(F.col("pickup_hour").cast("long")))
            .first()[0]
        )
        is_holdout = F.col("pickup_hour").cast("long") >= validation_start_epoch
        pipeline = model_pipeline()
        metrics = evaluate(pipeline, features.where(~is_holdout), features.where(is_holdout))
        complete_through = summary.last_epoch + 3600
        metrics.update(
            complete_through_epoch=complete_through,
            validation_start_epoch=validation_start_epoch,
            validation_hours=args.validation_hours,
            total_hours=summary.hour_count,
        )
        publish(spark, pipeline.fit(features), root, complete_through, metrics)
        print(json.dumps(metrics, sort_keys=True))
    finally:
        features.unpersist()


def through_epoch(value):
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise argparse.ArgumentTypeError("--through needs a UTC offset, e.g. 2024-12-25T00:00:00-05:00")
    return int(instant.timestamp())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", default="/processed/features")
    parser.add_argument("--pickup-hour-timezone", help="IANA timezone used by timestamp_ntz inputs")
    parser.add_argument("--model-root", default="/models/pickup-regression")
    parser.add_argument("--min-new-hours", type=int, default=168)
    parser.add_argument("--validation-hours", type=int, default=24)
    parser.add_argument("--history-days", type=int, default=730,
                        help="Train only on this many days before the newest hour")
    parser.add_argument("--through", type=through_epoch,
                        help="Train once on hours before this ISO time with UTC offset, then exit")
    args = parser.parse_args()
    if min(args.min_new_hours, args.validation_hours, args.history_days) < 1:
        parser.error("hour counts must be positive")
    if args.pickup_hour_timezone is not None:
        try:
            ZoneInfo(args.pickup_hour_timezone)
        except (ValueError, ZoneInfoNotFoundError):
            parser.error("--pickup-hour-timezone must be a valid IANA time zone")

    spark = SparkSession.builder.appName("taxi-pickup-model-training").getOrCreate()
    try:
        train(spark, args)
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
