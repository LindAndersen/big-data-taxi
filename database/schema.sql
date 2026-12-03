CREATE TABLE taxi_zones (
    zone_id integer PRIMARY KEY,
    name text NOT NULL
);

CREATE TABLE hourly_demand (
    pickup_hour timestamptz NOT NULL,
    zone_id integer NOT NULL REFERENCES taxi_zones (zone_id),
    trip_count bigint NOT NULL,
    is_final boolean NOT NULL,
    PRIMARY KEY (pickup_hour, zone_id)
);

CREATE TABLE weather_observations (
    observed_at timestamptz NOT NULL,
    report_type text NOT NULL,
    temperature_c double precision,
    precipitation_mm double precision,
    relative_humidity_pct double precision,
    wind_speed_mps double precision,
    present_weather text,
    sky_conditions text,
    PRIMARY KEY (observed_at, report_type)
);

CREATE TABLE demand_predictions (
    pickup_hour timestamptz NOT NULL,
    zone_id integer NOT NULL REFERENCES taxi_zones (zone_id),
    prediction_as_of timestamptz NOT NULL,
    model_version text NOT NULL,
    predicted_pickups double precision NOT NULL,
    PRIMARY KEY (pickup_hour, zone_id, prediction_as_of)
);
