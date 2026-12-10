"""Archive application Kafka records to partitioned Parquet in HDFS."""

import os

from pyspark.sql import SparkSession, functions as F


def main():
    spark = SparkSession.builder.appName("taxi-kafka-archive").getOrCreate()
    spark.conf.set("spark.sql.session.timeZone", "UTC")
    spark.sparkContext.setLogLevel("WARN")

    hdfs = os.environ["HDFS_URI"].rstrip("/")
    records = (
        spark.readStream.format("kafka")
        .option("kafka.bootstrap.servers", os.environ["KAFKA_BOOTSTRAP_SERVERS"])
        .option("subscribePattern", "^(?!__).+$")
        .option("startingOffsets", "earliest")
        .option("failOnDataLoss", "true")
        .option("includeHeaders", "true")
        .load()
    )
    archive = records.select(
        "topic", "partition", "offset", "key", "value", "headers",
        F.col("timestamp").alias("kafka_timestamp"), "timestampType",
        F.current_timestamp().alias("archived_at"),
    ).withColumn("ingest_date", F.to_date("archived_at"))

    try:
        (
            archive.writeStream.format("parquet")
            .outputMode("append")
            .option("path", f"{hdfs}/live_archive")
            .option("checkpointLocation", f"{hdfs}/checkpoints/live-archive")
            .partitionBy("topic", "ingest_date")
            .trigger(processingTime="1 minute")
            .start()
            .awaitTermination()
        )
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
