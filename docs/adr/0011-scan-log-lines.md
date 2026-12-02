# ADR-0011: Log lines per scan: each model's requests, GPU power and waste per network

- **Status:** accepted 2026-12-02 by the user.
- **Context:** the user forwards container logs to their log platform and asked: "gpu-ttv should be forwarding the logs about which model, how many requests it has had, and more".
- **Code:** `src/ttv/scan_log.py`, `src/ttv/engine.py` (`_log_scan`). Tests: `tests/test_scan_log.py`.

## Decision

Every scan, **dry run included** (logging is not a write), the engine writes these JSON lines on stdout, next to its other logs. `TTV_SCAN_LOG=false` turns them off. Each line carries `scan_id`, `timestamp` and `level`. Statuses use the dashboards' words. Reason codes are included for engineers.

**`scan.workload`**: one line per GPU-holding workload (served model, Run:ai or other job).
- **Who and where:** `cluster`, `network` (ADR-0010, `unknown` when not known), `namespace`, `workload` (name), `workload_kind` (e.g. `LLMInferenceService`, `TrainingWorkload`), `kind` (`serving`, `ml`, `unresolved`), `runai`.
- **Status:** `status` (`Busy`, `Quiet this hour`, `Barely used`, `No requests`, `Not starting`, `Barely busy`, `No data`, …), `wasted`, `team` (the team charged when wasted), `reason`.
- **GPUs:** `gpus`, `gpu_models`, `since` (oldest pod start).
- **Served models only:**
  - `requests_1h` and `requests_24h`, each with a `_complete` flag (false = a lower bound, `≥`);
  - `requests_window_hours` (less than 24 while history fills);
  - `requests_per_gpu_hour`;
  - `gpu_power_avg_pct` (24 h average share of rated power).
- **Jobs only:** `gpu_busy_peak_pct`, `gpu_power_peak_pct`, `busy_window_hours`.

**`scan.power`**: one line per network and GPU card.
- `network`, `card` (DCGM model name), `gpus`, `clusters`;
- `power_kw`: the cards' total over the last scan interval;
- `avg_watts_per_gpu`;
- `share_of_rated_pct`: null when no card of them has a rating.

**`scan.waste`**: one line per network.
- `gpus`, split into `in_use`, `wasted`, `no_data` and `not_counted`.
- `by_team`: wasted GPUs per team.
- A row takes its cluster's network, else its server's own (ADR-0012), else, for a server not in a cluster, its site's, as on the dashboards.

In network1 the lines also cover the servers, workloads and power imported from network2 (ADR-0012), labelled `network2`; network2's own install logs its own lines in network2.

The lines describe what the scan saw. Requests are counts of `vllm:request_success_total` rises (ADR-0009). They never carry prompt content, request IDs or user IDs. The ledger stays the source of every GPU-hour; the lines carry no GPU-hours and no money.

## Consequences

- **Volume:** about one line per workload per scan. 300 workloads at the default 5-minute interval is about 86,000 lines a day; turn them off with `TTV_SCAN_LOG=false` if the log platform charges by volume.
- **The fields are a contract** for whoever builds searches on them. Renaming one is a breaking change and needs a note in the chart README's upgrade section.
- **Evidence:** `fixture-tested`; not yet seen in a forwarded log store.
