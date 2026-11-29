# Deploy using helm

```console
helm upgrade --install taxi-platform deploy/helm/taxi-platform

```
## Deploy ML training with Helm
Check the CronJob with `kubectl get cronjob taxi-platform-ml-train`.

When you are ready to train periodically, repeat the upgrade with
`--set ml.training.suspend=false`. Align `ml.training.schedule` with the
upstream feature publishing schedule so training reads a completed snapshot.
The trainer checks for 168 new hours by default before publishing a model.
This CronJob covers training. Forecast scoring has its own input contract and
submission command in [the ML README](components/spark-ml/README.md).

# HDFS
- To access/manage the hdfs cluster port forward on the namenode and access it via localhost

For your taxi project, writing Parquet directly to HDFS is enough if your Spark SQL job produces the data and your ML job is the main consumer. Hive becomes useful when several jobs, teammates, or SQL tools need to discover and query the same datasets by name.
