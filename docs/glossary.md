# Glossary

One word per state of a GPU, the same in the daily mail and on the dashboards. The reason codes are the ledger's (ADR-0002).

| Word | Means | Reason codes |
|---|---|---|
| **Unused** | The server is ready, but nothing is running on it. | `NO_WORKLOAD` (stage `EMPTY`) |
| **Test** | On a test cluster, or held by a workload whose namespace or name contains a test word (`report.scope.testWorkloadNames`). Test wins over every other word. | any, on a test cluster or test name |
| **Barely used** | A model is loaded and holds the GPUs, but hardly anyone uses it. | `NO_REAL_DEMAND`, `LOW_USE` |
| Barely used: no requests | The detail on the Apply page's model table: no requests at all in the window. | `NO_REAL_DEMAND` |
| **Low GPU activity** | Not a served model: an ML job, notebook or other workload that hardly uses its GPUs. Not counted in the mail. | `LOW_GPU_UTILIZATION` |
| **Total waste** | In the mail: unused, test and barely used together. | the three above |
| Model / job not starting | It holds GPUs but does not come up. | `MODEL_NOT_READY`, `WORKLOAD_NOT_READY` |
| No data | We cannot see it right now, so it is never counted as zero. | `UNKNOWN` reasons |

**Barely used, exactly** (ADR-0009): over the last 24 hours a served model got no requests, or fewer than 1 request per GPU per hour, or its GPUs averaged under 25% of rated power. Three policy switches (ADR-0009, 0.11.0) can make the no-requests test hourly, drop the power test, and leave aborted or failed requests out. The 2026 evidence review of this rule is in [`docs/research/barely-used-rule/`](research/barely-used-rule/README.md).

**Older names, still in two places:**
- The per-scan log lines keep their words, because they are a contract for log searches (ADR-0011): `status` is still `Barely used` for `LOW_USE`, `No requests` for `NO_REAL_DEMAND` and `Barely busy` for `LOW_GPU_UTILIZATION`.
- Settings keep their names so values files still work: `report.scope.underutilizedReasons` lists the reasons counted as barely used.
