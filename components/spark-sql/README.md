# Spark SQL

Batch job that builds the training feature table for the MLlib component.

**In:**  `/historical/taxi` (monthly Yellow Taxi parquet), `/historical/weather` (NOAA LCD CSV per year),
`/historical/reference/taxi_zone_lookup.csv`
**Out:** `/processed/features` (parquet, partitioned by `year`)

One row per Manhattan zone per hour. Hours with no trips are included with `trip_count = 0`.

| Column | Type | Meaning |
|---|---|---|
| `zone_id` | int | Pickup zone (69 Manhattan zones) |
| `pickup_hour` | timestamp_ntz | Hour the trips started in (plain local clock time, no time zone, so it reads the same in any session) |
| `year`, `month` | int | Calendar fields (`year` is also the partition folder) |
| `weekday` | int | 1 = Sunday ... 7 = Saturday |
| `hour_of_day` | int | 0-23 |
| `trip_count` | long | **Label:** pickups in that zone and hour |
| `temperature` | double | Degrees C |
| `precipitation` | double | Trace ("T") counted as 0.0 |
| `humidity` | double | Relative humidity, % |
| `wind_speed` | double | As reported by NOAA LCD |

Notes
- Default range is 2017-2024. Zone IDs (`PULocationID`) do not exist in the 2009 to mid-2016 files, which only have pickup coordinates.
- Only hourly `FM-15` weather reports are used; missing hours are filled with the last known reading.
- Each taxi month is read and aggregated on its own, so schema differences between years do not matter.
- 2025 is kept out of `/historical`; it is the data replayed by the streaming part.

## Run locally (small sample)

```console
python3 -m venv .venv && source .venv/bin/activate   # fish: activate.fish
pip install -r requirements.txt                      # needs Java 17+
python build_features.py --start-year 2023 --end-year 2023
```

Defaults read from `data/` and write to `out/features` (both git-ignored). Needs one taxi parquet,
the matching weather CSV and `taxi_zone_lookup.csv` in `data/`.

## Run in the cluster

The cluster is remote, so no image is built. The Job runs the script in the public `apache/spark`
image and mounts `build_features.py` from a ConfigMap (re-create it whenever the script changes):

```console
kubectl -n bd-gr-02 create configmap build-features-script \
    --from-file=build_features.py=build_features.py --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f build-features-job.yaml
kubectl -n bd-gr-02 logs -f job/build-features
kubectl -n bd-gr-02 delete job build-features     # before re-running
```

`build-features-job.yaml` is set up as a 2023-only test run into `/processed/features_test`.
Edit the arguments for the full run. The job runs Spark in local mode inside one pod, so it needs no
extra RBAC (`spark.rbac.create=false`). `--out` is written with overwrite mode.

The `Dockerfile` is an alternative for when an image registry is available.
