"""Score each ready PostgreSQL forecast revision across all Manhattan zones."""

import argparse
import os
import time
from datetime import datetime, timedelta, timezone

import psycopg
from pyspark.ml import PipelineModel
from pyspark.sql import SparkSession

from predict_pickups import forecast_features, published_models


READY_FORECAST = """
SELECT forecast.valid_hour, forecast.issued_at, forecast.temperature,
       forecast.precipitation, forecast.humidity, forecast.wind_speed, clock.generation
FROM public.ml_ready_weather_forecasts AS forecast
CROSS JOIN public.simulation_clock AS clock
WHERE forecast.issued_at >= %s
  AND clock.singleton
  AND forecast.issued_at <= LEAST(forecast.valid_hour, CURRENT_TIMESTAMP)
  AND EXISTS (
    SELECT 1 FROM public.taxi_zones AS zone
    WHERE NOT EXISTS (
      SELECT 1 FROM public.demand_predictions AS prediction
      WHERE prediction.pickup_hour = forecast.valid_hour
        AND prediction.zone_id = zone.zone_id
        AND prediction.prediction_as_of = forecast.issued_at
    )
  )
ORDER BY forecast.issued_at, forecast.valid_hour
LIMIT 1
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


def score_hours(spark, connection, model_root, poll_seconds):
    loaded_path = None
    model = None
    while True:
        versions = published_models(spark, model_root)
        if not versions:
            time.sleep(poll_seconds)
            continue

        oldest_cutoff = datetime.fromtimestamp(versions[0][0], timezone.utc)
        forecast = connection.execute(READY_FORECAST, (oldest_cutoff,)).fetchone()
        if forecast is None:
            time.sleep(poll_seconds)
            continue

        valid_hour, issued_at, *weather, generation = forecast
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
        features = forecast_features(
            spark, spark.createDataFrame([(valid_hour, issued_at, *weather)], FORECAST_SCHEMA), zones,
            valid_hour, valid_hour + timedelta(hours=1), issued_at, "America/New_York",
        )
        predictions = model.transform(features).select("zone_id", "prediction").collect()
        with connection.transaction(), connection.cursor() as cursor:
            current = cursor.execute(
                "SELECT generation FROM public.simulation_clock WHERE singleton FOR SHARE"
            ).fetchone()
            if current != (generation,):
                continue
            cursor.executemany(INSERT_PREDICTION, [
                (valid_hour, row.zone_id, issued_at, f"through-{cutoff}", row.prediction)
                for row in predictions
            ])
        print(f"Scored {valid_hour.isoformat()} issued at {issued_at.isoformat()} "
              f"with through-{cutoff} for {len(predictions)} zones", flush=True)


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
