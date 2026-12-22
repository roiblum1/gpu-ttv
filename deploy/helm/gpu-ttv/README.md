# gpu-ttv Helm chart

Deploys ttv-engine (scan loop, read API, metrics). Design and evidence are in [ADR-0007](../../../docs/adr/0007-deployment.md); the air-gapped install end to end is in [`offline/README.md`](../../../offline/README.md).

**Dry run by default.** `dryRun: true` renders `TTV_DRY_RUN=true`: the engine classifies and logs every scan and writes no ledger rows. Change it only after the review in [`docs/dry-run-review.md`](../../../docs/dry-run-review.md).

Evidence: `fixture-tested`, and `lab-tested` by an install and upgrade of chart 0.1.0 on an OpenShift 4.22 workshop cluster ([ADR-0007](../../../docs/adr/0007-deployment.md), "Status"). That install configured no managers, so it ran no collector. From the same values 0.2.0 renders the same engine objects (`fixture-tested`); 0.2.0 itself has not been installed.

## What it renders

| Object | When | Notes |
| --- | --- | --- |
| Deployment + Service `<release>-engine` | always | 1 replica (more wait behind the leader lock), `Recreate`, startup/liveness `/healthz`, readiness `/readyz`, port 8080 |
| ServiceMonitor | `serviceMonitor.enabled` | scrapes `/metrics/` |
| ConfigMaps `-policy`, `-clusters` | policy always; clusters when `clusters` or `imports` is set | a change restarts the engine |
| NetworkPolicy `<release>-engine` | `networkPolicy.enabled` (default) | engine port from the listed peers; egress only if `networkPolicy.egress` is set |
| CronJob + ConfigMap `<release>-report`, NetworkPolicy `<release>-report` | `report.enabled` | the daily manager report by mail (ADR-0014); see "Daily report" below |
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
| `imports[]` | another network's results to read from the metrics forwarded here, plus `tokenSecret` (key `token`); see "Two networks" below |
| `clusters[].thanos_insecure_skip_tls_verify` | `true` skips TLS verification of that cluster's Thanos route only, e.g. while its certificate is expired; off by default, not with `thanosCaKey` or `thanos_ca_bundle`, and the engine logs `thanos.tls_verification_disabled` |
| `settings` | other `TTV_*` scalars; `values.schema.json` lists the allowed names (see `.env.example`) |
| `settings.TTV_NETWORK`, `settings.TTV_EXPORT` | this install's network; `"true"` publishes its results as `ttv_export_*` metrics (the sending network only) |
| `pricing.snapshotsConfigMap` | price snapshots to import instead of the image's (`TTV_PRICING_DIR`) |
| `grafana.networks` | the two networks' names, default `[network1, network2]`; see "Two networks" below |
| `grafana.*` | sidecar provisioning; set `grafana.alerting.notifications: false` in a shared Grafana (ADR-0006) |
| `report.*` | the daily manager report by mail; see "Daily report" below |

The Grafana container itself needs `TTV_PG_HOST`, `TTV_PG_DB`, `TTV_PG_USER`, `TTV_PG_PASSWORD`, `TTV_PG_SSLMODE` and `TTV_PG_SSLROOTCERT` for the provisioned datasource (`grafana/README.md`, "Install").

## Check before installing

```bash
helm lint deploy/helm/gpu-ttv -f values-production.yaml
helm template gpu-ttv deploy/helm/gpu-ttv -n gpu-ttv -f values-production.yaml > rendered.yaml   # review it
```

`deploy/helm/gpu-ttv/ci/full-values.yaml` switches every optional part on with synthetic names; `tests/test_helm_charts.py` renders it and the defaults and checks: no RBAC write verb, every image by digest, `TTV_DRY_RUN` true by default, no Secret data, Grafana files identical to `grafana/` apart from the network names, every `TTV_*` variable a real setting, generated config files that load in the engine, a refusal of the removed `collector` values and DC stage, a refusal of network names that are equal or not safe in SQL, imports rendered with their Secret files, and a refusal of imports without a Secret, listed twice, naming this install's own network, or with both a CA and `thanos_insecure_skip_tls_verify`.

## Two networks

Each network runs its own gpu-ttv, with its own server-scan, clusters and Postgres ([ADR-0012](../../../docs/adr/0012-network-handoff-over-metrics.md)). Only metrics cross between the networks, from network2 to network1. Network1 is the monitoring network: its Grafana shows both networks.

### Network2: the sending install

```yaml
serverscan:
  url: https://server-scan.network2.example.internal   # network2's own server-scan
database:
  existingSecret: ttv-database                         # network2's own Postgres
clusters: []                                           # network2's clusters only
settings:
  TTV_NETWORK: network2
  TTV_EXPORT: "true"
serviceMonitor:
  enabled: true
```

- With `TTV_EXPORT` on, the engine publishes each scan's results on `/metrics/` as `ttv_export_*` series, in dry run too. The ServiceMonitor has them scraped.
- Your existing forwarding must carry the `ttv_export_*` series to network1 and add the `network` label to them, as it does for other metrics. If it forwards only listed metric names, add `ttv_export_.*`.
- Grafana is optional here. Network1's pages show network2 too.

### Network1: the monitoring install

```yaml
settings:
  TTV_NETWORK: network1
imports:
  - network: network2
    thanos_url: https://thanos-querier-openshift-monitoring.apps.monitoring.example.internal
    tokenSecret: ttv-import-network2   # key "token": a reader token for that Thanos
grafana:
  networks: [network1, network2]
```

- `thanos_url` is the Thanos or Prometheus in network1 that holds network2's forwarded metrics. The token must be allowed to query it. On OpenShift's Thanos querier, that is a ServiceAccount bound to `cluster-monitoring-view`.
- The Secret is mounted at `/var/run/secrets/ttv/imports/<network>`. Optional keys: `tokenKey` (default `token`), `thanosCaKey` (a CA in the same Secret; default: `caBundle` when set), `thanos_insecure_skip_tls_verify`, `network_label` (default `network`) and `max_age` (default `15m`).
- If network2's series are missing, or its scan time has not moved for `max_age`, the import fails. After `TTV_UNKNOWN_GRACE_SCANS` failed scans, network2's servers show "No data", never zero.
- **Cluster names must differ between the networks.** The engine refuses an import that has a cluster with the name of a network1 cluster. A server that both server-scans list keeps network1's record.
- **What the chart checks.** Each import has `network`, `thanos_url` and `tokenSecret`. A network is listed once, and not as this install's `TTV_NETWORK`. `thanosCaKey` and `thanos_insecure_skip_tls_verify` are not set together.
- With `networkPolicy.egress` set, add a rule for each import's Thanos.

### The network dropdowns

The dashboards filter by network ([ADR-0010](../../../docs/adr/0010-two-networks.md)). Every page has two dropdowns, "`<first>` clusters" and "`<second>` clusters", and the Power page compares the two networks' GPU power.

```yaml
grafana:
  networks: [network1, network2]   # the default
```

- **Names.** Each name must equal an install's `TTV_NETWORK`, an import's `network`, a `network` label value on the forwarded metrics, or a `network:` value in the clusters file. With a name that matches no data, its dropdown lists only clusters of unknown network, and clusters of the unnamed network show in both dropdowns marked "(network <their name>)".
- **Order.** The first name is the first dropdown.
- **What the chart checks.** Exactly two names, different from each other. Each name starts with a letter or digit and holds only letters, digits, `_`, `.` and `-`, at most 63 characters, because it is written into the dashboards' SQL and JSON.
- **How.** The dashboard files carry the placeholders `@@TTV_NETWORK_1@@` and `@@TTV_NETWORK_2@@` in the two dropdowns and in the power charts' colours (first network blue, second orange) only; `templates/grafana.yaml` replaces them. Mounting `grafana/dashboards/` without the chart needs the same replacement (`grafana/README.md`, "Install").

## Daily report

`ttv-report` (same image, ADR-0014) reads the last 24 hours of the ledger in a read-only transaction and sends one HTML mail, with a plain-text copy, through an HTTP mail API. A CronJob runs it at `report.schedule` in `report.timeZone`, 20:00 Israel time by default: one run at a time, no retry of a failed run, 600 s at most.

1. Create the API key Secret and the CA ConfigMap (the API's internal CA chain, PEM). Neither goes in values or in the repo:
   ```bash
   oc -n gpu-ttv create secret generic ttv-report-mail --from-file=POST_OFFICE_KEY=./post-office-key
   oc -n gpu-ttv create configmap ttv-report-mail --from-file=post-office-ca.pem=./post-office-ca.pem
   ```
2. Set the values, then `helm upgrade`:
   ```yaml
   report:
     enabled: true
     grafanaUrl: https://<grafana-host>          # the footer's dashboards link
     mail:
       url: https://<mail-api-host>/mail/send
       from: <registered-sender>@<mail-domain>    # the sender the API key is registered with
       recipients: [<recipient>@<mail-domain>]
     scope:
       clusterPattern: "llm|bpod"                 # every number is limited to these clusters
       testWorkloadNames: [lab, test, lipper]     # a namespace or model name containing one is test
     egress: []                                   # with networkPolicy.enabled: Postgres and the mail API
   ```
3. Preview without sending: `ttv-report --dry-run` prints the HTML (`--format text` the text) wherever this image can reach the database, with `TTV_DATABASE_URL` set and `--config` naming a copy of the `<release>-report` ConfigMap's `report.yaml`. Send once now: `oc -n gpu-ttv create job --from=cronjob/<release>-report report-test`. The pod logs `"result": "SENT-OK"` with the number of recipients accepted, never their addresses or the key.
4. A failed run (mail API not 2xx, a rejected recipient, no database) fails the Job; OpenShift's `KubeJobFailed` alert fires. A run retries only a request that never reached the API, so it never sends two mails.
5. Changing `report.scope` or `report.mail.recipients` takes effect at the next run after `helm upgrade`; no image build.
6. Replacing an earlier report CronJob (for example a hand-made `ttv-daily-report`): delete it after the first good run of this one, or managers get two mails.

## Upgrading from 0.13.2

0.14.0 sends network2's hourly request history and its output tokens to network1 (ADR-0012, 0.14.0 amendment). Before, "Requests per hour, by model" on the Apply page showed nothing for network2's models, and "Output tokens, last 24 h" was empty for them.
- **Upgrade network1 first, then network2.** The metrics between the networks are now format 3. A 0.14.0 network1 still reads a 0.13.x network2 (format 2, without hours or tokens), so there is no gap. A 0.13.x network1 does not read a 0.14.0 network2: its servers would turn "No data" after the grace scans.
- Network2 publishes about 30 more series per served model (`ttv_export_serving_hour`: the last 6 full hours). If your Prometheus has a per-scrape sample limit, check it still fits. Your forwarding must carry the new series too; a name list of `ttv_export_.*` already does.
- After both are upgraded, network2's last 6 full hours appear on network1 within one scan; older network2 hours stay in network2's own database. No migration, no setting.

## Upgrading from 0.13.1

0.13.2 lets the engine survive losing Postgres (ADR-0007, "Losing Postgres"). It reconnects by itself and takes the leader lock back, and the database URL gets keepalives and timeouts unless it sets its own. `/readyz` says when the engine waits for Postgres. `/healthz` now fails when the scan loop makes no progress for `TTV_LIVENESS_STALL_AFTER` (new, default `30m`, at least two scan intervals), so the kubelet restarts a stuck engine. No migration; the metrics between the networks stay format 2.

## Upgrading from 0.13.0

0.13.1 lines up the brief's table: today's numbers end at the same place on every line, and the change marks sit in their own slot. Nothing else changes.

## Upgrading from 0.12.0

0.13.0 changes the brief only (ADR-0014, 0.13.0 amendment). Each GPU type now shows the change since yesterday in Unused and Test, as a small grey mark (▲, ▼ or "same"); Test at the top gets its own "vs yesterday"; and the AWS cost of the total waste is a fourth number at the top instead of a line under Total waste. No setting changes, no migration; the metrics between the networks stay format 2.

## Upgrading from 0.11.0

0.12.0 counts output tokens next to requests and keeps an hourly history (ADR-0009, amendment 0.12.0).

- **Migration 0012** runs at the engine's start: a token column on the counter readings, three token columns on `workloads_now`, and a new `serving_hourly` table (35 days).
- **Tokens:** read from the same `/metrics` page as requests (`vllm:generation_tokens_total`, `policy.serving.token_metric`); no new access. The first day after the upgrade shows them as a lower bound ("≥").
- **Apply page:** the model table gains "Output tokens, last 24 h" and drops "Requests, last hour"; the new panel "Requests per hour, by model" shows every hour. Both serving reasons read "Barely used" in the table.
- **Optional PodMonitors:** the release carries `gpu-ttv-podmonitors-0.1.0.tgz` (`deploy/vllm-podmonitors/`), so OpenShift user-workload monitoring can also scrape the vLLM pods. gpu-ttv does not need it.

The rules that decide "barely used" do not change. The metrics between the networks stay format 2.

## Upgrading from 0.10.0

0.11.0 removes the wall layout of the daily mail and gives each GPU state one word (ADR-0014 and ADR-0009, 0.11.0 amendments; `docs/glossary.md`).

- **The mail:** only the brief remains. `report.layout: wall` is refused by the chart's schema; `report.theme` is accepted and ignored.
- **The dashboards:** "No requests" is now part of "Barely used" on every page, so the dashboards' number matches the mail's. The Apply model table shows "Barely used: no requests" for those models. "GPUs barely busy" for Machine Learning jobs is now "Low GPU activity". The `scan.*` log lines keep their words.
- **New Barely used switches**, all off by default, so no number moves until you set them:
  ```yaml
  policy:
    policy_version: <bump it>
    serving:
      idle_grain: hour                    # no requests in a whole hour is barely used
      judge_by_power: false               # power is evidence only
      excluded_finish_reasons: [abort, error]
  ```
  `policy:` replaces the whole example policy, so copy your current policy and add the `serving` keys to it. Before `idle_grain: hour`, look at the Apply page's "Quiet this hour" models: those are what it adds.
- **DCGM:** the engine now reads dcgm-exporter 4.9.0's new metric names as well as the old ones, so an exporter upgrade no longer drops power and GPU activity.

No migration; the metrics between the networks stay format 2.

## Upgrading from 0.9.2

0.10.0 cuts the brief down to what senior managers asked for (ADR-0014, the 0.10.0 amendment). It now shows three numbers: unused, test and total waste, which is unused, test and barely used together, with its 24-hour cost. Below them is one table by GPU type, biggest GPU first, and one line per word. It no longer names any server or model; the dashboards still do. The wall layout is unchanged. The subject now reads "GPU Time-to-Value daily brief, <day>: N GPUs unused, M on test, X% of T wasted"; update any mail rule that matches the old subject.

`report.scope.testWorkloadPattern` is replaced by `report.scope.testWorkloadNames`, a list of plain words, by default `[lab, test, lipper]`. If your values set the old key, rename it before `helm upgrade`; the chart's schema refuses it:

```yaml
report:
  scope:
    testWorkloadNames: [lab, test, lipper]   # was: testWorkloadPattern: "lab|test"
```

No migration; the metrics between the networks stay format 2.

## Upgrading from 0.9.1

0.9.2 fixes the stage clock (ADR-0002, amendment 2026-12-11). A server that goes back to a stage after running a workload or after repair now starts a new episode; before, it kept the old start, so "Empty for" and "Idle cost so far" in the brief, overdue GPU-hours, the overdue alerts and the delivery clocks counted the time it was working. No migration; the metrics between the networks stay format 2.

The rows already in the ledger keep the wrong start until you re-date them, once, on each network's install after the upgrade. `ttv-repair-episodes` replays every server's history and prints what it would change; it writes only with `--apply`, and only while the engine is stopped:

```bash
oc debug deploy/<name>-engine -- ttv-repair-episodes            # dry run: read and print
oc scale deploy/<name>-engine --replicas=0
oc debug deploy/<name>-engine -- ttv-repair-episodes --apply
oc scale deploy/<name>-engine --replicas=1                      # engine.replicaCount
```

`<name>-engine` is the engine Deployment (`oc get deploy`). `oc debug` runs the command in a copy of its pod, with the same database settings. Take the Postgres backup before `--apply`. A second dry run should print "Nothing to change".

## Upgrading from 0.9.0

0.9.1 changes the report's numbers, in both layouts (ADR-0014, the 0.9.1 amendment). Any GPU on a test cluster or held by a test- or lab-named workload is now non-production, whatever it does. So an empty server on a prep cluster no longer counts as idle, and a lab model with little traffic is no longer a model to review: idle now and idle cost can be lower than in the last 0.9.0 mail ("vs yesterday" uses the new rule on both days). The brief's fleet bar has eight parts instead of five, and "Where to act" lists every idle server, costliest first. No migration; the metrics between the networks stay format 2.

## Upgrading from 0.8.x

0.9.0 makes the daily report a one-page brief (ADR-0014): a headline, four numbers, the fleet bar, GPUs by type sorted by money lost, the networks and where to act. One light design that Outlook's dark mode repaints. To keep the 0.8 mail, set `report.layout: wall`. The subject now reads "GPU Time-to-Value daily brief, <day>: N of M GPUs idle"; update any mail rule that matches the old subject. No migration; the metrics between the networks stay format 2.

## Upgrading from 0.7.x

0.8.0 adds the daily report (ADR-0014). It is off by default; nothing else changes: no migration, and the metrics between the networks stay format 2. Enable it on network1 only (above).

## Upgrading from 0.6.x

0.7.0 shows GPU power in work hours on the Apply page and on the power page's by-card views (ADR-0013).
- **Upgrade both networks together.** Network2 now sends one more number per model, so the metrics between the networks are format 2. A 0.7.0 network1 does not read a 0.6.x network2 (its servers turn "No data" after the grace scans), and a 0.6.x network1 does not read a 0.7.0 network2.
- Take the Postgres backup first, on both. At start the engine applies `migrations/0011_work_hours.sql`, which adds the `gpu_power_work_avg` column to `workloads_now`, the `work_hours` table and the `ttv_work_time` function. It grants `SELECT` on `work_hours` to every role that could already read `gpu_power_samples` (the Grafana user); check it if your reader gets its rights another way.
- Work time is 08:00-20:00 Israel time, every day, unless you set `policy.work_hours` in your values (`values.yaml` shows an example; bump `policy_version`). Set the same hours on both networks. The waste rules don't change: "Barely used" still uses the 24 h average.

## Upgrading from 0.5.x

0.6.0 measures the power page's "how hard the cards work" from each card's idle floor (ADR-0010).
- Take the Postgres backup first. At start the engine applies `migrations/0010_idle_floors.sql`, which adds the `gpu_idle_floors` table. It grants `SELECT` on it to every role that could already read `gpu_power_samples` (the Grafana user); check it if your reader gets its rights another way.
- The built-in floors hold H100 80 W, H200 115 W, B200 and B300 185 W, and estimates for the other cards, shown as "(estimate)". To change them, set `policy.power.idle_floors` in your values (`values.yaml` shows an example) and bump `policy_version`: your entries are checked first and change only the cards they match (`H100` also matches `H100 PCIe`), the built-in floors cover the rest, and `watts: null` removes a card's floor. After `helm upgrade` the engine restarts and the new floors apply to past readings too. `config/policy.example.yaml` shows a query that reads your cards' real floors.
- The metrics sent between the networks do not change: only network1, where Grafana runs, needs 0.6.0 for the page. Network2 may stay on 0.5.x.

## Upgrading from 0.4.x

0.5.0 runs one install per network; network2 sends its results to network1 as metrics (ADR-0012).
- Take the Postgres backup first. At start the engine applies `migrations/0009_asset_networks.sql`, which adds the `asset_networks` table and makes `ttv_network` use it. It grants `SELECT` on the new table to every role that could already read `cluster_networks` (the Grafana user); check it if your reader gets its rights another way.
- Set `settings.TTV_NETWORK` on each install, network1 and network2, to that network's name in `grafana.networks`.
- Without `imports` and `TTV_EXPORT`, nothing else changes: the engine reads the same server-scan and clusters as before.
- To add network2, install the chart there and add its `imports` entry in network1, as in "Two networks" above. Both installs must run the same release, because the `ttv_export_*` series are a contract between them.
- A cluster belongs to one install. If network1's `clusters` lists a network2 cluster, move it to the network2 install; otherwise the import is refused for the clashing name.
- Network1's ledger for network2 starts at the first import. Network2's own database keeps its history.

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
