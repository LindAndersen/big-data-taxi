# Database setup

`schema.sql` defines the tables; `seed_zones.sql` loads the Manhattan zone reference.
The TypeScript backend reads and writes these tables using `pg`.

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

## Drop the database
```
kubectl -n bd-gr-02 exec taxi-platform-postgresql-0 -- sh -c \
  'PGPASSWORD="$POSTGRES_PASSWORD" dropdb -h 127.0.0.1 -U "$POSTGRES_USER" --maintenance-db="$POSTGRES_DB" taxi_demo'
```