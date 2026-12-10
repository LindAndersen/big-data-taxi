-- Apply after schema.sql and forecast_schema.sql. Safe to rerun on PostgreSQL 17.
BEGIN;

CREATE OR REPLACE FUNCTION notify_taxi_update()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    PERFORM pg_notify('taxi_updates', json_build_object('type', TG_ARGV[0])::text);
    RETURN NULL;
END;
$$;

CREATE OR REPLACE TRIGGER hourly_demand_notify
AFTER INSERT OR UPDATE OR DELETE ON hourly_demand
FOR EACH STATEMENT
EXECUTE FUNCTION notify_taxi_update('demand');

CREATE OR REPLACE TRIGGER demand_predictions_notify
AFTER INSERT OR UPDATE OR DELETE ON demand_predictions
FOR EACH STATEMENT
EXECUTE FUNCTION notify_taxi_update('predictions');

CREATE OR REPLACE TRIGGER weather_observations_notify
AFTER INSERT OR UPDATE OR DELETE ON weather_observations
FOR EACH STATEMENT
EXECUTE FUNCTION notify_taxi_update('weather');

CREATE OR REPLACE TRIGGER weather_forecasts_notify
AFTER INSERT OR UPDATE OR DELETE ON public.ml_ready_weather_forecasts
FOR EACH STATEMENT
EXECUTE FUNCTION notify_taxi_update('weather');

COMMIT;
