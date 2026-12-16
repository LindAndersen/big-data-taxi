-- Live NOAA observations from the weather stream (components/live-streaming).
-- Apply to taxi_demo after schema.sql and simulation_clock.sql. Safe to rerun.

-- One row per closed simulated hour: the average of that hour's FM-15 reports, in the
-- training units (wind km/h). Read by the recurring training-feature job.
CREATE TABLE IF NOT EXISTS public.weather_hourly_observations (
    hour timestamptz PRIMARY KEY,
    temperature double precision,
    precipitation double precision,
    humidity double precision,
    wind_speed double precision,
    reports integer NOT NULL,
    CHECK (hour = date_trunc('hour', hour, 'UTC'))
);

-- Store one micro-batch of reports, then close every hour before the newest report's hour.
-- Reports from an older simulation generation (before a reset) are dropped.
CREATE OR REPLACE FUNCTION public.apply_weather_observation_batch(reports jsonb)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    live_start constant timestamptz := TIMESTAMPTZ '2025-01-01 00:00:00 America/New_York';
    active_generation integer;
    first_open timestamptz;
    latest timestamptz;
BEGIN
    SELECT generation INTO STRICT active_generation
    FROM public.simulation_clock WHERE singleton FOR SHARE;

    INSERT INTO public.weather_observations (
        observed_at, report_type, temperature_c, precipitation_mm,
        relative_humidity_pct, wind_speed_mps, present_weather, sky_conditions
    )
    SELECT to_timestamp(report.observed_epoch), report.report_type, report.temperature_c,
           report.precipitation_mm, report.relative_humidity_pct, report.wind_speed_mps,
           report.present_weather, report.sky_conditions
    FROM jsonb_to_recordset(reports) AS report(
        observed_epoch double precision, report_type text, temperature_c double precision,
        precipitation_mm double precision, relative_humidity_pct double precision,
        wind_speed_mps double precision, present_weather text, sky_conditions text,
        simulation_generation integer
    )
    WHERE report.simulation_generation = active_generation
      AND to_timestamp(report.observed_epoch) >= live_start
    ON CONFLICT (observed_at, report_type) DO NOTHING;

    SELECT max(observed_at) INTO latest
    FROM public.weather_observations WHERE observed_at >= live_start;
    IF latest IS NULL THEN
        RETURN;
    END IF;
    SELECT coalesce(max(hour) + interval '1 hour', live_start) INTO first_open
    FROM public.weather_hourly_observations WHERE hour >= live_start;

    -- Reports arrive in time order, so a report in a later hour closes the hours before it.
    INSERT INTO public.weather_hourly_observations AS closed
        (hour, temperature, precipitation, humidity, wind_speed, reports)
    SELECT date_trunc('hour', observed_at, 'UTC'), avg(temperature_c), avg(precipitation_mm),
           avg(relative_humidity_pct), avg(wind_speed_mps) * 3.6, count(*)
    FROM public.weather_observations
    WHERE report_type = 'FM-15'
      AND observed_at >= first_open
      AND observed_at < date_trunc('hour', latest, 'UTC')
    GROUP BY 1
    ON CONFLICT (hour) DO NOTHING;
END;
$$;
