# Deploy the shared simulation

This rollout targets the existing `taxi-platform` release in `bd-gr-02`.
The shared clock starts paused. Taxi and archive replay use the backend clock.
The scorer works from each forecast revision committed to PostgreSQL.

## Prepare inputs

From the repository root, confirm these prerequisites before enabling replay.

- Keep the initialized `taxi_demo` database, including `taxi_zones`, and the
  existing `taxi-replay` service account with permission to exec in the NameNode.
- Put the Central Park forecast archive in HDFS at
  `/raw/weather/forecast_archive.jsonl`, or set `FORECAST_ARCHIVE_PATH` in the
  [archive Job](../components/weather-forecast/archive-replay.yaml). Use
  [forecast JSON Lines](../components/weather-forecast/README.md#replay-archived-forecasts-on-the-simulation-clock)
  ordered by original issue time, with coverage for the simulated dates.
- For an existing replay, note its saved pickup time. A newly installed clock
  starts at 00:00 New York time on January 1, 2025. The preserved taxi checkpoint
  determines which trip is next, so a clock behind it must advance to that time
  before new taxi events appear. Keep all existing checkpoints when resuming.

## Roll out services and training

```bash
kube=(kubectl --context bd-gr-02-context -n bd-gr-02)
for migration in forecast_schema simulation_clock taxi_stream notifications; do
  "${kube[@]}" exec -i taxi-platform-postgresql-0 -- \
    psql -X -U taxi -d taxi_demo -v ON_ERROR_STOP=1 -f - \
    < "database/$migration.sql"
done

helm upgrade --install taxi-platform deploy/helm/taxi-platform \
  --kube-context bd-gr-02-context --namespace bd-gr-02 \
  --reset-then-reuse-values --wait --timeout 20m -f deploy/simulation-values.yaml

"${kube[@]}" apply -f components/live-streaming/live-streaming-deployment.yaml
"${kube[@]}" rollout status deployment/live-streaming
```

The simulation values enable the scorer, hourly training, and the
[Parquet Kafka archive](../components/live-archive/README.md). For NOAA
replay and the real-calendar forecast window, use the separate
[live-weather overlay](../components/live-archive/weather-cutover.md).

The feature hook builds `/processed/features-metric` using the current weather units.
Training publishes to `/models/pickup-regression-metric`, which is also the
scorer's model root. The scorer waits for the first model. Verify the scheduled
training Job publishes a `through-*` directory before testing prediction. New
completed data for this profile must be published to `/processed/features-metric`.
The optional PostgreSQL-to-HDFS feature-preparation job uses the same path and
starts suspended. Verify coverage before enabling it, since it can fill missing
pickup rows with zero across the requested time range.

### Backfill model for the first simulated week

Regular models are trained through 2025-01-01, so they cannot score the archived
forecasts issued during the week before (up to 7 days ahead of January 1). Train
one extra model only on hours before the earliest archived issue time, so those
forecasts are scored without lookahead. Run it once; it stays in the model root.

```bash
"${kube[@]}" get cronjob taxi-platform-ml-train -o json | python3 -c '
import json, sys
spec = json.load(sys.stdin)["spec"]["jobTemplate"]["spec"]
c = spec["template"]["spec"]["containers"][0]
old, new = c["image"], "frederiklindandersen/taxi-ml:0.2.3"
c["image"] = new
c["args"] = [a.replace(old, new) for a in c["args"]] + ["--through", "2024-12-25T00:00:00-05:00"]
print(json.dumps({"apiVersion": "batch/v1", "kind": "Job",
                  "metadata": {"name": "taxi-ml-train-backfill-20241225"}, "spec": spec}))
' | "${kube[@]}" apply -f -
```

It publishes `through-1735102800` next to the regular models. The scorer picks it
up automatically and uses it only for forecasts issued before the next cutoff.

## Start the producers

For archive-only replay, pause the real-calendar forecast CronJob if it exists.
Replace the existing taxi Job after checking its name and checkpoint. The Job
template is immutable, and its PVC is reused.

```bash
"${kube[@]}" patch cronjob central-park-forecast --type=merge -p '{"spec":{"suspend":true}}'
"${kube[@]}" delete job taxi-continuous --ignore-not-found --cascade=foreground --wait=true
"${kube[@]}" apply -f components/Taxi-live/pod/continuous.yaml
"${kube[@]}" apply -f components/weather-forecast/archive-replay.yaml
```

Open the dashboard and start the clock once both producers are ready. Verify
that a forecast issued by then has a row in `ml_ready_weather_forecasts` and
produces rows in `demand_predictions` for the same target hour and issue time.
Verify that a newer revision for the same target hour produces a second set of
predictions. For historical scoring, a forecast must be issued at or after the
training cutoff of an available model.
