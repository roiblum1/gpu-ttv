-- ADR-0013: work time. The Apply page shows each served model's GPU power over the last work day of
-- work time; the power page's by-card views count only readings taken in work time.

-- Serving: mean power share of the model's GPUs over the last work day of work time (shown only).
ALTER TABLE workloads_now ADD COLUMN IF NOT EXISTS gpu_power_work_avg double precision;

-- One row: this install's policy.work_hours, written at start. Hours are local to time_zone; work
-- time runs from start_hour up to end_hour on the ISO days listed (Monday 1 to Sunday 7).
CREATE TABLE IF NOT EXISTS work_hours (
    id         boolean PRIMARY KEY DEFAULT true CHECK (id),
    time_zone  text NOT NULL,
    start_hour integer NOT NULL CHECK (start_hour BETWEEN 0 AND 23),
    end_hour   integer NOT NULL CHECK (end_hour BETWEEN 1 AND 24),
    days       integer[] NOT NULL CHECK (cardinality(days) > 0 AND days <@ ARRAY[1, 2, 3, 4, 5, 6, 7]),
    updated_at timestamptz NOT NULL,
    CHECK (end_hour > start_hour)
);

-- True when a reading taken at p_at falls in work time; false when no work hours are written yet.
CREATE OR REPLACE FUNCTION ttv_work_time(p_at timestamptz) RETURNS boolean
    LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT coalesce(
        (SELECT extract(hour FROM p_at AT TIME ZONE w.time_zone) >= w.start_hour
                AND extract(hour FROM p_at AT TIME ZONE w.time_zone) < w.end_hour
                AND extract(isodow FROM p_at AT TIME ZONE w.time_zone)::integer = ANY (w.days)
           FROM work_hours w),
        false)
$$;

-- Whoever may read gpu_power_samples (the Grafana user) may read the work hours too.
DO $$
DECLARE
    r record;
BEGIN
    FOR r IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_name = 'gpu_power_samples' AND privilege_type = 'SELECT' AND grantee <> current_user
    LOOP
        IF r.grantee = 'PUBLIC' THEN
            GRANT SELECT ON work_hours TO PUBLIC;
        ELSE
            EXECUTE format('GRANT SELECT ON work_hours TO %I', r.grantee);
        END IF;
    END LOOP;
END
$$;
