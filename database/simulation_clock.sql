CREATE TABLE IF NOT EXISTS simulation_clock (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    simulated_at timestamptz NOT NULL,
    anchored_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    running boolean NOT NULL DEFAULT false,
    speed integer NOT NULL DEFAULT 1 CHECK (speed BETWEEN 1 AND 3600)
);

ALTER TABLE public.simulation_clock
    ADD COLUMN IF NOT EXISTS generation integer NOT NULL DEFAULT 0;

INSERT INTO simulation_clock (simulated_at)
VALUES (TIMESTAMPTZ '2025-01-01 00:00:00 America/New_York')
ON CONFLICT (singleton) DO NOTHING;
