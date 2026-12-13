# Unknown stays unknown at every input

Part of [the under-use formula review](README.md), 2026-12-07. Evidence labels are explained there.

The tool already handles request counts correctly. An incomplete count reads `≥ N`, and a model that was not scraped is `TRAFFIC_UNOBSERVED`, never `NO_REAL_DEMAND`. The new measures need the same discipline at five more points.

- **Missing capacity.** With no capacity row, U and over-provisioned GPU-hours read "capacity not measured", and only the idle-hour test applies. They never fall back to DCGM utilisation or power, and never show 0% or 100%.
- **Gaps and restarts.** vLLM counters reset to zero when an instance restarts ([vLLM metrics design](https://docs.vllm.ai/en/latest/design/metrics/)) *(published)*, so detect drops and changes in process start time, and never fill gaps with zeros. llm-d's own guide says: "If a series is absent, check the Prometheus target first rather than treating absence as zero" ([llm-d keda-epp](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/README.md)) *(published)*. With `--api-server-count > 1`, releases up to v0.34.0 publish no gauge samples until the first request ([vLLM PR #60001](https://github.com/vllm-project/vllm/pull/60001)) *(published)*. An absent gauge is unknown, which is another reason to prefer counters.
- **Metric names move.** `gpu_cache_usage_perc` was removed in v0.12.0 in favour of `kv_cache_usage_perc` ([vLLM PR #29330](https://github.com/vllm-project/vllm/pull/29330)), yet Red Hat AI Inference 3.4 still documents the old name ([Red Hat](https://docs.redhat.com/en/documentation/red_hat_ai_inference/3.4/html/vllm_server_arguments/vllm-metrics_server-arguments)) *(published)*.
  - Discover names from each pod's HELP and TYPE lines and keep a versioned mapping. Do the same for DCGM names across the 4.9.0 rename.
  - When `prompt_tokens_by_source` is absent, use `prompt_tokens_total − prompt_tokens_cached_total` on decode pods, with a flag.
  - When neither is present, prefill load is unknown.
- **Power coverage.** Count samples against the 2,880 expected per day at 30 s intervals, mark a window unknown below a coverage line, and flag missing power instead of letting the model read as in use.
- **Model type, role and attribution.**
  - Judge embedding models on prompt tokens. A model whose type cannot be determined gets an unknown U.
  - Treat P/D pods without a role label as aggregated.
  - Keep `user_attribution_unverified` on any verdict that rests on a handful of requests, until probe traffic can be filtered again.
