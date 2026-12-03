-- ADR-0010 (amended 2026-12-02): the power page measures how hard a card works from its idle floor,
-- (drawn - floor) / (rated - floor), with a fixed floor per card type from the policy (power.idle_floors).

-- One row per DCGM model name seen in gpu_power_samples; idle_watts NULL = no floor known (the page says
-- "No idle floor", never 0 W). Written by writing scans and at start, from this install's policy, so a
-- changed floor applies to every reading of that card, past ones included.
CREATE TABLE IF NOT EXISTS gpu_idle_floors (
    gpu_model  text PRIMARY KEY,
    idle_watts double precision CHECK (idle_watts IS NULL OR idle_watts >= 0),
    estimated  boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL
);

-- Whoever may read gpu_power_samples (the Grafana user) may read the floors too, so the power page keeps
-- working after the upgrade without a manual GRANT.
DO $$
DECLARE
    r record;
BEGIN
    FOR r IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_name = 'gpu_power_samples' AND privilege_type = 'SELECT' AND grantee <> current_user
    LOOP
        IF r.grantee = 'PUBLIC' THEN
            GRANT SELECT ON gpu_idle_floors TO PUBLIC;
        ELSE
            EXECUTE format('GRANT SELECT ON gpu_idle_floors TO %I', r.grantee);
        END IF;
    END LOOP;
END
$$;
