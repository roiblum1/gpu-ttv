# ADR-0010: Two networks: a cluster filter per network, and their GPU power compared

- **Status:** accepted 2026-12-02 by the user. Extends ADR-0009 (dashboards) and discovery D13 (GPU power). Amended the same day by [ADR-0012](0012-network-handoff-over-metrics.md): only metrics cross between the networks, so each network runs its own install, `TTV_NETWORK` names it, and network2's results reach network1 as metrics. The dropdowns and the power page below stay. Amended again on 2026-12-02: the power page measures how hard a card works from its idle floor ("Idle floor" below). Amended 2026-12-04 by [ADR-0013](0013-work-hours.md): the power page's by-card views count only work time.
- **Context:** the user runs two separate networks for two groups of customers. Until now every page showed both networks as one pool.
- **Code:** `src/ttv/networks.py`, `src/ttv/sources/thanos.py` (the `gpus` query), `src/ttv/engine.py` (`_networks_and_power`, `_record_networks`), `migrations/0008_networks_and_power.sql`, `migrations/0010_idle_floors.sql`, `src/ttv/config.py` (`power.idle_floors`), `grafana/dashboards/` (the two dropdowns and `ttv-power`), `deploy/helm/gpu-ttv/` (`grafana.networks`). Tests: `tests/test_networks.py`, `tests/test_networks_pg.py`, `tests/test_idle_floors.py`, `tests/test_thanos_source.py`, the dashboard tests.

## Context

The user asked, on 2026-12-02:

> "I have 2 networks inside my disconnected environments, for different types of customers […] I have deployed the monitoring at Network1, but now I have added Network2 into the data source. For me in all of the dashboards this is the same pool, the same waste. I want to be able to filter from the clusters selector on Grafana, divided into 2 dropdowns: Network1 clusters and Network2 clusters. In addition my managers would like to see, inside another dashboard, Network1 total power usage vs Network2 total power usage, plus average power usage by GPU card in Network1 vs Network2, meaning how hard a B200 GPU card is working in one vs the other, so they can select who actually needs more GPUs."

Asked how a server's network can be known, the user answered that every metric forwarded from network2 to network1 carries the labels `prom_network: network2` and `network: network2`. Asked how the filter should look, they chose two cluster dropdowns, one per network, over a Network dropdown followed by a Cluster dropdown.

## Decision

**A cluster's network** comes from its `network` in clusters.yaml when set. Otherwise it comes from the `network` label (`network_label`) on its DCGM series: the most common value among its GPUs, with a tie going to the alphabetically first. The engine records it in `cluster_networks` with its source (`config` or `metrics`). A cluster with neither has an **unknown network**, never a guessed one. Rows are kept when a cluster leaves the config, so older ledger rows still find their network.

**A server not in a cluster yet** (Redbull's waste) has no cluster to ask. It gets the network of its server-scan site when every clustered server on that site is in one network (`site_networks`, recomputed only from a complete server-scan listing). A site with servers in both networks leaves its unclustered servers' network unknown.

**The dashboards** compute a row's network at query time (`ttv_network`, `ttv_scope`, `ttv_in_scope` in migration 0008), so a corrected config also relabels history. Each page has two dropdowns, one per network, listing that network's clusters, then "Not in a cluster yet", then clusters of unknown network (in both dropdowns, marked as unknown), then None.
- All in both dropdowns is the whole pool, unknown network included.
- All in one dropdown and None in the other is only that network.
- The network names come from the chart value `grafana.networks` (two names, default `network1`, `network2`), which must equal the label values. The chart writes them into the dropdowns.

**GPU power per network.** The engine's first DCGM query, which already listed every GPU, now also returns each GPU's model, network label and average power over the last scan interval (`max by (node, uuid, model, network) (avg_over_time(DCGM_FI_DEV_POWER_USAGE[<scan interval>]))`; `max` keeps a MIG GPU's device power once). It adds no query.
- **Attribution.** Each writing scan gives each GPU to one cluster: the cluster whose kube node list holds the GPU's node, or the cluster whose Thanos returned it when that cluster's nodes were never read. A GPU UUID is counted once, so a Thanos shared by several clusters (for example one that also receives the other network's forwarded metrics) does not double it.
- **Storage.** Per cluster and DCGM model, `gpu_power_samples` holds the GPUs, their watts, and the watts and rated power of those with a known rating (DCGM power limit, else `power.ratings`). Rows are kept for `TTV_POWER_HISTORY` (400 days by default).
- **The power page** (`ttv-power`) shows each network's power now and over time, and per GPU card its average watts per GPU and how hard the cards work, from idle to rated power. Both include GPUs with nothing running, so they read as how hard that network's cards of that model work on average.
- **Idle floor** (amended 2026-12-02). The user: "when a server booted up there is MIN watts that he is consuming […] should be calculated with min watts because this is the starting point", and "for each server there is a static bottom limit which we can tell by the type of the card". So "how hard the cards work" is (drawn − floor × GPUs) ÷ (rated − floor × GPUs), at least 0: an idle card reads 0%, not the 10-17% its idle draw is of its rating.
  - **The floor** is a fixed value per card type in the policy, `power.idle_floors` (pattern on DCGM's `modelName`; a separate list, so setting floors keeps the default `ratings`). The policy's entries, set in the Helm values, are checked before the built-in floors, first match wins: an entry changes only the cards it matches, and `watts: null` removes a floor. H100 80 W, H200 115 W, B200 185 W and B300 185 W are the user's (B300: "B300 min == B200", 2026-12-03); the other defaults are estimates of a card's draw with no process on it, marked `estimated` and shown as "(estimate)". It is not DCGM's minimum power limit, which is the lowest cap an admin can set, not what an idle card draws.
  - **Where it is kept.** On each writing scan and at start the engine writes each card model's floor to `gpu_idle_floors`, card model → floor, from its own policy; the page joins it when it runs its queries, like `gpu_model_aliases`. A changed floor applies to the whole history at the next start, and network2's readings get network1's floors, so the metrics sent between networks do not change.
  - **Unknown is never zero.** A card with no floor has no bar and "No idle floor" in the table, never a floor of 0 W. A floor at or above the rating gives no bar ("Floor not below rating"); cards drawing less than their floor show 0%.
  - The engine's busy rule (`power.threshold`, 25% of rated, ADR-0009) is unchanged; only the page uses the floor.

Power and networks are written by writing scans only, like `workloads_now`; a dry run writes neither.

## Alternatives not taken

- **A Network dropdown, then a Cluster dropdown.** Offered first; the user chose two cluster dropdowns.
- **Network names as dropdown labels from the data.** Grafana variable labels are static text, so the chart writes them.
- **Grafana reading Thanos directly for the power page.** The manager pages read the ledger database (ADR-0001), and Grafana has no reader token for every cluster's Thanos. Readings in the database also follow the same cluster attribution and network rules as the waste pages.
- **Measuring the idle floor from the readings** (the GPUs no pod holds), offered first: the user knows the floor per card type, and a measured one moves with load. Neither DCGM's minimum power limit (see above) nor the lowest reading ever seen (one reading of 0 W during a GPU reset would move it) is an idle draw.
- **Storing the floor on each `gpu_power_samples` row.** A corrected floor would not reach past readings, and network2's rows would need it in the exported metrics.
- **A network column on the ledger.** It would change the open-interval key and freeze a wrong network into history; computing it at query time does neither.

## Consequences

- **The names must match.** `grafana.networks` must equal the `network` label values, or the clusters.yaml `network` values. A cluster whose network is neither name is listed in both dropdowns, marked "(network <its name>)", and shows only when both dropdowns are at All or it is picked by name. The engine logs `networks` each writing scan with every cluster's network and the clusters whose network is unknown.
- **Network1's own metrics may lack the label.** If only forwarded metrics carry it, set `network: network1` on network1's clusters in clusters.yaml.
- **Before the first writing scan with this version** there is no power history and no network. The power page shows "No data", and every cluster is "network unknown".
- **Idle floors are values, not readings.** H100, H200, B200 and B300 are the user's (`documented` by the user); the other defaults are estimates until replaced by readings of the user's cards (`config/policy.example.yaml` shows a query). The user first gave 1100 W for B300, its rating, then B200's 185 W. Unlike `ratings`, the policy's floors do not replace the built-in list: the user asked to set them in the Helm values (2026-12-03), and retyping every card to change one would drop cards by mistake.
- **Evidence.** Everything here is `fixture-tested`. Not yet seen on a cluster: the `network` label on real DCGM series (the user describes it; `documented` by the user), and the page with real data.
