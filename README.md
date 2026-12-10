## Upload af data til HDFS

Se [uploadguiden](docs/hdfs-upload/README.md) for:

- Adgang til clusteret og brug af K9s.
- Upload af taxi- og vejrdata.
- Historiske data fra 2009–2024 i `/historical`.
- Nye data fra 2025 og frem i `/raw`.
- Kontrol af uploads, genoptagelse og fejlfinding.

## Deploy using helm

```console
helm upgrade --install taxi-platform deploy/helm/taxi-platform
```

See the [simulation deployment guide](deploy/simulation.md) for the shared
clock, archive and taxi replay, and automatic predictions.

## Deploy Spark SQL feature preparation
The existing `/processed/features` dataset already contains hourly pickup counts
and weather features. ML training reads that Parquet snapshot directly.

## Run the dashboard

See the [frontend README](components/frontend/README.md) for local startup and
port-forwarding the deployed frontend. See the [backend README](components/backend/README.md)
for the local API and development-data seeding.

# HDFS
- To access/manage the hdfs cluster port forward on the namenode and access it via localhost

For your taxi project, writing Parquet directly to HDFS is enough if your Spark SQL job produces the data and your ML job is the main consumer. Hive becomes useful when several jobs, teammates, or SQL tools need to discover and query the same datasets by name.

## Port forward HDFS
```
kubectl -n bd-gr-02 port-forward pod/taxi-platform-namenode-0 9870:9870 
```

The chart runs `taxi-platform-build-features` after the backing services are
bootstrapped on install or upgrade. It uses the image in `sparkSql.image` and
builds `/processed/features` from the historical HDFS inputs. If that output
already has a `_SUCCESS` marker, the job exits successfully without rebuilding.
The trainer follows `sparkSql.outputPath` by default. Set
`ml.training.featuresPath` to train from a different completed snapshot.

See the [Spark SQL README](components/spark-sql/README.md#publish-and-deploy-with-helm)
for the image build command. Check the hook job with
`kubectl -n bd-gr-02 logs job/taxi-platform-build-features`.

## Deploy ML training with Helm
Check the CronJob with `kubectl get cronjob taxi-platform-ml-train`.

Training checks the configured HDFS feature snapshot hourly by default.
Publish new completed features to `/processed/features` (or the configured
feature path) for the trainer to pick them up. The trainer checks for 168 new
hours by default before publishing a model trained on the full snapshot.
Set `ml.training.suspend=true` to pause scheduled training.
This CronJob covers training. Forecast scoring has its own input contract and
submission command in [the ML README](components/spark-ml/README.md).
