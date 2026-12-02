-- ADR-0010: which network each cluster and server-scan site belongs to, the dashboards' network filter,
-- and GPU power per cluster and card model for the network power page. Written by writing scans only.

-- A cluster's network: its clusters.yaml `network`, else the network label on its DCGM series.
-- Rows are kept when a cluster leaves the config, so older ledger rows still find their network.
CREATE TABLE IF NOT EXISTS cluster_networks (
    cluster    text PRIMARY KEY,
    network    text NOT NULL CHECK (network <> ''),
    source     text NOT NULL CHECK (source IN ('config', 'metrics')),
    updated_at timestamptz NOT NULL
);

-- A server-scan site whose clustered servers are all in one network; servers of that site that are
-- not in a cluster yet get it. A site with servers in two networks has no row (network unknown).
CREATE TABLE IF NOT EXISTS site_networks (
    site       text PRIMARY KEY,
    network    text NOT NULL CHECK (network <> ''),
    updated_at timestamptz NOT NULL
);

-- GPU power per scan, cluster and DCGM card model: average watts over the scan interval, summed.
-- rated_* cover only GPUs with a known rated power (DCGM power limit or policy power.ratings).
CREATE TABLE IF NOT EXISTS gpu_power_samples (
    observed_at timestamptz NOT NULL,
    cluster     text NOT NULL,
    gpu_model   text NOT NULL,
    gpus        int NOT NULL CHECK (gpus > 0),
    watts       double precision NOT NULL CHECK (watts >= 0),
    rated_gpus  int NOT NULL CHECK (rated_gpus >= 0 AND rated_gpus <= gpus),
    rated_draw  double precision NOT NULL CHECK (rated_draw >= 0),   -- watts drawn by the rated GPUs
    rated_watts double precision NOT NULL CHECK (rated_watts >= 0),  -- their rated power, summed
    PRIMARY KEY (observed_at, cluster, gpu_model)
);
CREATE INDEX IF NOT EXISTS gpu_power_samples_cluster ON gpu_power_samples (cluster, observed_at);

-- The network of a ledger row: its cluster's, else (servers not in a cluster) its site's; NULL = unknown.
-- p_cluster is the dashboards' cluster key, '(no cluster)' for servers not in a cluster.
CREATE OR REPLACE FUNCTION ttv_network(p_cluster text, p_asset_id text) RETURNS text
    LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT coalesce(
        (SELECT cn.network FROM cluster_networks cn WHERE cn.cluster = p_cluster),
        (SELECT sn.network
           FROM assets a
           JOIN site_networks sn ON sn.site = a.site
          WHERE a.asset_id = p_asset_id AND coalesce(p_cluster, '(no cluster)') = '(no cluster)'))
$$;

-- The value of a row in the dashboards' network dropdowns: '<network>/<cluster>', '?' for an unknown network.
CREATE OR REPLACE FUNCTION ttv_scope(p_cluster text, p_asset_id text) RETURNS text
    LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT coalesce(ttv_network(p_cluster, p_asset_id), '?') || '/' || coalesce(p_cluster, '(no cluster)')
$$;

-- Whether a row passes the dashboards' network dropdowns. p_selected holds every dropdown's values:
-- '<network>/<cluster>' entries, '__none__', or a dropdown's All value '__all__:<network>'.
-- Every dropdown at All is the whole pool, rows of unknown network included (ADR-0010).
CREATE OR REPLACE FUNCTION ttv_in_scope(p_cluster text, p_asset_id text, p_selected text[]) RETURNS boolean
    LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT CASE
        WHEN coalesce(cardinality(p_selected), 0) = 0 THEN true
        WHEN NOT EXISTS (SELECT 1 FROM unnest(p_selected) v WHERE v NOT LIKE '\_\_all\_\_:%') THEN true
        ELSE ttv_scope(p_cluster, p_asset_id) = ANY (p_selected)
             OR coalesce('__all__:' || ttv_network(p_cluster, p_asset_id) = ANY (p_selected), false)
    END
$$;
