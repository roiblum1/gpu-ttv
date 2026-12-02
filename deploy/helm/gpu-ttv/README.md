# gpu-ttv Helm chart

Deploys ttv-engine (scan loop, read API, metrics). Design and evidence are in [ADR-0007](../../../docs/adr/0007-deployment.md); the air-gapped install end to end is in [`offline/README.md`](../../../offline/README.md).

**Dry run by default.** `dryRun: true` renders `TTV_DRY_RUN=true`: the engine classifies and logs every scan and writes no ledger rows. Change it only after the review in [`docs/dry-run-review.md`](../../../docs/dry-run-review.md).

Evidence: `fixture-tested`, and `lab-tested` by an install and upgrade of chart 0.1.0 on an OpenShift 4.22 workshop cluster ([ADR-0007](../../../docs/adr/0007-deployment.md), "Status"). That install configured no managers, so it ran no collector. From the same values 0.2.0 renders the same engine objects (`fixture-tested`); 0.2.0 itself has not been installed.

## What it renders

| Object | When | Notes |
| --- | --- | --- |
| Deployment + Service `<release>-engine` | always | 1 replica (more wait behind the leader lock), `Recreate`, startup/liveness `/healthz`, readiness `/readyz`, port 8080 |
| ServiceMonitor | `serviceMonitor.enabled` | scrapes `/metrics/` |
| ConfigMaps `-policy`, `-clusters` | policy always; clusters when set | a change restarts the engine |
| NetworkPolicy `<release>-engine` | `networkPolicy.enabled` (default) | engine port from the listed peers; egress only if `networkPolicy.egress` is set |
| ServiceAccount | `serviceAccount.create` | no token mounted, no RBAC bound |
| Grafana ConfigMaps | `grafana.dashboards/datasource/alerting.enabled` | sidecar labels; rendered from the repo's `grafana/` through `files/grafana` (a link, no copy), with the network names of `grafana.networks` |

The chart contains no Secret: every credential is an existing Secret you create, named in values.

## Values that matter

| Value | Meaning |
| --- | --- |
| `image.registry`, `image.digest` | internal registry and release digest (`sha256:…` only; the zero placeholder cannot be pulled) |
| `dryRun` | `TTV_DRY_RUN`; boolean; true until the dry-run review signs off |
| `serverscan.url`, `serverscan.tokenSecret` | server-scan URL and the Secret holding the AUDITOR token |
| `database.existingSecret` / `urlKey` | Secret holding the ledger DSN (`TTV_DATABASE_URL`) |
| `caBundle.configMap` / `key` | internal CA bundle, mounted at `/etc/pki/ttv` |
| `policy` | the business policy (schema: `config/policy.example.yaml`); empty uses the example |
| `clusters[]` | `config/clusters.yaml` entries plus `tokenSecret` (keys `token`, `ca.crt`); names must be policy targets |
| `clusters[].thanos_insecure_skip_tls_verify` | `true` skips TLS verification of that cluster's Thanos route only, e.g. while its certificate is expired; off by default, not with `thanosCaKey` or `thanos_ca_bundle`, and the engine logs `thanos.tls_verification_disabled` |
| `settings` | other `TTV_*` scalars; `values.schema.json` lists the allowed names (see `.env.example`) |
| `pricing.snapshotsConfigMap` | price snapshots to import instead of the image's (`TTV_PRICING_DIR`) |
| `grafana.networks` | the two networks' names, default `[network1, network2]`; see "Two networks" below |
| `grafana.*` | sidecar provisioning; set `grafana.alerting.notifications: false` in a shared Grafana (ADR-0006) |

The Grafana container itself needs `TTV_PG_HOST`, `TTV_PG_DB`, `TTV_PG_USER`, `TTV_PG_PASSWORD`, `TTV_PG_SSLMODE` and `TTV_PG_SSLROOTCERT` for the provisioned datasource (`grafana/README.md`, "Install").

## Check before installing

```bash
helm lint deploy/helm/gpu-ttv -f values-production.yaml
helm template gpu-ttv deploy/helm/gpu-ttv -n gpu-ttv -f values-production.yaml > rendered.yaml   # review it
```

`deploy/helm/gpu-ttv/ci/full-values.yaml` switches every optional part on with synthetic names; `tests/test_helm_charts.py` renders it and the defaults and checks: no RBAC write verb, every image by digest, `TTV_DRY_RUN` true by default, no Secret data, Grafana files identical to `grafana/` apart from the network names, every `TTV_*` variable a real setting, generated config files that load in the engine, a refusal of the removed `collector` values and DC stage, and a refusal of network names that are equal or not safe in SQL.

## Two networks

The dashboards filter by network ([ADR-0010](../../../docs/adr/0010-two-networks.md)). Every page has two dropdowns, "`<first>` clusters" and "`<second>` clusters", and the Power page compares the two networks' GPU power.

```yaml
grafana:
  networks: [network1, network2]   # the default
```

- **Names.** Each name must equal a `network` label value on the forwarded metrics, or a `network:` value in the clusters file. With a name that matches no data, its dropdown lists only clusters of unknown network, and clusters of the unnamed network show in both dropdowns marked "(network <their name>)".
- **Order.** The first name is the first dropdown.
- **What the chart checks.** Exactly two names, different from each other. Each name starts with a letter or digit and holds only letters, digits, `_`, `.` and `-`, at most 63 characters, because it is written into the dashboards' SQL and JSON.
- **How.** The dashboard files carry the placeholders `@@TTV_NETWORK_1@@` and `@@TTV_NETWORK_2@@` in the two dropdowns only; `templates/grafana.yaml` replaces them. Mounting `grafana/dashboards/` without the chart needs the same replacement (`grafana/README.md`, "Install").

## Upgrading from 0.3.x

0.4.0 splits the pages by network and adds the power page and the scan log lines (ADR-0010, ADR-0011).
- Set `grafana.networks` to your two networks' names, as they appear in the `network` label of the forwarded metrics. For a cluster whose metrics carry no such label, add `network: <name>` to its entry in `clusters`.
- The six pages get the two cluster dropdowns, and a seventh page, Power, is added; `helm upgrade` replaces the dashboard ConfigMaps.
- New settings, both optional: `TTV_POWER_HISTORY` (default `400d`, how long power readings are kept) and `TTV_SCAN_LOG` (default `true`, the per-scan log lines).
- At start the engine applies `migrations/0008_networks_and_power.sql`, which adds three tables and three SQL functions. Take the Postgres backup first. Power history and networks start with the first writing scan of 0.4.0.

## Upgrading from 0.2.x

0.3.0 has five teams and the manager dashboards (ADR-0009).
- Add `EMPTY` (Samurai: healthy GPUs with nothing on them) and `MACHINE_LEARNING` (Run:ai and every other non-serving workload) to the policy's `teams` and `stage_objectives`, rename the `SERVING` team (Apply in the example), and bump `policy_version`. The chart and the engine refuse a policy without them.
- Delete `counters` from any `policy.serving.kinds` entry, and `productive_kinds`, `interactive_priority_classes` and `priority_label` from `policy.runai`: requests now come from each vLLM pod's own `/metrics`, and every Run:ai workload is Machine Learning. The chart refuses them.
- Upgrade the reader chart in every target cluster first (`deploy/gpu-cluster-rbac/`): the engine now needs `get` on `pods/proxy`. Without it, served models show "No data", never zero.
- Maintenance is no longer waste: it shows as "In repair" and is charged to nobody.
- The ten old dashboards are replaced by six: Home and one page per team. The old dashboard ConfigMaps go with `helm upgrade`.
- At start the engine applies `migrations/0007_pod_requests_and_workloads_now.sql`, which adds two tables. Take the Postgres backup first.

## Upgrading from 0.1.x

0.2.0 removes the profile-less collector and the DC stage (ADR-0008); server-scan is the only inventory source.
- Delete the `collector` section from your values: the chart refuses to render while it is there, and `settings` no longer accepts `TTV_COLLECTOR_*`.
- Delete `PRE_PROVISIONING` from the policy's `teams` and `stage_objectives`, and bump its `policy_version`: the chart and the engine refuse a policy that still names it.
- `helm upgrade` deletes the collector Deployment, its NetworkPolicy and the `-managers` ConfigMap. The manager credential Secrets were yours, so delete them yourself.
- At start the engine applies `migrations/0006_drop_collector.sql`, which drops the collector tables. Take the Postgres backup first ([`offline/README.md`](../../../offline/README.md), "Upgrade and rollback").

Installing is the user's step (`helm upgrade --install`, or an Argo CD Application with these values); nothing in this repository installs into a cluster.
