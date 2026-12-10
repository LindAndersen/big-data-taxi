"""Publish finalized historical pickup counts from an HDFS feature snapshot."""

import argparse

from pyspark.sql import SparkSession, functions as F

from features import NEW_YORK, append_postgres, ny_clock_to_instant, postgres_connect, postgres_connection


def publish(spark, args):
    features = spark.read.parquet(args.features)
    url, props = postgres_connection()
    connection = postgres_connect(spark, url, props)
    try:
        statement = connection.createStatement()
        lock = statement.executeQuery("SELECT pg_try_advisory_lock(147801, 1)")
        if not lock.next() or not lock.getBoolean(1):
            raise RuntimeError("Historical demand publication is already running")
        lock.close()
        statement.execute("""
            CREATE UNLOGGED TABLE IF NOT EXISTS historical_demand_staging
            (LIKE public.hourly_demand INCLUDING DEFAULTS)
        """)
        statement.execute("""
            CREATE TABLE IF NOT EXISTS historical_demand_publication (
                snapshot text NOT NULL, year integer NOT NULL,
                PRIMARY KEY (snapshot, year)
            )
        """)
        exists = connection.prepareStatement(
            "SELECT 1 FROM historical_demand_publication WHERE snapshot = ? AND year = ?"
        )
        mark = connection.prepareStatement(
            "INSERT INTO historical_demand_publication (snapshot, year) VALUES (?, ?)"
        )
        for year in range(args.start_year, args.end_year + 1):
            exists.setString(1, args.features)
            exists.setInt(2, year)
            result = exists.executeQuery()
            published = result.next()
            result.close()
            if published:
                print(f"Historical demand already published for {year}", flush=True)
                continue
            statement.execute("TRUNCATE historical_demand_staging")
            rows = (
                features.where(F.col("year") == year)
                .withColumn("hour_utc", ny_clock_to_instant("pickup_hour"))
                # Spring-forward has no 02:00 local hour. Avoid colliding with 03:00.
                .where(F.from_utc_timestamp("hour_utc", NEW_YORK)
                       == F.col("pickup_hour").cast("timestamp"))
                .select(F.col("hour_utc").alias("pickup_hour"), "zone_id", "trip_count",
                        F.lit(True).alias("is_final"))
            )
            append_postgres(rows, "historical_demand_staging", url, props)
            connection.setAutoCommit(False)
            try:
                inserted = statement.executeUpdate("""
                    INSERT INTO public.hourly_demand AS demand
                        (pickup_hour, zone_id, trip_count, is_final)
                    SELECT pickup_hour, zone_id, trip_count, is_final
                    FROM historical_demand_staging
                    WHERE pickup_hour < TIMESTAMPTZ '2025-01-01 05:00:00+00'
                    ON CONFLICT (pickup_hour, zone_id) DO UPDATE
                    SET trip_count = EXCLUDED.trip_count, is_final = true
                """)
                if inserted == 0:
                    raise ValueError(f"No historical demand loaded for {year}")
                mark.setString(1, args.features)
                mark.setInt(2, year)
                mark.executeUpdate()
                statement.execute("TRUNCATE historical_demand_staging")
                connection.commit()
                print(f"Published {inserted} finalized zone-hours for {year}", flush=True)
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.setAutoCommit(True)
    finally:
        connection.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", required=True)
    parser.add_argument("--start-year", required=True, type=int)
    parser.add_argument("--end-year", required=True, type=int)
    args = parser.parse_args()
    if not args.start_year <= args.end_year < 2025:
        parser.error("Expected start-year <= end-year < 2025")
    spark = SparkSession.builder.appName("publish-historical-demand").getOrCreate()
    spark.sparkContext.setLogLevel("WARN")
    spark.conf.set("spark.sql.session.timeZone", "UTC")
    try:
        publish(spark, args)
    finally:
        spark.stop()
