CREATE TABLE IF NOT EXISTS public.taxi_stream_progress (
    stream_id text PRIMARY KEY,
    last_batch_id bigint NOT NULL DEFAULT -1,
    latest_pickup timestamptz
);

CREATE INDEX IF NOT EXISTS hourly_demand_open_hours
    ON public.hourly_demand (pickup_hour) WHERE NOT is_final;

CREATE OR REPLACE FUNCTION public.apply_taxi_pickup_batch(
    stream_key text, batch_number bigint, increments jsonb
)
RETURNS void
LANGUAGE plpgsql
AS $$
DECLARE
    previous_batch bigint;
    previous_pickup timestamptz;
    latest timestamptz;
    active_generation integer;
BEGIN
    SELECT generation INTO STRICT active_generation
    FROM public.simulation_clock WHERE singleton FOR SHARE;

    SELECT jsonb_agg(event) INTO increments
    FROM jsonb_array_elements(increments) AS events(event)
    WHERE coalesce((event->>'simulation_generation')::integer, 0) = active_generation;
    IF increments IS NULL THEN
        RETURN;
    END IF;

    INSERT INTO public.taxi_stream_progress (stream_id)
    VALUES (stream_key) ON CONFLICT DO NOTHING;

    SELECT last_batch_id, latest_pickup INTO previous_batch, previous_pickup
    FROM public.taxi_stream_progress
    WHERE stream_id = stream_key
    FOR UPDATE;

    -- Spark can retry after PostgreSQL commits but before the checkpoint commits.
    IF batch_number <= previous_batch THEN
        RETURN;
    END IF;

    INSERT INTO public.hourly_demand AS demand (pickup_hour, zone_id, trip_count, is_final)
    SELECT to_timestamp(batch.hour_epoch), batch.zone_id, batch.trip_count, false
    FROM jsonb_to_recordset(increments) AS batch(hour_epoch bigint, zone_id integer, trip_count bigint)
    WHERE (
        previous_pickup IS NULL
        OR to_timestamp(batch.hour_epoch) + interval '70 minutes' > previous_pickup
    ) AND NOT EXISTS (
        SELECT 1 FROM public.hourly_demand AS closed
        WHERE closed.pickup_hour = to_timestamp(batch.hour_epoch) AND closed.is_final
    )
    ON CONFLICT (pickup_hour, zone_id) DO UPDATE
        SET trip_count = demand.trip_count + EXCLUDED.trip_count
        WHERE NOT demand.is_final;

    SELECT greatest(previous_pickup, max(to_timestamp(batch.pickup_epoch))) INTO latest
    FROM jsonb_to_recordset(increments) AS batch(pickup_epoch bigint);

    -- Finalize observed hours, including explicit zeros for previously absent zones.
    INSERT INTO public.hourly_demand AS demand (pickup_hour, zone_id, trip_count, is_final)
    SELECT hours.pickup_hour, zones.zone_id, 0, true
    FROM (
        SELECT DISTINCT pickup_hour FROM public.hourly_demand
        WHERE NOT is_final AND pickup_hour <= latest - interval '70 minutes'
    ) AS hours
    CROSS JOIN public.taxi_zones AS zones
    ON CONFLICT (pickup_hour, zone_id) DO UPDATE SET is_final = true
        WHERE NOT demand.is_final;

    UPDATE public.taxi_stream_progress
    SET last_batch_id = batch_number, latest_pickup = latest
    WHERE stream_id = stream_key;
END;
$$;
