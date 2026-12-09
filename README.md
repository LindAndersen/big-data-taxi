## Upload af data til HDFS

Se [uploadguiden](docs/hdfs-upload/README.md) for:

- Adgang til clusteret og brug af K9s.
- Upload af taxi- og vejrdata.
- Historiske data fra 2009–2024 i `/historical`.
- Nye data fra 2025 og frem i `/raw`.
- Kontrol af uploads, genoptagelse og fejlfinding.

## Redeploy from the current checkout

From the repository root, with Docker Buildx, Helm 3.14 or newer, kubectl,
Python 3, and `shasum` available, run:

```sh
IMAGE_REPOSITORY_PREFIX=docker.io/YOUR_ACCOUNT ./deploy/redeploy.sh
```

Use a registry path you can push to and the cluster can pull from. Log in to
that registry before running the script. It builds Linux amd64 images from your
working tree, publishes them, and deploys their digests so cached tags cannot
hide code changes. The default target is context `bd-gr-02-context` and namespace
`bd-gr-02`. Override the context with `KUBE_CONTEXT` and the wait timeout with
`HELM_TIMEOUT` if needed.

The script upgrades the Helm release, preserving prior value overrides and
applying the new application images. It then uses kubectl to apply the
streaming deployment, daily weather schedule, and continuous taxi replay.
Those three workloads are managed separately from the Helm release. A replay update replaces
the immutable Job and reuses its existing progress PVC. Streaming resumes
from its HDFS checkpoint. The first scripted redeploy can restart existing
streaming and replay workloads to record their input checksums.

The target namespace must already exist, with the `taxi-replay` service
account and its permissions to exec into the HDFS NameNode. An enabled
training schedule needs its configured Spark service account and RBAC
(`bd-gr-02-sa` by default). Import the historical and replay data into HDFS
before relying on feature preparation or replay. Completed feature snapshots
are reused on redeploy. Set a new `sparkSql.outputPath` to build a fresh snapshot.

The Helm and kubectl steps are separate operations. If a later step fails,
earlier updates may already be live. The command can be run again after fixing
the error. Keep deploys to the same namespace sequential.

## Deploy using Helm

For chart-only changes, run:

```sh
helm upgrade --install taxi-platform deploy/helm/taxi-platform \
  --kube-context bd-gr-02-context --namespace bd-gr-02
```

## Deploy Spark SQL feature preparation
The existing `/processed/features` dataset already contains hourly pickup counts
and weather features. ML training reads that Parquet snapshot directly.

## Port Forward Frontend
```
kubectl -n bd-gr-02 port-forward svc/taxi-platform-frontend 8080:80
```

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

When you are ready to train periodically, repeat the upgrade with
`--set ml.training.suspend=false`. Align `ml.training.schedule` with the
upstream feature publishing schedule so training reads a completed snapshot.
The trainer checks for 168 new hours by default before publishing a model.
This CronJob covers training. Forecast scoring has its own input contract and
submission command in [the ML README](components/spark-ml/README.md).
