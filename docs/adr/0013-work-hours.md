# ADR-0013: Work hours on the Apply and power pages

- **Status:** accepted 2026-12-04 by the user. Amends ADR-0009 (the Apply page's GPU power column), ADR-0010 (the power page's by-card views) and ADR-0012 (export format 2).
- **Context:** the user, on 2026-12-04: "Inside the Apply page the GPU power in the last 24h change it to the GPU power at 8AM - 8PM (I want to see work time) and make the same at the both graphs of the Power about average GPU power by card … I think this will be better because it will show more relevant data for comparison."
- **Code:** `src/ttv/config.py` (`WorkHours`, `policy.work_hours`), `src/ttv/sources/thanos.py` (`power_avg_over`, `gpu_power`), `src/ttv/cluster_view.py`, `src/ttv/gpu_rows.py`, `src/ttv/store.py` (`write_work_hours`), `src/ttv/export.py` (format 2), `migrations/0011_work_hours.sql`, `grafana/dashboards/ttv-apply.json` #5, `grafana/dashboards/ttv-power.json` #4-#6. Tests: `tests/test_work_hours.py`, `tests/test_thanos_source.py`, `tests/test_classify_cluster.py`, `tests/test_engine_clusters_pg.py`, `tests/test_networks_pg.py`, `tests/test_dashboards_sql.py`, `tests/test_export.py`.

## Decision

Asked, the user chose: 08:00-20:00 every day, Israel time; the waste rule unchanged; and "I can upgrade them both, it's not an issue for me" for the networks.

- **Work hours are a policy setting**, `work_hours`: `timezone` (IANA name), `start` and `end` (whole hours, `end` after `start`, no shift across midnight) and `days` (`mon` … `sun`). The default is 08:00-20:00 Asia/Jerusalem every day. It can be set in the Helm values under `policy.work_hours`.
- **Apply page, "Every model on GPUs now"**: the column "GPU power (24 h average)" becomes **"GPU power (work hours)"**: each served model's share of rated power over the last full work day of work time (`end - start` hours, nights and days off skipped). At 10:00 that is 08:00-10:00 today and 10:00-20:00 yesterday. The engine reads it from Thanos with one `avg_over_time` instant query per stretch, evaluated at the stretch's end, and weights the stretches by their hours. Each day uses its own UTC offset, so clock changes are handled.
- **The waste rule does not change.** "Barely used" still compares the 24 h average (`gpu_power_avg`) with `power.threshold`; the work-hours value (`gpu_power_work_avg`) is shown only. A model busy in the day and idle at night can read "Barely used" and show more than 25%; the panel description says why.
- **Power page**: "Average power per GPU in work hours, by card" (#4), "How hard the cards work in work hours, by card" (#5) and the period columns of "Cards by network" (#6) count only readings taken in work time within the selected range. Total power and the "now" numbers stay all day.
- **Where the hours are kept.** At start the engine writes `policy.work_hours` to the one-row table `work_hours`; the pages call `ttv_work_time(observed_at)`, which reads it. Before the first start writes it, nothing is work time and the by-card views have no bars, never a 0.
- **Export format 2.** Network2 sends `gpu_power_work_avg` as a `ttv_export_workload` field. The series contract changed, so the format number goes from 1 to 2 and both installs must be upgraded together; a 0.7 network1 refuses a 0.6 network2's format 1, and its servers then read "No data" after the grace scans (ADR-0012).

## Alternatives

- **Count work time in the waste rule too.** Rejected for now by the user: it would change charged GPU-hours.
- **Keep format 1 and add the field.** Older decoders ignore fields they don't know, so mixed versions would have worked, but the user preferred to upgrade both and keep the rule that any contract change gets a new format.
- **Hours as a Grafana dashboard setting.** Rejected: the Apply column is computed by the engine, so the engine and the pages would have two copies of the hours to keep in step.

## Consequences

- Each fetch sends one or two more Thanos queries per cluster (one per stretch of work time).
- Work hours are whole hours; holidays are not modelled.
- **Evidence.** Everything here is `fixture-tested`. Not yet seen with real data: the Thanos queries at a past evaluation time, and both pages.
