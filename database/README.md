# Database setup

`schema.sql` defines the tables; `seed_zones.sql` loads the Manhattan zone reference.
The TypeScript backend reads and writes these tables using `pg`.
`notifications.sql` adds the change notifications consumed by the SSE backend.

## Create the development database
```
kubectl -n bd-gr-02 exec taxi-platform-postgresql-0 -- sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" createdb -h 127.0.0.1 -U "$POSTGRES_USER" --maintenance-db="$POSTGRES_DB" taxi_demo'
```

## Apply schema
```
kubectl -n bd-gr-02 exec -i taxi-platform-postgresql-0 -- sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d taxi_demo --set=ON_ERROR_STOP=on -f -' \
  < database/schema.sql
```

## Apply the forecast schema

Run this on new and existing `taxi_demo` databases before starting the forecast
consumer, prediction scorer, or recurring feature preparation. It is safe to rerun.

```sh
kubectl -n bd-gr-02 exec -i taxi-platform-postgresql-0 -- sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d taxi_demo --set=ON_ERROR_STOP=on -f -' \
  < database/forecast_schema.sql
```

`ml_ready_weather_forecasts` stores one revision per UTC target hour and issue
time. It uses Celsius, millimeters, percent humidity, and km/h, matching the
current training feature definitions.

## Apply change notifications

After both `schema.sql` and `forecast_schema.sql` are applied, run from the repository root.

```sh
kubectl -n bd-gr-02 exec -i taxi-platform-postgresql-0 -- sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d taxi_demo --set=ON_ERROR_STOP=on -f -' \
  < database/notifications.sql
```

The AFTER-statement triggers send `demand`, `predictions`, or `weather` to
`taxi_updates` as `{"type":"demand"}` (with the corresponding type). 

## Apply the taxi stream accumulator

Before deploying the taxi stream, apply `database/taxi_stream.sql` to
`taxi_demo` using the same `psql` command as the forecast schema. It adds
the PostgreSQL function that applies a taxi microbatch, advances the
event-time watermark, and records the last committed batch.

## Apply the weather stream accumulator

Before deploying the weather stream, apply `database/weather_stream.sql` to `taxi_demo`
(after `schema.sql` and `simulation_clock.sql`) with the same `psql` command. It adds
`weather_hourly_observations` (observed weather per closed simulated hour, in the training
units) and `apply_weather_observation_batch`, which stores a micro-batch of NOAA reports
from the current simulation generation and closes the hours before the newest report.
It is safe to rerun. A simulation reset deletes the live rows of both weather tables.

## Inspect notifications manually

With the backend connected to the same approved database, open:

```sh
curl -N http://127.0.0.1:3001/api/events
```
Make updates to the database to see notifications firing within 5 s (or whatever the configured window is).

## Apply seed zones
```
kubectl -n bd-gr-02 exec -i taxi-platform-postgresql-0 -- sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d taxi_demo --set=ON_ERROR_STOP=on -f -' \
  < database/seed_zones.sql
```

## Port-forward PostgreSQL
```
kubectl -n bd-gr-02 port-forward svc/taxi-platform-postgresql 5432:5432
```

## Enter PostgreSQL client
```
kubectl -n bd-gr-02 exec -it taxi-platform-postgresql-0 -- sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" psql -h 127.0.0.1 -U "$POSTGRES_USER" -d taxi_demo'
```
### psql commands
|Command|Action|
|---|---|
|\l | List databases|
|\dt | List tables in current db|
|\d hourly_demand | Show table's structure|
|\conninfo | Show current connection information|
|\q | Exit PostgreSQL|

## Database credentials
### User
```
kubectl -n bd-gr-02 get secret taxi-platform-postgresql \
  -o jsonpath='{.data.POSTGRES_USER}' | base64 -D
```

### Password
```
kubectl -n bd-gr-02 get secret taxi-platform-postgresql \
  -o jsonpath='{.data.POSTGRES_PASSWORD}' | base64 -D
```

## Drop the database
```
kubectl -n bd-gr-02 exec taxi-platform-postgresql-0 -- sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" dropdb -h 127.0.0.1 -U "$POSTGRES_USER" --maintenance-db="$POSTGRES_DB" taxi_demo'
```
