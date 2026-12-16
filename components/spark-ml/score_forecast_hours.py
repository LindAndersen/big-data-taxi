"""Fetch the forecasts known at the simulation time from Open-Meteo, store them in
PostgreSQL, and score each forecast revision across all Manhattan zones."""

import argparse
import os
import time
from datetime import datetime, timedelta, timezone

import psycopg
from pyspark.ml import PipelineModel
from pyspark.sql import SparkSession, functions as F

from open_meteo_forecasts import PreviousRuns
from predict_pickups import forecast_features, published_models

# The simulation starts (and every reset returns) here: 2025-01-01 00:00 in New York.
LIVE_START = datetime(2025, 1, 1, 5, tzinfo=timezone.utc)

CLOCK = """
SELECT simulated_at + CASE WHEN running
         THEN (statement_timestamp() - anchored_at) * speed ELSE interval '0 seconds' END,
       generation
FROM public.simulation_clock WHERE singleton
"""

LAST_ISSUE = """
SELECT max(issued_at) FROM public.ml_ready_weather_forecasts WHERE valid_hour >= %s
"""

INSERT_FORECAST = """
INSERT INTO public.ml_ready_weather_forecasts
    (valid_hour, issued_at, temperature, precipitation, humidity, wind_speed)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (valid_hour, issued_at) DO NOTHING
"""


UNSCORED = """
FROM public.ml_ready_weather_forecasts AS forecast
WHERE forecast.issued_at <= LEAST(forecast.valid_hour, CURRENT_TIMESTAMP)
  AND EXISTS (
    SELECT 1 FROM public.taxi_zones AS zone
    WHERE NOT EXISTS (
      SELECT 1 FROM public.demand_predictions AS prediction
      WHERE prediction.pickup_hour = forecast.valid_hour
        AND prediction.zone_id = zone.zone_id
        AND prediction.prediction_as_of = forecast.issued_at
    )
  )
"""

# The oldest issue time that still has unscored forecasts; all of them are scored together.
NEXT_ISSUE = f"""
SELECT min(forecast.issued_at) {UNSCORED} AND forecast.issued_at >= %s
"""

READY_FORECASTS = f"""
SELECT forecast.valid_hour, forecast.issued_at, forecast.temperature,
       forecast.precipitation, forecast.humidity, forecast.wind_speed
{UNSCORED} AND forecast.issued_at = %s
ORDER BY forecast.valid_hour
"""

INSERT_PREDICTION = """
INSERT INTO public.demand_predictions
    (pickup_hour, zone_id, prediction_as_of, model_version, predicted_pickups)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (pickup_hour, zone_id, prediction_as_of) DO NOTHING
"""

FORECAST_SCHEMA = """
valid_hour timestamp, issued_at timestamp, temperature double,
precipitation double, humidity double, wind_speed double
"""


def ingest_forecasts(connection, source):
    """Store every forecast issued since the last stored one, up to the simulation time.
    A reset deletes the run's forecasts, so the new run starts again at LIVE_START."""
    as_of, generation = connection.execute(CLOCK).fetchone()
    last = connection.execute(LAST_ISSUE, (LIVE_START,)).fetchone()[0]
    forecasts = source.issued_between(last, as_of, LIVE_START)
    if not forecasts:
        return
    with connection.transaction(), connection.cursor() as cursor:
        current = cursor.execute(
            "SELECT generation FROM public.simulation_clock WHERE singleton FOR SHARE"
        ).fetchone()
        if current != (generation,):
            return
        cursor.executemany(INSERT_FORECAST, forecasts)
    print(f"Stored {len(forecasts)} forecasts issued {forecasts[0][1].isoformat()} to "
          f"{forecasts[-1][1].isoformat()}", flush=True)


def score_hours(spark, connection, model_root, poll_seconds):
    loaded_path = None
    model = None
    source = PreviousRuns()
    while True:
        ingest_forecasts(connection, source)
        versions = published_models(spark, model_root)
        if not versions:
            time.sleep(poll_seconds)
            continue

        oldest_cutoff = datetime.fromtimestamp(versions[0][0], timezone.utc)
        generation = connection.execute(
            "SELECT generation FROM public.simulation_clock WHERE singleton"
        ).fetchone()[0]
        issued_at = connection.execute(NEXT_ISSUE, (oldest_cutoff,)).fetchone()[0]
        if issued_at is None:
            time.sleep(poll_seconds)
            continue
        forecasts = connection.execute(READY_FORECASTS, (issued_at,)).fetchall()
        if not forecasts:
            continue

        cutoff, path = next(
            (cutoff, path) for cutoff, path in reversed(versions)
            if cutoff <= issued_at.timestamp()
        )
        if path != loaded_path:
            model = PipelineModel.load(f"{path}/model")
            loaded_path = path

        zones = [row[0] for row in connection.execute(
            "SELECT zone_id FROM public.taxi_zones ORDER BY zone_id"
        )]
        # One issue time covers target hours a day apart (one per lead), so build the
        # span and keep only the hours that have this forecast.
        valid_hours = [row[0] for row in forecasts]
        features = forecast_features(
            spark, spark.createDataFrame(forecasts, FORECAST_SCHEMA), zones,
            min(valid_hours), max(valid_hours) + timedelta(hours=1), issued_at, "America/New_York",
        ).where(F.col("forecast_issued_at").isNotNull())
        predictions = model.transform(features).select(
            F.col("pickup_hour").cast("long").alias("hour_epoch"), "zone_id", "prediction"
        ).collect()
        with connection.transaction(), connection.cursor() as cursor:
            current = cursor.execute(
                "SELECT generation FROM public.simulation_clock WHERE singleton FOR SHARE"
            ).fetchone()
            if current != (generation,):
                continue
            cursor.executemany(INSERT_PREDICTION, [
                (datetime.fromtimestamp(row.hour_epoch, timezone.utc), row.zone_id, issued_at,
                 f"through-{cutoff}", row.prediction)
                for row in predictions
            ])
        print(f"Scored {len(valid_hours)} hours ({min(valid_hours).isoformat()} to "
              f"{max(valid_hours).isoformat()}) issued at {issued_at.isoformat()} "
              f"with through-{cutoff} for {len(zones)} zones", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-root", default="/models/pickup-regression")
    parser.add_argument("--poll-seconds", type=float, default=5)
    args = parser.parse_args()
    if not 0 < args.poll_seconds < float("inf"):
        parser.error("--poll-seconds must be positive and finite")

    spark = SparkSession.builder.appName("taxi-pickup-forecast-scorer").getOrCreate()
    spark.sparkContext.setLogLevel("WARN")
    spark.conf.set("spark.sql.session.timeZone", "UTC")
    try:
        with psycopg.connect(
            host=os.environ.get("POSTGRES_HOST", "localhost"),
            port=os.environ.get("POSTGRES_PORT", "5432"),
            dbname=os.environ.get("POSTGRES_DB", "taxi_demo"),
            user=os.environ["POSTGRES_USER"],
            password=os.environ["POSTGRES_PASSWORD"],
            connect_timeout=10,
            options="-c timezone=UTC",
            autocommit=True,
        ) as connection:
            score_hours(spark, connection, args.model_root, args.poll_seconds)
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
