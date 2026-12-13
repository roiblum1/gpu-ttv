-- ADR-0009 amendment 0.12.0: output tokens next to requests, and an hourly history of both.

-- The pod's output-token counter, read from the same /metrics page as its request counter.
ALTER TABLE serving_counter_samples
    ADD COLUMN IF NOT EXISTS tokens double precision CHECK (tokens IS NULL OR tokens >= 0);

-- Serving: output tokens in the demand window (a lower bound unless tokens_complete) and in the
-- recent window.
ALTER TABLE workloads_now ADD COLUMN IF NOT EXISTS tokens_window double precision;
ALTER TABLE workloads_now ADD COLUMN IF NOT EXISTS tokens_complete boolean;
ALTER TABLE workloads_now ADD COLUMN IF NOT EXISTS tokens_recent double precision;

-- One served deployment's requests and output tokens in one clock hour, kept 35 days. A rise counts
-- in the hour of the reading that saw it. Written in dry run too: operating state, not the ledger.
CREATE TABLE IF NOT EXISTS serving_hourly (
    cluster    text NOT NULL,
    holder_ref text NOT NULL,
    hour       timestamptz NOT NULL,
    requests   double precision NOT NULL CHECK (requests >= 0),
    tokens     double precision CHECK (tokens IS NULL OR tokens >= 0),
    gpus       int NOT NULL CHECK (gpus >= 0),
    complete   boolean NOT NULL,
    updated_at timestamptz NOT NULL,
    PRIMARY KEY (cluster, holder_ref, hour)
);
CREATE INDEX IF NOT EXISTS serving_hourly_hour ON serving_hourly (hour);
