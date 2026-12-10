"""Fetch the current seven-day Central Park forecast and score each hour."""

import argparse
import os
from datetime import datetime, timedelta

import psycopg
from pyspark.sql import SparkSession

from forecast import forecast
from predict_pickups import forecast_features, select_model
from score_forecast_hours import FORECAST_SCHEMA, INSERT_PREDICTION


INSERT_FORECAST = """
INSERT INTO public.ml_ready_weather_forecasts
    (valid_hour, issued_at, temperature, precipitation, humidity, wind_speed)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (valid_hour, issued_at) DO NOTHING
"""


def score_window(spark, connection, model_root):
    # The producer's existing fetch function validates the seven complete local days.
    weather = [
        (datetime.fromisoformat(event["forecast_for"]), datetime.fromisoformat(event["fetched_at"]),
         event["temperature_c"], event["precipitation_mm"], event["humidity_pct"], event["wind_speed_kmh"])
        for event in forecast()
    ]
    issued_at = weather[0][1]
    with connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(INSERT_FORECAST, weather)

    cutoff, model = select_model(spark, model_root, issued_at)
    zones = [row[0] for row in connection.execute(
        "SELECT zone_id FROM public.taxi_zones ORDER BY zone_id"
    )]
    if not zones:
        raise ValueError("No taxi zones are available for scoring")
    rows = spark.createDataFrame([
        (target, issued, *(float(value) if value is not None else None for value in values))
        for target, issued, *values in weather
    ], FORECAST_SCHEMA)
    features = forecast_features(
        spark, rows, zones, weather[0][0], weather[-1][0] + timedelta(hours=1),
        issued_at, "America/New_York",
    )
    predictions = model.transform(features).selectExpr(
        "unix_seconds(pickup_hour) AS pickup_epoch", "zone_id", "prediction"
    ).collect()
    instants = {int(row[0].timestamp()): row[0] for row in weather}
    with connection.transaction(), connection.cursor() as cursor:
        cursor.executemany(INSERT_PREDICTION, [
            (instants[row.pickup_epoch], row.zone_id, issued_at, f"through-{cutoff}", row.prediction)
            for row in predictions
        ])
    print(f"Scored {len(weather)} forecast hours for {len(zones)} zones using through-{cutoff}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-root", required=True)
    args = parser.parse_args()
    spark = SparkSession.builder.appName("taxi-open-meteo-scorer").getOrCreate()
    try:
        with psycopg.connect(
            host=os.environ["POSTGRES_HOST"],
            port=os.environ.get("POSTGRES_PORT", "5432"),
            dbname=os.environ.get("POSTGRES_DB", "taxi_demo"),
            user=os.environ["POSTGRES_USER"],
            password=os.environ["POSTGRES_PASSWORD"],
            connect_timeout=10,
            options="-c timezone=UTC",
            autocommit=True,
        ) as connection:
            score_window(spark, connection, args.model_root)
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
