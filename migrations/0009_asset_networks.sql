-- ADR-0012: one install per network; another network's results arrive as metrics and are imported.

-- A server's own network: 'local' for servers of this install's server-scan (TTV_NETWORK), 'import'
-- for servers another network's install sent. Written by writing scans only, like cluster_networks.
CREATE TABLE IF NOT EXISTS asset_networks (
    asset_id   text PRIMARY KEY REFERENCES assets (asset_id),
    network    text NOT NULL CHECK (network <> ''),
    source     text NOT NULL CHECK (source IN ('local', 'import')),
    updated_at timestamptz NOT NULL
);

-- ttv_network reads asset_networks with the reader's rights: whoever may read cluster_networks (the Grafana
-- user) may read asset_networks too, so the pages keep working after the upgrade without a manual GRANT.
DO $$
DECLARE
    r record;
BEGIN
    FOR r IN
        SELECT DISTINCT grantee FROM information_schema.role_table_grants
         WHERE table_name = 'cluster_networks' AND privilege_type = 'SELECT' AND grantee <> current_user
    LOOP
        IF r.grantee = 'PUBLIC' THEN
            GRANT SELECT ON asset_networks TO PUBLIC;
        ELSE
            EXECUTE format('GRANT SELECT ON asset_networks TO %I', r.grantee);
        END IF;
    END LOOP;
END
$$;

-- Clusters of an imported network are recorded with source 'import'.
ALTER TABLE cluster_networks DROP CONSTRAINT IF EXISTS cluster_networks_source_check;
ALTER TABLE cluster_networks
    ADD CONSTRAINT cluster_networks_source_check CHECK (source IN ('config', 'metrics', 'import'));

-- The network of a ledger row: its cluster's, else its server's own, else (servers not in a cluster)
-- its site's; NULL = unknown. p_cluster is the dashboards' cluster key, '(no cluster)' when none.
CREATE OR REPLACE FUNCTION ttv_network(p_cluster text, p_asset_id text) RETURNS text
    LANGUAGE sql STABLE PARALLEL SAFE AS $$
    SELECT coalesce(
        (SELECT cn.network FROM cluster_networks cn WHERE cn.cluster = p_cluster),
        (SELECT an.network FROM asset_networks an WHERE an.asset_id = p_asset_id),
        (SELECT sn.network
           FROM assets a
           JOIN site_networks sn ON sn.site = a.site
          WHERE a.asset_id = p_asset_id AND coalesce(p_cluster, '(no cluster)') = '(no cluster)'))
$$;
