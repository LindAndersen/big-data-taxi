# Switch Helm to real-calendar predictions

The [live-weather Helm overlay](../../deploy/live-weather-values.yaml)
enables the Kafka Parquet archive and hourly Open-Meteo
prediction. The [simulation profile](../../deploy/simulation-values.yaml)
supplies the compatible HDFS model path, database and service configuration.
Apply the forecast and clock migrations first if they are missing.

Before upgrading, suspend the standalone `central-park-forecast` CronJob
and stop any running `taxi-forecast-replay` Job to keep forecast events out
of Kafka after the switch. Those workloads were deployed separately from
Helm. Use this overlay for forecasts based on the real calendar.

From the repository root:

```bash
helm upgrade --install taxi-platform deploy/helm/taxi-platform \
  --kube-context bd-gr-02-context --namespace bd-gr-02 \
  --reset-then-reuse-values --wait --timeout 20m \
  -f deploy/simulation-values.yaml -f deploy/live-weather-values.yaml
```

The chart replaces its PostgreSQL-triggered scorer Deployment with the
hourly Open-Meteo CronJob. The job writes forecast revisions and
predictions to PostgreSQL for the next seven complete New York days.
For a dashboard following the January 2025 clock, use the
[simulation rollout](../../deploy/simulation.md) with archived forecasts.
NOAA observations stay out of Kafka in both profiles.
