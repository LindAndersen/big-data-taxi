-- Apply to taxi_demo before starting forecast ingestion or scoring.
CREATE TABLE IF NOT EXISTS public.ml_ready_weather_forecasts (
    valid_hour timestamptz NOT NULL,
    issued_at timestamptz NOT NULL,
    temperature double precision,
    precipitation double precision,
    humidity double precision,
    wind_speed double precision,
    PRIMARY KEY (valid_hour, issued_at),
    CHECK (valid_hour = date_trunc('hour', valid_hour, 'UTC'))
);
