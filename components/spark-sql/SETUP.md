# Spark SQL batch job: full setup guide

This guide describes the standalone ConfigMap-based job. For the Docker Hub
image and automatic Helm deployment, see [Publish and deploy with Helm](README.md#publish-and-deploy-with-helm).

This guide explains what the files in `components/spark-sql/` do, how the job talks to HDFS, and gives a
command-by-command runbook for connecting to the cluster and running it. Commands are written for the
**fish** shell on macOS (they also work in bash unless noted).

---

## 1. The big picture

The job is the "Spark SQL batch job" box of the system diagram. It turns raw historical data into the
training table for the MLlib job:

```
 HDFS /historical/taxi        (monthly Yellow Taxi parquet, 2009-2024)
 HDFS /historical/weather     (one NOAA LCD csv per year)             -->  build_features.py  -->  HDFS /processed/features
 HDFS /historical/reference   (taxi_zone_lookup.csv)                      (Spark SQL, one pod)       (one row per zone per hour)
```

- It is a **batch job**: it runs once, reads a fixed set of files, writes its output and exits.
- It does **not** talk to Kafka or PostgreSQL. Only HDFS.
- Spark runs in **local mode** inside a single Kubernetes pod (no executor pods, so no extra RBAC, which
  matches `--set spark.rbac.create=false` in the Helm deploy).
- Output goes to `/processed/...`, which the MLlib job reads next. 2025 data is deliberately not in
  `/historical`; it is the data replayed by the streaming part.

---

## 2. What lives where in the cluster

Everything is in the Kubernetes namespace **`bd-gr-02`**, context **`bd-gr-02-context`** (a remote cluster
hosted by the school, reached over the school VPN). It is deployed from `deploy/helm/taxi-platform`.

| Pod | Service (DNS name, port) | Purpose |
|---|---|---|
| `taxi-platform-namenode-0` | `taxi-platform-namenode:8020` | HDFS NameNode: knows which files exist and where their blocks are |
| `taxi-platform-datanode-0` | `taxi-platform-datanode:9866` | HDFS DataNode: stores and serves the actual file contents |
| `taxi-platform-kafka-0` | `taxi-platform-kafka:9092` | Kafka (not used by this job) |
| `taxi-platform-postgresql-0` | `taxi-platform-postgresql:5432` | PostgreSQL (not used by this job) |
| `taxi-import` | - | Old one-off import pod, stuck in `ContainerStatusUnknown`. Ignore |

All four services are headless (`ClusterIP: None`): the names resolve directly to the pod, and only work
**inside** the cluster.

HDFS folders (created by the Helm bootstrap job; paths come from `values.yaml`):

- `/historical/taxi/yellow_tripdata_YYYY-MM.parquet` (2009-2024)
- `/historical/weather/LCD_USW00094728_YYYY.csv` (2009-2023+)
- `/historical/reference/taxi_zone_lookup.csv`
- `/processed` (our output), `/models` (MLlib output), `/raw` (not used by this job)

**Two different disks on the node (important when debugging):**

- `/data` (about 6.8 TB, mostly free): HDFS data lives here.
- `/` root disk (about 196 GB): container images, container temp files and logs. This disk was at 98%
  (about 1 GiB free) when pods were evicted. See section 8.

---

## 3. The files we added (`components/spark-sql/`)

### `build_features.py` (the job)

A PySpark script. Everything it does, in order:

1. **`parse_args()`** reads command-line arguments: `--taxi-dir`, `--weather-dir`, `--zones`, `--out`,
   `--start-year` (default 2017), `--end-year` (default 2024), `--driver-memory` (default 4g), `--cores` (default 4) and
   `--strict`. The defaults point at a local `data/` folder, so it runs on a laptop with no arguments.
   In the cluster the paths are `hdfs://...` URLs.
2. **Creates the Spark session** in local mode (`local[4]`: 4 parallel tasks, see section 8), 16 shuffle partitions, and
   `spark.sql.session.timeZone = UTC` so that timestamps are treated as plain clock time with no daylight
   saving shifts.
3. **`load_manhattan_zones()`** reads `taxi_zone_lookup.csv` and keeps the `LocationID`s whose `Borough` is
   `Manhattan` (69 zones).
4. **`load_weather()`** reads one NOAA csv per year and, for each:
   - keeps only `REPORT_TYPE = 'FM-15'` (the regular hourly report; drops daily/monthly summaries and extra
     special reports),
   - parses `DATE` and truncates it to the hour,
   - converts `HourlyPrecipitation` `T` (trace) to `0.0`, and strips stray letters from the numeric columns,
   - keeps temperature, precipitation, humidity and wind speed,
   - merges all years and averages any hour that has two readings, giving **one row per hour**.
5. **`taxi_counts()`** reads each monthly parquet file **separately**, keeps `PULocationID` and the pickup
   time, drops trips whose timestamp falls outside that file's month, keeps only Manhattan zones, and counts
   pickups per zone per hour. Reading file by file means column-type differences between years cannot break
   the read.
6. **`hourly_spine()`** builds a list of every hour from 1 Jan of the start year to 31 Dec of the end year.
7. **`fill_weather_gaps()`** joins the weather onto that full list of hours and carries the last known
   reading forward over missing hours.
8. **Builds the feature table:** every Manhattan zone x every hour (a cross join), left-joined with the trip
   counts (missing counts become **0**) and with the weather. `pickup_hour` is cast to `timestamp_ntz`
   (a timestamp without a time zone). Hours before the first weather reading are dropped.
9. **Writes** `features.write.mode("overwrite").partitionBy("year").parquet(--out)`.
   **Overwrite deletes whatever is already in `--out`.**
10. **Sanity checks:** reads the output back and prints the row count, rows and trips per year, a NULL check
    for the weather columns, and a warning listing any missing months/years.
    With `--strict` the job fails before writing if any taxi month or weather year is missing; without it,
    missing months are written as 0 trips.

### `build-features-job.yaml` (the Kubernetes Job)

A one-off Job in namespace `bd-gr-02`. Field by field:

- `backoffLimit: 0`, `restartPolicy: Never`: run once, never retry.
- `image: apache/spark:4.0.0-python3`: the public Spark image. Nothing is built or pushed, because the
  cluster is remote and cannot see images built on a laptop.
- `command`: `/opt/spark/bin/spark-submit --master local[4] --driver-memory 4g /app/build_features.py`.
- `env HOME=/tmp`: the image's user has no writable home directory, and Spark wants one.
- `envFrom: configMap taxi-platform-pipeline-config`: loads the settings created by the Helm chart as
  environment variables: `HDFS_URI` (`hdfs://taxi-platform-namenode:8020`),
  `HDFS_HISTORICAL_TAXI_PATH` (`/historical/taxi`), `HDFS_HISTORICAL_WEATHER_PATH` (`/historical/weather`),
  `HDFS_PROCESSED_PATH` (`/processed`) and more.
- `args`: the script arguments. Kubernetes expands `$(VAR)` from those environment variables, so
  `--taxi-dir=$(HDFS_URI)$(HDFS_HISTORICAL_TAXI_PATH)` becomes
  `--taxi-dir=hdfs://taxi-platform-namenode:8020/historical/taxi`. The zone file path is written out
  (`/historical/reference/taxi_zone_lookup.csv`) because it is not in the ConfigMap.
- **As committed it is the full run:** `--start-year=2017 --end-year=2024 --strict`, output to
  `$(HDFS_PROCESSED_PATH)/features`. For a quick test use 2023/2023 and `.../features_test`.
- `volumeMounts` / `volumes`: mounts the ConfigMap `build-features-script` at `/app`, so
  `/app/build_features.py` is our script.
- `resources`: memory request = limit = 6Gi (the job's JVM gets 4g, the rest is headroom), ephemeral-storage
  request 1Gi / limit 3Gi (if the pod overuses temp disk, only it is evicted).

### The `build-features-script` ConfigMap (created by command, not a file)

`kubectl create configmap build-features-script --from-file=build_features.py=build_features.py` copies the
script into the cluster so the pod can mount it. **There is only one copy of the code: re-create/update the
ConfigMap whenever `build_features.py` changes**, or the cluster keeps running the old version.

### `Dockerfile` and `requirements.txt` (plan B, not used right now)

The Dockerfile builds an image from `python:3.12-slim` + Java 17 + `pyspark==4.0.5` (from
`requirements.txt`) with the script baked in. It is the alternative if an image registry becomes available.
`requirements.txt` is also what you `pip install -r` for a local run.

### `.gitignore` and `README.md`

`.gitignore` keeps `data/`, `out/` and `.venv/` (local sample data, local output, the Python venv) out of
Git. `README.md` is the short version of this guide, with the output column table.

---

## 4. How the job communicates with HDFS

There is no custom transfer code. The script only uses `hdfs://` paths, and Spark's built-in Hadoop client
(shipped inside the Spark image) does the rest:

1. **The path.** `hdfs://taxi-platform-namenode:8020/historical/taxi/yellow_tripdata_2023-01.parquet` tells
   the client which HDFS to use.
2. **Ask the NameNode (port 8020).** The pod resolves `taxi-platform-namenode` through cluster DNS and asks
   the NameNode over RPC: does this file exist, how big is it, and which DataNode holds its blocks?
3. **Read from the DataNode (port 9866).** The NameNode answers with the DataNode's address
   (`taxi-platform-datanode-0.taxi-platform-datanode.bd-gr-02.svc.cluster.local`). The client connects to it
   directly and streams the data. **File contents never pass through the NameNode.**
4. **Writing** works the other way: the client asks the NameNode to create the output file, then streams the
   blocks to the DataNode. Spark writes `part-....snappy.parquet` files and finally a `_SUCCESS` marker
   file. If `_SUCCESS` exists, the write finished completely.
5. **No authentication.** The chart sets `dfs.permissions.enabled=false`, so any client can read and write.
   Files written by our job show owner `spark`.
6. **Replication:** the cluster is configured for replication 1 (one DataNode), but the Spark client asks for
   3 copies by default, so listings show replication 3. It is harmless (no extra disk is used).

**Why this only works inside the cluster:** both service names and the DataNode's address exist only in the
cluster's DNS. That is why `build_features.py` can read HDFS from a pod, but a Spark run on your Mac cannot,
and why downloading a file through the NameNode web page fails (the browser is redirected to the DataNode's
internal name). To get HDFS data to your Mac, stream it with `kubectl exec ... hdfs dfs -cat` (section 5, step 9).

---

## 5. Runbook: connect to the cluster and run the job

### Prerequisites
- Connected to the **school VPN**.
- `kubectl` installed and configured with the context `bd-gr-02-context`.
- The repo cloned at `~/Documents/GitHub/BigDataTaxi/big-data-taxi` (adjust the path to yours).
- The platform deployed (`helm upgrade --install taxi-platform deploy/helm/taxi-platform --set spark.rbac.create=false`)
  and the historical data present in HDFS (loaded earlier by the `taxi-import` pod).

### 1. Check you are connected to the right cluster
```fish
kubectl config current-context
kubectl -n bd-gr-02 get pods
kubectl -n bd-gr-02 get svc
```
Expect `bd-gr-02-context`; the pods `taxi-platform-datanode-0`, `-kafka-0`, `-namenode-0`, `-postgresql-0` all
`Running` (an old `taxi-import` in `ContainerStatusUnknown` is normal); and four services.

### 2. Look inside HDFS
```fish
set HDFS /opt/hadoop/bin/hdfs dfs -fs hdfs://taxi-platform-namenode:8020
kubectl -n bd-gr-02 exec taxi-platform-namenode-0 -- $HDFS -ls /
kubectl -n bd-gr-02 exec taxi-platform-namenode-0 -- $HDFS -ls /historical/taxi | head
kubectl -n bd-gr-02 exec taxi-platform-namenode-0 -- $HDFS -du -h /
```
For a visual browser (leave this terminal running):
```fish
kubectl -n bd-gr-02 port-forward pod/taxi-platform-namenode-0 9870:9870
```
then open http://localhost:9870 and use **Utilities, Browse the file system**. Browsing and file sizes work;
downloading files from the browser does not (see section 4).

### 3. Check the node has disk space (see section 8)
```fish
kubectl -n bd-gr-02 exec taxi-platform-datanode-0 -- df -h /data /
```
If `/` (the overlay line) has less than about 1 GiB available, pods will be evicted. Wait or ask staff.

### 4. Get the code
```fish
cd ~/Documents/GitHub/BigDataTaxi/big-data-taxi
git checkout SparkSQL
cd components/spark-sql
```

### 5. Put the script into the cluster (ConfigMap)
First time:
```fish
kubectl -n bd-gr-02 create configmap build-features-script --from-file=build_features.py=build_features.py
```
Every later time (updates it after you change the script):
```fish
kubectl -n bd-gr-02 create configmap build-features-script \
    --from-file=build_features.py=build_features.py --dry-run=client -o yaml | kubectl apply -f -
```

### 6. Remove any previous run (Jobs cannot be re-applied while the old one exists)
```fish
kubectl -n bd-gr-02 delete job build-features --ignore-not-found
```

### 7. Start the job
```fish
kubectl apply -f build-features-job.yaml
```

### 8. Watch it
```fish
kubectl -n bd-gr-02 get pods
```
Statuses: `Pending` (waiting to be placed) -> `ContainerCreating` (pulling the 770 MB image) -> `Running` ->
**`Completed`** (success; 2023 takes about a minute). To refresh automatically:
```fish
while true; kubectl -n bd-gr-02 get pods; sleep 3; end
```
(`Ctrl-C` stops it.) If it fails, the reason is usually in:
```fish
kubectl -n bd-gr-02 describe pod -l job-name=build-features | tail -30
kubectl -n bd-gr-02 get events --sort-by=.lastTimestamp | tail -15
```
Logs would normally be `kubectl -n bd-gr-02 logs job/build-features`, but on this cluster they are often
unavailable ("unable to retrieve container logs"). Judge success by the pod status and the output files.

### 9. Check the output
List the files (look for `_SUCCESS` and `year=...` folders with recent timestamps):
```fish
kubectl -n bd-gr-02 exec taxi-platform-namenode-0 -- $HDFS -ls -R /processed/features_test | head
kubectl -n bd-gr-02 exec taxi-platform-namenode-0 -- $HDFS -du -h /processed/features_test
```
To inspect the **contents**, copy the output to your Mac and read it with local PySpark (venv active):
```fish
cd ~/Documents/spark-sql
mkdir -p check/year=2023
set NN taxi-platform-namenode-0
for f in (kubectl -n bd-gr-02 exec $NN -- $HDFS -ls /processed/features_test/year=2023 | grep -o '/processed/[^ ]*parquet')
    kubectl -n bd-gr-02 exec $NN -- $HDFS -cat $f > check/year=2023/(basename $f)
end
python -c "
from pyspark.sql import SparkSession
s = SparkSession.builder.master('local[*]').getOrCreate()
s.sparkContext.setLogLevel('ERROR')
df = s.read.parquet('check')
print('rows:', df.count(), ' zones:', df.select('zone_id').distinct().count())
df.groupBy('year').sum('trip_count').show()
df.orderBy('pickup_hour', 'zone_id').show(5)
df.summary('min', 'max').show()
s.stop()
"
```
For the 2023 test expect **604,440 rows** (69 zones x 8,760 hours), 69 zones, about 33.8 million trips, and
the first row at `2023-01-01 00:00:00` with `hour_of_day` 0.

### 10. Full run (2017-2024)
`build-features-job.yaml` is set to the full run by default (`--start-year=2017 --end-year=2024`,
`--out=.../processed/features`). Run steps 3 and 5-9 (check the node disk first) and look for
`Completed` after about 2 minutes. The log (when readable) ends with a summary; extract it with:
```fish
kubectl -n bd-gr-02 logs job/build-features > ~/Documents/spark-sql/full-run.log
grep -n "rows written" ~/Documents/spark-sql/full-run.log
grep -E "^(\||\+)" ~/Documents/spark-sql/full-run.log
```
Expected: `rows written: 4838832` (69 zones x 70,128 hours) and one row per year. The old test folder (pre-fix
output) can be removed once `features` is verified (permanent delete):
```fish
kubectl -n bd-gr-02 exec taxi-platform-namenode-0 -- $HDFS -rm -r /processed/features_test
```

### 11. Clean up
```fish
kubectl -n bd-gr-02 delete job build-features
```

### Optional: run locally on a small sample (no cluster)
```fish
cd ~/Documents/spark-sql          # any folder with data/ inside
source .venv/bin/activate.fish
python ~/Documents/GitHub/BigDataTaxi/big-data-taxi/components/spark-sql/build_features.py --start-year 2023 --end-year 2023
```
Needs Java 17 (`brew install openjdk@17`, then `fish_add_path /opt/homebrew/opt/openjdk@17/bin` and
`set -Ux JAVA_HOME /opt/homebrew/opt/openjdk@17`), `pip install pyspark==4.0.5`, and in `data/`: one taxi
parquet (`yellow_tripdata_2023-01.parquet`), `LCD_USW00094728_2023.csv` and `taxi_zone_lookup.csv` (pull
them with `kubectl exec ... hdfs dfs -cat <path> > data/<file>`). It writes to `out/features`.
With only January present you get a warning about 11 missing months, and those months are all zeros.

---

## 6. Output table

One row per Manhattan zone per hour, parquet in `/processed/features[_test]/year=YYYY/`.

| Column | Type | Meaning |
|---|---|---|
| `zone_id` | int | Pickup zone (69 Manhattan zones) |
| `pickup_hour` | timestamp_ntz | Hour the trips started in (plain clock time, no time zone) |
| `year` (partition), `month` | int | Calendar fields |
| `weekday` | int | 1 = Sunday ... 7 = Saturday |
| `hour_of_day` | int | 0-23 |
| `trip_count` | long | **Label:** pickups in that zone and hour (0 if none) |
| `temperature` | double | Degrees C |
| `precipitation` | double | Trace ("T") = 0.0 |
| `humidity` | double | Relative humidity, % |
| `wind_speed` | double | As reported by NOAA LCD (probably m/s, unconfirmed) |

---

## 7. Design decisions

- **Training range 2017-2024.** Before mid-2016 the taxi files only have pickup coordinates
  (`Start_Lon`, `Start_Lat`), no `PULocationID`, so zone counts cannot be built. (Checked on the 2009-01 file.)
  The exact month the zone IDs begin was not verified.
- **Zero-fill.** Zone-hours without trips are included as 0, because a regression needs to learn that quiet
  hours are quiet.
- **Weather:** hourly `FM-15` reports only; `T` = 0.0; gaps filled with the last known reading.
- **Plain clock time.** Taxi and weather times are treated as local clock time in UTC-labelled session, and
  `pickup_hour` is written as `timestamp_ntz`, so it reads the same in every session.
- **Local mode, no image build.** Public Spark image + script in a ConfigMap, because the cluster is remote.

---

## 8. Known issues and gotchas

- **Node disk pressure.** The cluster has one node (`leftover`). Its root disk was 98% full (196 GB, about
  1 GiB free); Kubernetes evicts pods below 1 GiB free (`Evicted: The node was low on resource:
  ephemeral-storage`) and temporarily taints the node so new pods stay `Pending`. Our namespace uses about
  10 MB of that disk; the HDFS data is on the separate `/data` disk (5 TB free), so deleting HDFS files does
  **not** help. Only course staff can clean or enlarge the root disk. The full run succeeded when the node had about 5.9 GB free;
  check `df -h /` first.
- **Logs are sometimes unavailable** (`unable to retrieve container logs`), mostly when the pod was evicted or
  was too short-lived. They worked for pods that ran to `Completed`/`Error`. If they fail, check the output files (step 9).
- **Out of memory with `local[*]`.** The node reports 256 CPU cores, so `local[*]` ran up to 256 parallel tasks in a
  4 GB heap and died with `java.lang.OutOfMemoryError: Java heap space` after about 30 seconds on the full run. Parallelism
  is now capped at 4 (`--cores`, and `--master local[4]` in the Job). Keep it capped.
- **`/processed/features_test` holds old output** from before the `timestamp_ntz` fix (`pickup_hour` is a plain
  timestamp there and displays one hour late in a Copenhagen-time session). Use `/processed/features` instead.
- **`mode("overwrite")`** deletes the output folder when the job starts.
- **Weather gaps** are forward-filled; a long gap (e.g. a whole missing year) would repeat one reading.
  With `--strict` a missing year makes the job fail instead.
- **Units** of precipitation and wind speed are not confirmed against NOAA documentation.
- **`ContainerStatusUnknown`** on a pod means Kubernetes lost track of the container (here: node problems).
- **Do not run `kubectl apply` without checking the namespace**: the shared cluster is used by other groups.

---

## 9. Status and what is left

**Done.** The full 2017-2024 run completed in the cluster (about 2 minutes) and wrote `/processed/features`.
Read back from HDFS (all 96 taxi months and 8 weather years found, no NULL weather values):

| year | rows | trips |
|---|---|---|
| 2017 | 604,440 | 103,079,423 |
| 2018 | 604,440 | 93,162,565 |
| 2019 | 604,440 | 76,602,692 |
| 2020 | 606,096 | 22,462,118 |
| 2021 | 604,440 | 27,925,962 |
| 2022 | 604,440 | 35,280,586 |
| 2023 | 604,440 | 33,805,678 |
| 2024 | 606,096 | 36,401,708 |

Total 4,838,832 rows. Note the level shift: pre-2020 demand is about 3x the 2021-2024 level (ride-hailing, then COVID),
so a model trained on all years mixes two regimes. Options for the group: use `year` as a feature, train on
2021-2024 only, or exclude 2020.

**Left:**
- Agree the feature columns and training range with the MLlib teammate, and tell them the table is ready.
- Confirm units of precipitation and wind speed against NOAA documentation, and the month zone IDs begin in the
  taxi files (we only know 2009 has none and 2017 has them).
- **Continuous retraining (not implemented):** the job rebuilds everything from fixed file names. To add new live
  data it needs to know where the Kafka sink writes (`/raw/...` or `/historical`) and in what format, an
  incremental mode (e.g. `--since`, dynamic partition overwrite by month), and a trigger (a Kubernetes CronJob).
  Open question for the group.
- Node root disk was at 97-98% (staff to clean/enlarge); report to course staff.
