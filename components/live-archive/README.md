# Kafka archive

The archive Deployment subscribes to every Kafka application topic: today the Avro
topics `taxi-pickups` and `weather-observations`, and the older JSON topics
`taxi-events` and `weather-events`. It copies records to HDFS as Parquet on a
one-minute trigger. It keeps Kafka keys, values and headers in their original
binary format, alongside topic, partition, offset and timestamp metadata.

Output is under `/live_archive/topic=<topic>/ingest_date=<UTC date>/`.
Read Parquet from the archive root so Spark can discover partitions and use its
streaming file-sink metadata. The archive resumes from
`/checkpoints/live-archive`. Keep that checkpoint with the archive.

On its first run the consumer starts at the earliest retained offsets. Events
already removed by Kafka retention are unavailable. The stream fails if
previously available offsets are lost before it can read them. Monitor free
space on the HDFS DataNode because the archive accumulates raw events.

The [simulation Helm profile](../../deploy/simulation-values.yaml) enables
the archive. For other Helm profiles, set `liveArchive.enabled=true`.
The chart packages the script and rolls out the archive Deployment when it
changes. See the [deployment guide](../../deploy/simulation.md).

The Deployment needs the platform's Kafka and HDFS addresses and access to
Maven for the Spark Kafka connector. Its checkpoint is independent of the
taxi and weather consumer offsets.
