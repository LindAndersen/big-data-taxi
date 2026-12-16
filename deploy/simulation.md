# Deploy the shared simulation

This rollout targets the existing `taxi-platform` release in `bd-gr-02`.
The shared clock starts paused. Everything follows the backend clock:

- **Kafka (Avro):** the taxi replay publishes trips to `taxi-pickups`, the NOAA replay
  publishes Central Park observations to `weather-observations`. Schemas:
  `deploy/helm/taxi-platform/files/avro`, shipped as the ConfigMap
  `taxi-platform-avro-schemas`.
- **Streaming:** `live-streaming` counts pickups per zone-hour and stores the observations;
  PostgreSQL closes hours (`hourly_demand`, `weather_hourly_observations`).
- **Prediction:** `taxi-platform-ml-predict` fetches the forecasts known at the simulation
  time from Open-Meteo's Previous Runs API into `ml_ready_weather_forecasts` and scores
  each new forecast.
- **Retraining:** `taxi-platform-ml-training-prep` (:50) appends closed hours with observed
  weather to `/processed/features-metric`; `taxi-platform-ml-train` (:00) trains when a
  week of new hours exists.

## Prepare inputs

From the repository root, confirm these prerequisites before enabling replay.

- Keep the initialized `taxi_demo` database, including `taxi_zones`, and the
  existing `taxi-replay` service account with permission to exec in the NameNode.
- Put the NOAA LCD files for the simulated years in HDFS at
  `/raw/weather/LCD_USW00094728_<year>.csv` (`noaaReplay.years`, default 2025 and 2026).
- The prediction pod needs HTTPS access to `previous-runs-api.open-meteo.com`.
- For an existing replay, note its saved pickup time. A newly installed clock
  starts at 00:00 New York time on January 1, 2025. The preserved taxi checkpoint
  determines which trip is next, so a clock behind it must advance to that time
  before new taxi events appear. Keep all existing checkpoints when resuming.

## Roll out services and training

```bash
kube=(kubectl --context bd-gr-02-context -n bd-gr-02)
for migration in forecast_schema simulation_clock taxi_stream weather_stream notifications; do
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

The simulation values enable the scorer, the NOAA replay, training preparation, hourly
training, and the [Parquet Kafka archive](../components/live-archive/README.md).

The feature hook builds `/processed/features-metric` using the current weather units.
Training publishes to `/models/pickup-regression-metric`, which is also the
scorer's model root. The scorer waits for the first model. Verify the scheduled
training Job publishes a `through-*` directory before testing prediction. The
training-preparation CronJob adds simulated hours to `/processed/features-metric`, and
after a reset deletes the simulated years and the models trained on them (it keeps
2017–2024 and the models trained through 2024).

### Backfill model for the first simulated week

Regular models are trained through 2025-01-01, so they cannot score the forecasts
issued during the week before (up to 7 days ahead of January 1). Train
one extra model only on hours before the earliest archived issue time, so those
forecasts are scored without lookahead. Run it once; it stays in the model root.

```bash
"${kube[@]}" get cronjob taxi-platform-ml-train -o json | python3 -c '
import json, sys
spec = json.load(sys.stdin)["spec"]["jobTemplate"]["spec"]
c = spec["template"]["spec"]["containers"][0]
c["args"] = c["args"] + ["--through", "2024-12-25T00:00:00-05:00"]
print(json.dumps({"apiVersion": "batch/v1", "kind": "Job",
                  "metadata": {"name": "taxi-ml-train-backfill-20241225"}, "spec": spec}))
' | "${kube[@]}" apply -f -
```

It needs `taxi-ml:0.2.3` or newer as the training image. It publishes
`through-1735102800` next to the regular models. The scorer picks it
up automatically and uses it only for forecasts issued before the next cutoff.

## Start the producers

Pause the real-calendar forecast CronJob if it exists (it publishes JSON forecasts).
Replace the existing taxi Job after checking its name and checkpoint. The Job
template is immutable, and its PVC is reused. Helm creates the NOAA replay Job.

```bash
"${kube[@]}" patch cronjob central-park-forecast --type=merge -p '{"spec":{"suspend":true}}'
"${kube[@]}" delete job taxi-continuous --ignore-not-found --cascade=foreground --wait=true
"${kube[@]}" apply -f components/Taxi-live/pod/continuous.yaml
```

Open the dashboard and start the clock once both producers are ready. Verify
that `ml_ready_weather_forecasts` has the forecasts issued by the simulation time and
that they produce rows in `demand_predictions` for the same target hour and issue time,
and that closed hours appear in `weather_hourly_observations`.
Verify that a newer revision for the same target hour produces a second set of
predictions. For historical scoring, a forecast must be issued at or after the
training cutoff of an available model.
