# Four hourly measures replace the 24-hour rule

Part of [the under-use formula review](README.md), 2026-12-07. Evidence labels are explained there.

Evaluate every measure below per deployment and per hour, from counters, and summarise per day with the busiest hour shown. The formulas are this report's synthesis of the published pieces above *(inferred)*. The thresholds are policy starting points to calibrate, not standards. The symbols are:

- **g:** GPUs per replica.
- **N(h):** replicas holding GPUs in hour h.
- **R(h):** real requests on decode and aggregated pods.
- **D(h):** output tokens/s on decode and aggregated pods. For embedding models and prefill pools, use prompt tokens/s computed locally instead.
- **C:** the measured capacity of one replica, in the same unit, at the model's SLO and production request shape.
- **L(h):** mean running requests, from Little's law.

| Measure | Formula | Line | Needs capacity? | Basis for the line |
|---|---|---|---|---|
| Idle hour | R(h) = 0 on a complete count, so g·N(h) GPU-hours are idle | exactly zero | No | NVIDIA's one-hour idle definition *(published)*, applied per hour |
| Load ratio | U(h) = D(h) / (N(h)·C); cross-check with L(h) / (N(h)·N_knee) | Under-used when the day's busiest hour has U < 0.10 | Yes | Policy *(inferred)*: Alibaba's pooled tail ran under about 7–10% of a dedicated instance's rate |
| Over-provisioned GPU-hours | N_need(h) = max(R_min, ceil(D_p95(h) / (ρ·C))); waste = max(0, N(h) − N_need(h))·g | ρ = 0.70 | Yes | WVA's scale-down boundary *(published, deprecated)*; Dynamo plans at 1.0 by default |
| Saturation guard | Requests waiting for capacity, p95 KV usage ≥ 0.8, any preemption, or SLO attainment < 90% | Any of these makes the hour in use, never waste | No | llm-d router defaults and DistServe's 90% *(published)* |

**The idle hour** turns `NO_REAL_DEMAND` from a daily verdict into GPU-hours. A model used for two hours a day contributes 22·g idle GPU-hours instead of nothing. A sleeping vLLM engine (`vllm:engine_sleep_state` with `awake` = 0) still holds its GPUs ([vLLM loggers.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/loggers.py)) and should be reported as its own state.

**The load ratio** works in output tokens because the capacity is benchmarked at the production input/output mix, so the cost of prefill is already inside C. Never add prompt and output tokens and divide by one tokens/s figure: prefill is compute-bound and far cheaper per token than decode ([Splitwise](https://arxiv.org/html/2311.18677)) *(published)*.

Under llm-d prefill/decode (P/D) disaggregation, every request lands on a decode pod, and a remote prefill is a separate vLLM request with `max_tokens=1` on a prefill pod ([llm-d disaggregation](https://github.com/llm-d/llm-d-inference-scheduler/blob/main/docs/disaggregation.md)) *(published)*. Skipping prefill pods for requests, as the tool does now, is therefore correct. But a prefill pool needs its own U from locally computed prompt tokens, because it sits idle whenever prompts fall below the decider's thresholds *(inferred)*. Raw `prompt_tokens_total` summed across roles counts every disaggregated prompt twice. The `local_compute` source does not ([vLLM stats.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/stats.py)) *(published)*.

"Under-used" is a daily flag for the "to check" group, not a GPU-hour charge. It names candidates for pooling, a MIG slice, a smaller GPU or scale to zero.

**Over-provisioned GPU-hours** count whole replicas, so they remain physical GPU counts and fit the ledger rule. Sizing on the 95th-percentile minute within the hour (D_p95) protects bursty models. The floor R_min is the minimum replica count the owner declares. When U is low, report the floor's GPU-hours as "held for availability", a visible choice for managers, rather than hiding them or calling them waste.

**Hardware evidence** corroborates U but never overrules it. There are three sources:

- vLLM's opt-in `--enable-mfu-metrics` counters give bandwidth use: `rate(vllm:estimated_read_bytes_per_gpu_total) + rate(vllm:estimated_write_bytes_per_gpu_total)`, divided by HBM peak ([vLLM perf.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/perf.py)) *(published)*. These are analytic estimates, and owners must enable them.
- `DRAM_ACTIVE` can be read against its practical ceiling of 0.8.
- Dynamic power can be computed as (P̄ − P_loaded_idle) / (P_limit − P_loaded_idle), with P̄ taken from the energy counter.

Where vLLM series reach Thanos, the PromQL below expresses the same arithmetic. In this tool, the engine computes it from the counters it reads through the pod proxy. `role` stands for the pod's `llm-d.ai/role` label, attached at read time, because vLLM metrics carry no role label. These queries are not production-verified.

```promql
# Real requests in the hour (decode and aggregated pods only)
sum by (namespace, model_name) (increase(vllm:request_success_total{role!="prefill"}[1h]))
# Decode load and its busiest minute within the hour
sum by (namespace, model_name) (rate(vllm:generation_tokens_total{role!="prefill"}[1h]))
quantile_over_time(0.95, sum by (namespace, model_name) (rate(vllm:generation_tokens_total{role!="prefill"}[1m]))[1h:1m])
# Prefill work actually computed (all roles; no cache hits, no P/D double count)
sum by (namespace, model_name) (rate(vllm:prompt_tokens_by_source_total{source="local_compute"}[1h]))
# Mean running requests (Little's law on a counter)
sum by (namespace, model_name) (rate(vllm:request_inference_time_seconds_sum[1h]))
# Saturation guards
max_over_time(sum by (namespace, model_name) (vllm:num_requests_waiting_by_reason{reason="capacity"})[1h:1m]) > 0
quantile_over_time(0.95, max by (namespace, model_name) (vllm:kv_cache_usage_perc)[1h:1m]) >= 0.8
sum by (namespace, model_name) (increase(vllm:num_preemptions_total[1h])) > 0
# TTFT attainment: use the bucket edge that equals the SLO in the deployed bucket set
sum by (namespace, model_name) (increase(vllm:time_to_first_token_seconds_bucket{le="2.0"}[1h]))
  / sum by (namespace, model_name) (increase(vllm:time_to_first_token_seconds_count[1h]))
```
