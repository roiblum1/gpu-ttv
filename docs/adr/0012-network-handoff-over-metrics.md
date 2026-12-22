# ADR-0012: One install per network; network2 sends its results to network1 as metrics

- **Status:** accepted 2026-12-02 by the user. Amends ADR-0010 (how a row's network is known); ADR-0010's dropdowns and power page stay. Amended 2026-12-04 by [ADR-0013](0013-work-hours.md): format 2 adds the workload field `gpu_power_work_avg`. Amended 2026-12-22 (0.14.0): format 3 adds the hourly history and output tokens; see the amendment below.
- **Context:** the user, after v0.4.0: "I can bring between the networks only metrics of the exporter and there is no more connection between the networks besides that […] network2 can't connect into network1 Postgres." Asked further, they confirmed that each network has its own server-scan, that they can install gpu-ttv with a Postgres in network2, and that network1 is the main and monitoring network (Grafana is there) and should get everything: every server and each model's requests.
- **Code:** `src/ttv/export.py` (the metric contract, both directions), `src/ttv/sources/remote.py` (the import read), `src/ttv/engine.py` (`_publish`, `_read_imports`, `_merge_imports`), `src/ttv/config.py` (`TTV_NETWORK`, `TTV_EXPORT`, `imports:`), `migrations/0009_asset_networks.sql`. Tests: `tests/test_export.py`, `tests/test_remote_source.py`, `tests/test_imports_engine.py`, `tests/test_networks_pg.py`.

## Problem

v0.4.0 assumed one engine in network1 reads every cluster's kube API. Network2's waste needs network2's server-scan, kube APIs and vLLM pods, and none of them can be reached from network1. Network2 can't reach network1's Postgres either. Only Prometheus metrics cross, from network2 to network1, with `network: network2` added on the way.

## Decision

**Each network runs its own gpu-ttv**, with its own Postgres, server-scan and clusters. `TTV_NETWORK` names the install's network: every server of its server-scan and every cluster in its clusters file belongs to it.

**Network2 publishes its results on `/metrics`** when `TTV_EXPORT=true`: the same facts it writes to its own database, every scan, dry run included (publishing is not a ledger write). Its Prometheus scrapes them (the chart's ServiceMonitor) and the user's forwarding carries them to network1 like any other exporter. Format 2 (1 before 0.7.0; ADR-0013 added `gpu_power_work_avg`):

| Series | Labels (besides the forwarding's own) | Value |
|---|---|---|
| `ttv_export_info` | `format`, `version` | 1 |
| `ttv_export_scan` | `field`: `observed_at`, `listing_complete`, `dry_run`, and the counts `assets`, `carried`, `buckets`, `workloads`, `power` | the value |
| `ttv_export_asset` | `asset_id`, `vendor`, `serial`, `system_uuid`, `server_name`, `model`, `site`, `gpu_model`, `gpu_count`, `source`, `serverscan_id`, `policy_version` | GPUs classified (the sum of its buckets; 0 = no GPUs) |
| `ttv_export_carried` | `asset_id` | 1: listed, but not classified this scan (inventory unread, cluster read pending) |
| `ttv_export_bucket` | `asset_id`, `bucket` (index), `category`, `reason`, `stage`, `stage_owner`, `holder_ref`, `pool`, `team`, `gpu_model`, `ttv_cluster`, `node_uid`, `flags`, `ev_cluster`, `ev_cluster_name` | GPUs |
| `ttv_export_stage_clock` | `asset_id`, `stage`, `lower_bound`, `clock_source` | stage start, Unix seconds |
| `ttv_export_milestone` | `asset_id`, `milestone`, `lower_bound` | when, Unix seconds |
| `ttv_export_workload` | `ttv_cluster`, `holder_ref`, `reason`, `category`, `kind`, `runai`, `stage`, `stage_owner`, `gpu_models`, `field` | that field of `workloads_now` (`gpus`, request counts, power, `since`, output tokens …) |
| `ttv_export_power` | `ttv_cluster`, `gpu_model`, `field` | that field of `gpu_power_samples` |
| `ttv_export_serving_hour` | `ttv_cluster`, `holder_ref`, `slot`, `field` (`hour`, `requests`, `tokens`, `gpus`, `complete`) | that field of one `serving_hourly` row (format 3) |

- Labels avoid the names a scrape or a forwarding sets (`job`, `instance`, `namespace`, `pod`, `cluster`, `network`), so nothing is renamed on the way. Empty label = none.
- Values change every scan; labels change only when a server's state does, so the series don't churn. Size: about one series per server, bucket, stage clock and milestone, plus about ten per workload.
- A scrape reads one finished scan, never a half-updated one: the engine swaps the whole set at once.

**Network1 imports them** (`imports:` in the clusters file: the network's name, the Thanos URL and reader token that hold the forwarded metrics, `network_label`, `max_age`). Every scan it runs one query per series, `max by (<the labels above>) (ttv_export_…{network="network2"})`, which drops the forwarding's labels and the Prometheus replica twins. Then the network2 results join network1's own before the ledger plan, so they go through the same intervals, pages, dropdowns, power page and log lines.

**Checks, so a gap is unknown, never zero, and a glitch never deletes:**
- **Per server:** its buckets must add up to its GPU count, and it must appear once. Otherwise (for example mid-way through a change) it is carried: its intervals stay as they are this scan.
- **Fresh:** the import fails when the series are missing, the format is unknown, or `observed_at` hasn't moved for `max_age` (15 minutes by default) by network1's own clock, so clocks that differ between the networks don't matter. A failed import keeps the last good one for `TTV_UNKNOWN_GRACE_SCANS` scans, then every network2 server turns **No data** (`SOURCE_STALE`, source `import:network2`), its workloads leave `workloads_now`, and power gets no rows until it is back.
- **Retiring servers:** a network2 server leaves only when network2's listing says complete, every declared series arrived, and it has been absent for `TTV_TOMBSTONE_AFTER`, the same rule as for local servers.
- **Names:** a network2 server that network1's server-scan also lists keeps network1's record (an identity conflict `NETWORK_CLAIM`). A network2 cluster with the name of a network1 cluster refuses the whole import with an error naming it, since the pages key clusters by name.

**A row's network** (`ttv_network`, migration 0009): the cluster's network (`cluster_networks`, now also with source `import`), else the server's own (`asset_networks`: `local` from `TTV_NETWORK`, or `import`), else its site's (ADR-0010). Still computed at query time, never stored on a ledger row.

Times: network1 records a network2 change at its own next scan, a few minutes after network2 saw it. The ledger in network1 starts at the first import; network2's own database keeps its history.

## Alternatives not taken

- **Totals only** (`ttv_gpus` per cluster, team and card): offered; the user chose everything, so the Apply, Samurai and POPAI tables work for both networks.
- **One engine reading network2 from the forwarded metrics alone:** it would lack network2's server-scan, pods and vLLM request counters.
- **JSON in a label:** every changed number would make a new series each scan, which Prometheus handles badly.
- **Separate Grafana pages for network2 from PromQL:** two sets of pages, and the dropdowns could not mix them.

## Consequences

- Install in network2: the chart with `TTV_NETWORK: network2`, `TTV_EXPORT: "true"`, `serviceMonitor.enabled: true`, its own server-scan and clusters. Network1: `TTV_NETWORK: network1` and an `imports:` entry.
- **The series names and labels are a contract** between two installs: both must run a release that speaks the same format; a new format number needs both upgraded.
- **Evidence:** `fixture-tested`; not yet seen across the user's real forwarding.

## Amendment 2026-12-22 (0.14.0): the hourly history and tokens cross

- **Problem** (the user): "the hourly request history table is fed only from pod counters the engine reads directly; the other network's demand crosses only as per-scan snapshots in the handoff, so its hourly history never crosses and history panels silently show nothing for that." The 0.12.0 output tokens (`tokens_window`, `tokens_recent`, `tokens_complete`) had the same gap, so Apply's "Output tokens, last 24 h" was empty for network2.
- **Format 3.** The workload series also carry the three token fields. A new family, `ttv_export_serving_hour`, sends each of the sender's own clusters' served models' last 6 full hours from its `serving_hourly` (`EXPORT_HOURS`). The hour start is a value, not a label: the `slot` label (the hour's number modulo 6) keeps the same series hour after hour, so nothing churns. About 30 series per served model; `tokens` only when known.
- **Network1** writes the rows of a fresh read into its own `serving_hourly` (upsert by cluster, model and hour, also in dry run, kept 35 days like its own). Six hours cover a forwarding or engine outage of up to about five hours; an hour lost beyond that stays missing in network1 (no point, never 0), and network2's own database still has it. Rows already written stay when the import later fails. An install never sends back rows of clusters it imported.
- **Upgrade order:** a 0.14 network1 reads format 2 and 3, so upgrade network1 first, then network2. A 0.13 network1 does not read format 3.
- **Evidence:** `fixture-tested`.
