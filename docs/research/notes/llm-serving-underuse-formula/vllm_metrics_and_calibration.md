# vLLM load metrics (V1, 2025-2026) and per-model, per-GPU capacity calibration

Research date: 2026-12-07. The newest vLLM release is v0.34.0 (2026-11-16); the source below was read from `main` on 2026-12-07, after v0.34.0. The newest llm-d release is v1.1.0 (2026-12-07). Release dates come from [vLLM releases](https://github.com/vllm-project/vllm/releases) and [llm-d releases](https://github.com/llm-d/llm-d/releases). Where a fact comes from reading source code rather than documentation, it is marked "(source)".

## 1. Which vLLM V1 metrics measure load, and what do they mean (types, labels, exposed names)?

### Takeaway
Every vLLM V1 metric carries the labels `model_name` (the served model name) and `engine` (the data-parallel engine index). For "is it busy?" the most useful series are the gauges `vllm:num_requests_running`, `vllm:num_requests_waiting` and `vllm:kv_cache_usage_perc` (a 0-1 fraction); the counters `vllm:prompt_tokens_total`, `vllm:generation_tokens_total` and `vllm:request_success_total{finished_reason}`; and the `*_seconds` histograms, whose `_sum` counters give average concurrency without depending on when a gauge was sampled. Newer metrics also matter: `num_requests_waiting_by_reason`, `prompt_tokens_by_source`, `engine_sleep_state`, and the opt-in MFU counters `estimated_flops_per_gpu_total` and `estimated_*_bytes_per_gpu_total`.

### Cited Findings
**Labels**
- In `PrometheusStatLogger`, `labelnames = ["model_name", "engine"]`. `model_name` is `vllm_config.model_config.served_model_name` and `engine` is `str(idx)` for each engine index (one per data-parallel engine handled by this front end) (source) — [loggers.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/loggers.py)
- The design doc says "we add a `model_name` label to every metric which includes the name of the model served by that instance". Metrics are now collected in the API server process, and "multiprocess mode is only used when `--api-server-count > 1`". In that mode the built-in Python and process metrics are not exposed — [vLLM metrics design doc](https://docs.vllm.ai/en/latest/design/metrics/)
- Counters are exposed with a `_total` suffix ("When exposing the time series for counter, a `_total` suffix will be added"), and they "generally reset to zero when the vLLM instance restarts" — [vLLM metrics design doc](https://docs.vllm.ai/en/latest/design/metrics/)

**Scheduler-state gauges** (all labelled `model_name`, `engine`) (source) — [loggers.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/loggers.py)
- `vllm:num_requests_running` (Gauge): "Number of requests in model execution batches."
- `vllm:num_requests_waiting` (Gauge): "Number of requests waiting to be processed."
- `vllm:num_requests_waiting_by_reason{reason}` (Gauge): reason values are `capacity` ("waiting for scheduling capacity") and `deferred` ("deferred by transient constraints (LoRA budget, KV transfer, blocked status)"). "Sum of all reasons equals vllm:num_requests_waiting."
- `vllm:num_requests_kv_fetch_by_stage{stage}` (Gauge): stage values are `waiting_to_start`, `in_progress` and `completed_waiting`. It is registered only when a KV connector is configured, for example on a P/D decode pod. It was added by PR #58874 (merged 2026-10-02) and first released in v0.32.0 — [PR #58874](https://github.com/vllm-project/vllm/pull/58874)
- `vllm:engine_sleep_state{sleep_state}` (Gauge): "awake = 0 means engine is sleeping; awake = 1 means engine is awake; weights_offloaded = 1 means sleep level 1; discard_all = 1 means sleep level 2."
- `vllm:kv_cache_usage_perc` (Gauge): "KV-cache usage. 1 means 100 percent usage." It is a 0-1 fraction, not 0-100.
- Gotcha: with `--api-server-count > 1`, before PR #60001 the gauges `num_requests_running`, `num_requests_waiting`, `num_requests_waiting_by_reason` and `kv_cache_usage_perc` "have no samples until the first request". The fix makes an idle engine report 0 from startup. It was merged 2026-11-11 and is not in v0.34.0 (checked by comparing commits), so it should first ship in the release after v0.34.0 — [PR #60001](https://github.com/vllm-project/vllm/pull/60001)

**Token and request counters** (exposed as `<name>_total`) (source) — [loggers.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/loggers.py)
- `vllm:prompt_tokens`: "Number of prefill tokens processed." It counts all prompt tokens, including ones served from cache.
- `vllm:prompt_tokens_by_source{source}`: the sources are `local_compute`, `local_cache_hit` and `external_kv_transfer`. The code comment says "computed + local_cache_hit + external_kv_transfer = total" and "local_cache_hit + external_kv_transfer = cached_tokens" (source) — [stats.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/stats.py)
- `vllm:prompt_tokens_cached` ("local + external"), and `vllm:prompt_tokens_cached_by_source{source}` with sources `device`, `host`, `p2p`, `disk` and `external_unspecified` — [cache_hit_source.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/cache_hit_source.py)
- `vllm:generation_tokens`: "Number of generation tokens processed."
- `vllm:request_success{finished_reason}`: "Count of successfully processed requests." One series is created for every `FinishReason`: `stop`, `length`, `abort`, `error` and `repetition`. So, despite its name, it includes aborted and errored requests. `length` means "max_tokens was consumed, or max_model_len was reached" — [loggers.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/loggers.py), [v1/engine/__init__.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/engine/__init__.py)
- `vllm:num_preemptions`: "Cumulative number of preemption from the engine."
- `vllm:prefix_cache_queries` and `vllm:prefix_cache_hits` count tokens. `vllm:external_prefix_cache_queries` and `vllm:external_prefix_cache_hits` count tokens shared across instances through a KV connector. `vllm:mm_cache_queries` and `vllm:mm_cache_hits` count multimodal items.
- `vllm:admission_rejections{reason}` is labelled `model_name` and `reason` only, with no `engine` label: "Number of admission attempts rejected by a queue limit, by reason."
- Other counters: `vllm:corrupted_requests` (NaNs in logits) and `vllm:watermark_requests{status}`.

**Histograms** (exposed as `_bucket`, `_sum` and `_count`; all labelled `model_name`, `engine`) (source) — [loggers.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/loggers.py)
- `vllm:time_to_first_token_seconds`. The doc says TTFT is measured from the front end's `arrival_time`, which "starts when tokenization begins" — [design doc](https://docs.vllm.ai/en/latest/design/metrics/)
- `vllm:inter_token_latency_seconds` measures the time between successive `NEW_TOKENS` events (one timestamp per engine iteration). `vllm:request_time_per_output_token_seconds` is a per-request value, "(end-to-end latency - TTFT) / (number of output tokens - 1)", recorded as 0 when a request has one output token or none — [design doc](https://docs.vllm.ai/en/latest/design/metrics/)
- `vllm:e2e_request_latency_seconds` runs from front-end arrival to the final token. Its sibling histograms are `vllm:request_queue_time_seconds` (WAITING phase), `vllm:request_inference_time_seconds` (RUNNING phase), `vllm:request_prefill_time_seconds` and `vllm:request_decode_time_seconds`. The design doc defines the phases: queue runs from QUEUED to the latest SCHEDULED, prefill from SCHEDULED to the first NEW_TOKENS, decode from the first to the last NEW_TOKENS, and inference from SCHEDULED to the last NEW_TOKENS — [design doc](https://docs.vllm.ai/en/latest/design/metrics/)
- `vllm:request_prompt_tokens` and `vllm:request_generation_tokens` are per-request token-length distributions (no content). Related histograms are `vllm:request_prefill_kv_computed_tokens` ("new KV tokens computed during prefill (excluding cached tokens)"), `vllm:request_max_num_generation_tokens`, `vllm:request_params_n`, `vllm:request_params_max_tokens` and `vllm:request_num_preemptions`.
- `vllm:iteration_tokens_total` is a histogram of "number of tokens per engine_step". Its own name ends in `_total`.
- With `--kv-cache-metrics` (sampled, default 1% of blocks) three more histograms appear: `vllm:kv_block_lifetime_seconds`, `vllm:kv_block_idle_before_evict_seconds` and `vllm:kv_block_reuse_gap_seconds` — [observability.py](https://github.com/vllm-project/vllm/blob/main/vllm/config/observability.py)
- Default buckets in `main`: TTFT runs 0.001 … 2560 s (densest below 1 s), ITL 0.01 … 80 s, request latency 0.3 … 7680 s, and iteration tokens 1 … 16384 in powers of two. They can be overridden with `custom_histogram_buckets` — [buckets.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/buckets.py), [observability.py](https://github.com/vllm-project/vllm/blob/main/vllm/config/observability.py)

**Hardware-efficiency counters (opt-in)**
- `vllm:estimated_flops_per_gpu_total` ("for Model Flops Utilization calculations"), plus `vllm:estimated_read_bytes_per_gpu_total` and `vllm:estimated_write_bytes_per_gpu_total`. The docstring gives the queries `rate(vllm:estimated_flops_per_gpu_total[1m]) / 1e12` (TFLOPS) and `(rate(read)+rate(write))/1e9` (GB/s). They are enabled by `enable_mfu_metrics` (default `False`) — [perf.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/perf.py), [observability.py](https://github.com/vllm-project/vllm/blob/main/vllm/config/observability.py)
- PR #55624 (2026-09-14) added support for sliding-window and hybrid layers to the MFU/MBU estimate — [PR search result #55624](https://github.com/vllm-project/vllm/pull/55624)

**Other**
- Speculative decoding adds `vllm:spec_decode_num_accepted_tokens_per_pos` and `vllm:spec_decode_num_verified_tokens_per_pos`, among others — [spec_decode/metrics.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/spec_decode/metrics.py)
- `vllm:cache_config_info` and `vllm:lora_requests_info` are info-style gauges — [loggers.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/loggers.py)

### Inferences
- `vllm:iteration_tokens_total` is a histogram, so it is scraped as `vllm:iteration_tokens_total_bucket`, `_sum` and `_count`. It is not a counter called `..._total`, which is a common PromQL mistake. This follows from prometheus_client's naming; I did not check it against a live `/metrics`.
- `rate(vllm:request_inference_time_seconds_sum[w])` equals the average number of requests in the RUNNING phase over the window (Little's law). `rate(vllm:e2e_request_latency_seconds_sum[w])` equals the average number of requests in flight, including queued ones. Both are counters, so unlike a gauge they do not depend on scrape timing. Their caveat is that a request's whole duration is booked when it finishes.
- `num_requests_running` is a batch-occupancy measure: requests admitted to the running batch, including ones in prefill. It is not a measure of GPU busy time. A batch of 1 and a batch of 200 both register as "busy".
- Data parallelism (`--data-parallel-size > 1`) produces one series per `engine` value inside a single pod. Always `sum by (...)` over `engine` (and over `pod`) before comparing with capacity.
- A sleeping engine (`engine_sleep_state{sleep_state="awake"} == 0`) still holds its GPU allocation in Kubernetes. Treat it as its own state, not as "idle but ready".

### Gaps
- I did not confirm on a live server whether `num_requests_running` and `kv_cache_usage_perc` drop to exactly 0 when idle with one API server. PR #60001 says an idle engine reports 0 with the fix in multi-API-server mode, and that one API server already behaved that way, but I did not test it.
- I found no doc guaranteeing that the `engine` label stays stable across restarts, or how external data-parallel load balancing (one engine per pod) labels it. Presumably `engine="0"` in each pod; not verified.

## 2. What was renamed, deprecated or removed in V1, and when?

### Takeaway
The `gpu_`-prefixed metrics were renamed in mid-2025 and removed in v0.12.0: `vllm:gpu_cache_usage_perc` became `vllm:kv_cache_usage_perc`, and `vllm:gpu_prefix_cache_{queries,hits}` became `vllm:prefix_cache_{queries,hits}`. `vllm:time_per_output_token_seconds` was renamed to `vllm:inter_token_latency_seconds` and removed in v0.15.0. Swap-era metrics such as `num_requests_swapped` and `cpu_cache_usage_perc` were deprecated in 0.8. Under the policy, a metric is deprecated in X.Y, hidden in X.Y+1 (re-enabled with `--show-hidden-metrics-for-version=X.Y`), and removed in X.Y+2.

### Cited Findings
- Policy, quoted in PR #29330: "when metrics are deprecated in version X.Y, they are hidden in version X.Y+1 but can be re-enabled using the --show-hidden-metrics-for-version=X.Y escape hatch, and are then removed in version X.Y+2" — [PR #29330](https://github.com/vllm-project/vllm/pull/29330). The config field is `show_hidden_metrics_for_version` — [observability.py](https://github.com/vllm-project/vllm/blob/main/vllm/config/observability.py)
- PR #18354 (merged 2025-06-14; first tag containing it is v0.9.2) "Deprecate metrics with gpu_ prefix for non GPU specific metrics". It deprecated `gpu_cache_usage`, `gpu_prefix_cache_queries` and `gpu_prefix_cache_hits` and introduced `kv_cache_usage`, `prefix_cache_queries` and `prefix_cache_hits` — [PR #18354](https://github.com/vllm-project/vllm/pull/18354)
- PR #24245 (merged 2025-09-16; first tag v0.11.0, released 2025-10-02) "Hide deprecated metrics with gpu_ prefix" — [PR #24245](https://github.com/vllm-project/vllm/pull/24245)
- PR #29330 (merged 2025-11-25; first tag v0.12.0, released 2025-12-03) removed `vllm:gpu_cache_usage_perc`, `vllm:gpu_prefix_cache_queries` and `vllm:gpu_prefix_cache_hits`, and hid `vllm:time_per_output_token_seconds` — [PR #29330](https://github.com/vllm-project/vllm/pull/29330), [PR #33323](https://github.com/vllm-project/vllm/pull/33323)
- PR #32661 (merged 2026-01-20; first tag v0.15.0, released 2026-01-29): "completes the removal of the deprecated `vllm:time_per_output_token_seconds` metric that was deprecated in v0.11, hidden in v0.12, and scheduled for removal in v0.13". The replacement, `vllm:inter_token_latency_seconds`, "has identical functionality and buckets". `vllm:request_time_per_output_token_seconds` is a different, per-request metric and was kept — [PR #32661](https://github.com/vllm-project/vllm/pull/32661)
- From the v0.8 era: "Deprecated in 0.8 - KV cache offloading is not used in V1" for `vllm:num_requests_swapped`. The design doc says `num_requests_swapped` and `cpu_cache_usage_perc` belong to a "swapped" preemption mode that is "no longer relevant in v1". `vllm:avg_prompt_throughput_toks_per_s` was removed in PR #12383. The prefix-cache hit-rate gauge was replaced by queries and hits counters — [PR #14695](https://github.com/vllm-project/vllm/pull/14695), [design doc](https://docs.vllm.ai/en/latest/design/metrics/)
- The design doc suggests `vllm:time_in_queue_requests` duplicates `vllm:request_queue_time_seconds` and should be deprecated. `vllm:tokens_total` was "apparently never implemented" — [design doc](https://docs.vllm.ai/en/latest/design/metrics/)
- As of `main` on 2026-12-07, `loggers.py` defines `show_hidden_metrics` but I found no metric currently gated behind it in that file (source). PR #67535 (2026-12-03) deprecates a KV-offload "sync delay histogram", so a new deprecation cycle is under way for KV-offload metrics — [loggers.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/loggers.py), [PR #67535](https://github.com/vllm-project/vllm/pull/67535)

### Inferences
- For a fleet that mixes vLLM versions, write queries as `vllm:kv_cache_usage_perc or vllm:gpu_cache_usage_perc` only if a pod runs a version older than v0.12. In anything from v0.12 on, only `kv_cache_usage_perc` exists. Likewise, `inter_token_latency_seconds` exists from v0.11 on and `time_per_output_token_seconds` is gone from v0.15.
- Following the ADR rule against hard-coding names, the mapping should be versioned by vLLM version and discovered from `/metrics` HELP/TYPE lines at runtime.

### Gaps
- I did not find the exact PR or version that first introduced `num_requests_waiting_by_reason`, `prompt_tokens_by_source`, `engine_sleep_state` or the MFU counters. Only their presence in `main` (after v0.34.0) is confirmed. Check `/metrics` on the deployed version.
- The PR that deprecated `time_per_output_token_seconds` (#24110, cited as the reference) was not opened.

## 3. How does llm-d prefill/decode (P/D) disaggregation change which pods to count?

### Takeaway
In llm-d, every request lands on a decode pod. A remote prefill is optional, decided per request; when it happens, the decode pod's sidecar sends the prompt to a prefill pod as a separate vLLM request with `max_tokens=1`. As a result, the prefill pod counts one more request and one extra generated token per disaggregated request, and the decode pod counts the same prompt's tokens again under `prompt_tokens_by_source{source="external_kv_transfer"}`. Count requests, generated tokens and end-to-end latency on decode-role pods only. Count prompt compute as `local_compute` tokens across both roles.

### Cited Findings
- P/D flow in llm-d: the scheduler (EPP) runs "1. **Decode**: always runs first, selects a decode pod; 2. **Prefill** (optional): the PD decider evaluates prompt length and prefix-cache hit; if disaggregation is warranted, a prefill pod is selected". On the decode worker, "If `x-llm-d-prefiller-host-port` header doesn't exist → runs both stages locally". The sequence diagram reads: "DS->>P: Remote Prefill with prompt(max_tokens=1)", then "Request is sent to the Decode Worker (vLLM) with remote_prefill true … Read kv-cache … run decode". The response flows "decode sidecar → Envoy → EPP → User" — [llm-d-inference-scheduler docs/disaggregation.md](https://github.com/llm-d/llm-d-inference-scheduler/blob/main/docs/disaggregation.md)
- The `prefix-based-pd-decider` uses `promptTokens` (prompts shorter than this "run locally on the decode worker without remote prefill") and `nonCachedTokens` (the non-cached suffix length at which disaggregation triggers) — [disaggregation.md](https://github.com/llm-d/llm-d-inference-scheduler/blob/main/docs/disaggregation.md)
- The role label key is `llm-d.ai/role`. Its values are `decode`, `prefill`, `encode`, `prefill-decode`, `encode-prefill` and `encode-prefill-decode` — [roles.go](https://github.com/llm-d/llm-d-inference-scheduler/blob/main/pkg/epp/framework/plugins/scheduling/filter/bylabel/roles.go)
- vLLM metrics carry no role label. Google Cloud's llm-d PodMonitoring copies the pod label `llm-d.ai/role` into a metric label `role` (example values `prefill` and `decode`), scraping port 8000 at `/metrics`. Its dashboards for llm-d v0.8.0 and later use `llm_d_epp_*` metrics; older versions used `inference_objective_*` — [Google Cloud Managed Prometheus: llm-d](https://docs.cloud.google.com/stackdriver/docs/managed-prometheus/exporters/llm-d)
- Datadog's llm-d integration also maps `llm-d.ai/role` to an `llm_d_role` tag and documents a P/D sidecar that exports per-stage latency metrics (from a search-result summary; page not opened) — [Datadog llm-d](https://docs.datadoghq.com/integrations/llm-d/)
- The P/D sidecar can serve its own Prometheus `/metrics` with `--metrics-port` (default `0`, disabled) — [disaggregation.md](https://github.com/llm-d/llm-d-inference-scheduler/blob/main/docs/disaggregation.md)
- On the decode side, requests waiting for KV from the prefiller show up in `vllm:num_requests_waiting_by_reason{reason="deferred"}` and, since v0.32.0, in `vllm:num_requests_kv_fetch_by_stage{stage}` — [PR #58874](https://github.com/vllm-project/vllm/pull/58874)
- `prompt_tokens_by_source` splits prompt tokens into `local_compute`, `local_cache_hit` and `external_kv_transfer`, which together equal the total (source) — [stats.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/stats.py)
- Red Hat OpenShift AI's llm-d dashboards separate prefill and decode phase latency. Their guidance: high TTFT with normal ITL points to a prefill bottleneck, and the reverse to a decode bottleneck (from a search-result summary) — [Red Hat blog: llm-d observability in OpenShift AI 3.0](https://www.redhat.com/en/blog/tokens-caches-how-llm-d-improves-llm-observability-red-hat-openshift-ai-3.0)

### Inferences
- **User requests:** `sum(rate(vllm:request_success_total{role=~"decode|prefill-decode"}[w]))`. Prefill pods' `request_success` (mostly `finished_reason="length"`, because `max_tokens=1`) are internal sub-requests and must be excluded.
- **Generated tokens:** decode-role pods only. Prefill pods add one token per remote prefill.
- **Prompt compute actually done:** `prompt_tokens_by_source_total{source="local_compute"}` summed over all roles. Short prompts are prefilled locally on decode pods, and long ones on prefill pods. Summing raw `vllm:prompt_tokens_total` across roles double-counts every disaggregated prompt, because the decode pod's copy arrives as `external_kv_transfer`.
- **Latency:** user-facing TTFT and e2e latency come from the decode pod's histograms. The decode pod receives the request first, so its arrival time includes the remote prefill. Prefill pods' TTFT is the prefill-only latency. This follows from the flow above; I did not verify it against a live P/D deployment.
- **Underuse:** judge it per role. Prefill pods should be compared with prefill capacity (prompt tokens/s) and decode pods with decode capacity (output tokens/s or concurrency). A prefill pool can sit idle when most prompts are under the `promptTokens` or `nonCachedTokens` thresholds and therefore never leave the decode pod.
- When scraping through the kube API pod proxy (no Prometheus relabeling), read the pod's `llm-d.ai/role` label from the Pod object and attach it yourself. Pods without the label are aggregated (both stages local).

### Gaps
- I did not find an llm-d document that explicitly states which vLLM counters to sum across roles. The rules above are derived from the request flow and the vLLM source.
- I did not confirm whether the prefill pod's vLLM `request_success` uses `finished_reason="length"` for remote-decode requests, or whether NIXL-connector code paths change the accounting.
- The names and semantics of the llm-d P/D sidecar's own metrics (in the repo's `docs/metrics.md`) were not opened.

## 4. PromQL recipes for an "is this served model under-used?" rule

### Takeaway
Aggregate first (sum over `engine` and `pod`, and filter by role for P/D), then take time statistics over 1-day or work-hours windows using subqueries. Prefer counters (`rate`, `increase`, histogram `_sum`) over sampled gauges: they cannot miss bursts that fall between scrapes. Compute percentiles from summed histogram buckets, never by averaging per-pod percentiles.

### Cited Findings
- Subquery syntax is `<instant_query>[<range>:<resolution>]`. `avg_over_time`, `quantile_over_time` and `max_over_time` accept a subquery range vector, and `hour()` and `day_of_week()` return the UTC hour and weekday (0 = Sunday) of the evaluation time — [Prometheus querying basics: subquery](https://prometheus.io/docs/prometheus/latest/querying/basics/#subquery), [Prometheus functions](https://prometheus.io/docs/prometheus/latest/querying/functions/)
- vLLM's own docstring suggests `rate(vllm:estimated_flops_per_gpu_total[1m]) / 1e12` for TFLOPS — [perf.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/perf.py)
- The design doc recommends exposing counters rather than a hit-rate gauge "so users can choose the window" — [design doc](https://docs.vllm.ai/en/latest/design/metrics/)

### Inferences
All the recipes below are my own constructions; they are not taken from a source. `G` = `namespace, model_name` (add `role` for P/D). The vLLM labels give no deployment name, so join to kube-state-metrics or use the pod's owner when scraping directly.

```promql
# Output tokens/s per model (decode pods only under P/D)
sum by (namespace, model_name) (rate(vllm:generation_tokens_total[5m]))

# Prompt tokens actually computed/s (no cache hits, no P/D double count)
sum by (namespace, model_name) (rate(vllm:prompt_tokens_by_source_total{source="local_compute"}[5m]))

# Duty cycle over 1 day, gauge-based: share of 30 s samples with >=1 running request
avg_over_time((sum by (namespace, model_name) (vllm:num_requests_running) > bool 0)[1d:30s])

# Duty cycle over 1 day, counter-based (catches bursts between scrapes): share of minutes with any output token
avg_over_time((sum by (namespace, model_name) (increase(vllm:generation_tokens_total[1m])) > bool 0)[1d:1m])

# Average concurrency over 1 day: gauge mean, and counter-based (Little's law: running-phase seconds per wall second)
avg_over_time(sum by (namespace, model_name) (vllm:num_requests_running)[1d:1m])
sum by (namespace, model_name) (rate(vllm:request_inference_time_seconds_sum[1d]))

# p95 of concurrency across the day (load profile, not latency)
quantile_over_time(0.95, sum by (namespace, model_name) (vllm:num_requests_running)[1d:1m])

# p95 TTFT / ITL over a day: sum the buckets first, then take the quantile
histogram_quantile(0.95, sum by (le, namespace, model_name) (increase(vllm:time_to_first_token_seconds_bucket[1d])))
histogram_quantile(0.95, sum by (le, namespace, model_name) (increase(vllm:inter_token_latency_seconds_bucket[1d])))

# Work-hours only (UTC; shift for local time zone and DST). Example: 06:00-15:00 UTC, Sun-Thu (day_of_week 0..4)
avg_over_time(
  ( (sum by (namespace, model_name) (vllm:num_requests_running) > bool 0)
    and on() (hour() >= 6 and hour() < 15 and day_of_week() <= 4) )[7d:1m])

# Share of capacity: measured tokens/s divided by benchmarked capacity (capacity series loaded as a recording rule or info metric)
sum by (namespace, model_name) (rate(vllm:generation_tokens_total[1h]))
  / on (namespace, model_name) group_left ttv_model_capacity_output_tokens_per_s

# Saturation guards (the opposite of underuse): queueing and KV pressure
sum by (namespace, model_name) (vllm:num_requests_waiting_by_reason{reason="capacity"})
max by (namespace, model_name) (vllm:kv_cache_usage_perc)
sum by (namespace, model_name) (rate(vllm:num_preemptions_total[5m]))
```

- `> bool 0` turns the series into 0/1, so `avg_over_time` gives a fraction of time. The subquery resolution should be at least the scrape interval.
- In the work-hours query, `and on()` keeps only the points inside work hours, so the average is over work hours only. Prometheus has no time-zone support: either encode a UTC offset (it shifts with DST) or compute the windows in the application's SQL layer.
- A gauge-based duty cycle misses requests shorter than the scrape interval. The counter-based version can overstate busy time: one token in a minute marks the whole minute busy. Report both, or use `rate(request_inference_time_seconds_sum)` (average running requests) as the main "work" number.
- A single model running 1 request at a time looks 100% "busy" by duty cycle yet may use a few percent of its throughput capacity. An underuse rule therefore needs both a time-based measure (duty cycle) and a work-based one (tokens/s ÷ capacity, or average concurrency ÷ the concurrency that saturates at the SLO).
- Counter resets on pod restart are handled by `rate`/`increase`. A custom scraper that reads `/metrics` directly through the kube API pod proxy must detect resets itself (the value drops, or the process start time changes) and must not fill gaps with zeros (missing scrape = unknown).

### Gaps
- I did not test these queries against a live Thanos in this session. They are not production-verified.

## 5. How do you benchmark a model's capacity on a GPU at a latency SLO?

### Takeaway
Capacity = the highest load (concurrency or request rate) at which a chosen p95 TTFT and ITL/TPOT SLO still holds, for a given model, GPU type, precision, TP/PP/DP layout, vLLM version and request-length shape. Measure it with a load sweep against the actual deployment:
- `vllm bench sweep serve_workload` plus `plot_pareto`
- GuideLLM `--profile kind=sweep`
- AIPerf's `max-concurrency-under-sla` or `max-throughput-ttft-sla` recipes
- inference-perf with goodput constraints
- llm-d-benchmark, which runs these harnesses on Kubernetes

Normalise to tokens/s per GPU by dividing by TP×PP×DP.

### Cited Findings
**vLLM bench**
- `vllm bench serve` takes `--request-rate`, `--max-concurrency`, `--burstiness`, `--ramp-up-strategy`, `--percentile-metrics` and `--metric-percentiles`, plus `--goodput` (SLOs as "KEY:VALUE" pairs in ms with keys `ttft`, `tpot`, `e2el`, citing DistServe). It reports `request_goodput`, `output_throughput`, `total_token_throughput` and `max_concurrent_requests` (source) — [vllm/benchmarks/serve.py](https://github.com/vllm-project/vllm/blob/main/vllm/benchmarks/serve.py)
- `vllm bench sweep serve` starts `vllm serve` and loops `vllm bench serve` over server parameter grids (for example `max_num_seqs` and `max_num_batched_tokens`) and bench grids (input/output lengths). It runs 3 runs by default and resets caches between runs. `vllm bench sweep serve_workload` "explores different workload levels in order to find the tradeoff between latency and throughput": first serial, then all at once, then intermediate points. "`--workload-var max_concurrency` produces more reliable results because it directly controls the workload imposed on the vLLM engine." `vllm bench sweep plot_pareto` plots tokens/s/user against tokens/s/GPU, where "gpu_count is TP×PP*DP" — [vLLM docs: Parameter Sweeps](https://github.com/vllm-project/vllm/blob/main/docs/benchmarking/sweeps.md)
- The vLLM docs point to GuideLLM for single-configuration runs: "an established performance benchmarking framework … more flexible than `vllm bench serve` in terms of dataset loading, request formatting, and workload patterns" — [sweeps.md](https://github.com/vllm-project/vllm/blob/main/docs/benchmarking/sweeps.md)

**GuideLLM** (v0.8.1, 2026-10-08)
- It describes itself as an "SLO-aware Benchmarking and Evaluation Platform" with profiles `synchronous`, `concurrent`, `users`, `throughput`, `constant`, `poisson` and `sweep`. `--profile kind=sweep` "identifies the maximum performance and maximum rates for the model". It supports synthetic data (`--data kind=synthetic_text,prompt_tokens=256,output_tokens=128`), warmup and cooldown, and `--constraint kind=over_saturation` (over-saturation detection). Built-in scenarios include `rhaiis/concurrent-1k-1k-equal` — [GuideLLM README](https://github.com/vllm-project/guidellm), [releases](https://github.com/vllm-project/guidellm/releases)

**inference-perf** (Kubernetes SIG; v0.7.1, 2026-11-28)
- It supports constant, Poisson and concurrent load; "Multi-Stage Runs"; "Automatic Saturation Detection … via sweeps"; and verified vLLM, SGLang and TGI support. Goodput constraints `ttft`, `tpot`, `itl`, `ntpot` and `request_latency` (in seconds) are set under `report.goodput.constraints`, with outputs `request_goodput`, `output_token_goodput` and `goodput_percentage`. It always emits llm-d-benchmark "BR0.2" reports — [inference-perf README](https://github.com/kubernetes-sigs/inference-perf), [goodput.md](https://github.com/kubernetes-sigs/inference-perf/blob/main/docs/goodput.md)

**llm-d-benchmark** (v1.0.0, 2026-10-16)
- It offers "Structured experiments: Built-in Design of Experiments (DoE)" for sweeps across infrastructure and workload, and "Multiple harnesses: Swap between inference-perf, guidellm, vllm-benchmark, and others with a CLI flag (`-l`)" — [llm-d-benchmark README](https://github.com/llm-d/llm-d-benchmark)

**NVIDIA AIPerf** (v0.14.0, 2026-11-20)
- GenAI-Perf is deprecated: "genai-perf is being deprecated. Please migrate to AIPerf" — [perf_analyzer README](https://github.com/triton-inference-server/perf_analyzer)
- AIPerf offers concurrency and request-rate modes, trace replay, goodput, DCGM GPU telemetry, and Prometheus server-metrics collection. Its search recipes include `max-concurrency-under-sla` ("Find the largest concurrency at which every configured SLA filter passes", with `--ttft-sla-ms`, `--tpot-sla-ms`, `--e2e-sla-ms` and `--error-rate-sla`), `max-throughput-ttft-sla` (Bayesian optimisation over concurrency 1-1000 under p95 TTFT) and `pareto-sweep` — [AIPerf README](https://github.com/ai-dynamo/aiperf), [search-recipes.md](https://github.com/ai-dynamo/aiperf/blob/main/docs/sweeping/search-recipes.md)
- NVIDIA NIM LLM docs (v2.0.0) call AIPerf "NVIDIA's recommended benchmarking tool for generative AI inference" — [NIM benchmarking](https://docs.nvidia.com/nim/benchmarking/llm/latest/performance.html)

**Reference SLO classes (MLPerf Inference rules)**
- Llama3.1-8B: Conversational TTFT/TPOT 2000 ms/100 ms, Interactive 500 ms/30 ms.
- Llama2-70b: 2000 ms/200 ms and 450 ms/40 ms.
- Llama3.1-405B: Server 6000 ms/175 ms, Interactive 4500 ms/80 ms.
- DeepSeek-r1: Server 2000 ms/80 ms, Interactive 1500 ms/15 ms.
- GPT-OSS-120B: Server 3000 ms/80 ms, Interactive 2000 ms/20 ms.
- Mixtral-8x7B: 2000 ms/200 ms.

Source: [MLCommons inference_rules.adoc](https://github.com/mlcommons/inference_policies/blob/master/inference_rules.adoc)

### Inferences
Suggested method, combining the sources above:
1. Take the workload shape from production without reading content. Use the `vllm:request_prompt_tokens` and `vllm:request_generation_tokens` histograms and the prefix-cache hit ratio to choose synthetic input/output lengths (GuideLLM `synthetic_text`, or the `vllm bench` random dataset). Synthetic data also avoids dataset downloads on an air-gapped site; the tool images still need to be mirrored.
2. Fix the SLO per model class. MLPerf's conversational and interactive pairs are reasonable published defaults.
3. Sweep concurrency from 1 to saturation against one replica, on the target GPU type, with production vLLM flags (precision, TP, `max_num_seqs`, `max_num_batched_tokens`, prefix caching).
4. Capacity = the output tokens/s (and the matching concurrency) at the last point where p95 TTFT and p95 ITL/TPOT meet the SLO, which is the goodput knee.
5. Store it per GPU (÷ TP×PP×DP) as a versioned row keyed by (model, GPU, precision, TP/PP/DP, vLLM version, ISL/OSL shape, SLO), labelled `lab-tested`.
6. For P/D, benchmark prefill capacity (prompt tokens/s at the TTFT SLO) and decode capacity (output tokens/s at the ITL SLO) per role.

Capacity depends heavily on the input/output shape: a long-prompt RAG workload and a short-prompt chat workload on the same GPU differ several-fold. Calibrate one capacity per model *and* traffic shape, and recheck when the prod length histograms drift.

### Gaps
- I did not open GuideLLM's or inference-perf's documentation for exactly how the sweep picks its rate points or how the over-saturation constraint decides; only the READMEs.
- Read-only rule: running these benchmarks needs a load-test window on a serving deployment, which is a write-like action under the project's rules. It is the user's call (lab cluster or approved window).

## 6. Published capacity numbers to use as defaults before measuring

### Takeaway
Few vendor-neutral, vLLM-specific per-GPU numbers at stated SLOs are published. The best one found: Llama-3.1-8B-Instruct FP8 on 1× H100 SXM with vLLM 0.10.0 (MLPerf v5.1, Red Hat) sustains about 5,100 tokens/s under the MLPerf Server SLO (TTFT 2 s / TPOT 100 ms), and about 5,800 tokens/s offline. For 70B-class models the only H100 figures found are MLPerf v4.0 TensorRT-LLM 8-GPU results for Llama 2 70B, around 21,800 tokens/s per 8× H100 (about 2,700 tokens/s per GPU) under 2 s / 200 ms, from a secondary source. Treat these as order-of-magnitude priors labelled `documented`, never as measured capacity.

### Cited Findings
- Red Hat MLPerf Inference v5.1 (published 2025-10-31), RedHatAI/Meta-Llama-3.1-8B-Instruct-FP8 on upstream vLLM 0.10.0, RHEL 9.6, single GPU:
  - 1× H100 SXM 80GB: Offline 5,777.08 tokens/s, Server 5,103.99 tokens/s
  - 1× L40S 48GB: Offline 1,642.22, Server 1,207.14
  - Dataset: a CNN-DailyMail subset, averaging 778 input and 73 output tokens. Autotuning gave 5-6% over hand-tuned settings on H100 Server.
  - [Red Hat blog](https://www.redhat.com/en/blog/efficient-and-reproducible-llm-inference-red-hat-mlperf-inference-v51-results)
- MLPerf Server and Interactive SLOs for these benchmarks: Llama3.1-8B 2000/100 ms and 500/30 ms; Llama2-70b 2000/200 ms and 450/40 ms — [MLCommons rules](https://github.com/mlcommons/inference_policies/blob/master/inference_rules.adoc)
- MLPerf v4.0 (March 2024), Llama 2 70B, TensorRT-LLM: H100 is reported at 21,806 (server) and 20,556 (offline) tokens/s, and H200 at 31,712 (server) and 29,526 (offline). Apparently these are 8-GPU system totals; the source does not say so explicitly. These figures come from a secondary report ([Yahoo/Tom's Hardware](https://www.yahoo.com/tech/nvidia-hopper-h200-breaks-mlperf-180543995.html)). NVIDIA's own v4.0 post gives only relative gains: H200 is "up to 28% better" than H100 at 700 W, and 43% (server) / 45% (offline) faster at 1,000 W — [NVIDIA technical blog, 2024-03-27](https://developer.nvidia.com/blog/nvidia-h200-tensor-core-gpus-and-nvidia-tensorrt-llm-set-mlperf-llm-inference-records)
- Later H200 8-GPU Llama 2 70B results: v4.1 32,790 server / 34,864 offline tokens/s (1,000 W); v5.0 33,072 / 34,988. These are from search-result summaries of NVIDIA blog posts, not opened — [NVIDIA MLPerf v4.1 blog](https://developer.nvidia.com/blog/nvidia-blackwell-platform-sets-new-llm-inference-records-in-mlperf-inference-v4-1), [NVIDIA MLPerf v5.0 blog](https://developer.nvidia.com/blog/nvidia-blackwell-delivers-massive-performance-leaps-in-mlperf-inference-v5-0)
- NVIDIA's current inference-performance page lists MLPerf v6.1 LLM results only for Blackwell and Rubin systems (VR200, GB300, GB200, B300, B200), with no H100 LLM rows — [NVIDIA AI inference performance](https://developer.nvidia.com/deep-learning-performance-training-inference/ai-inference)
- NVIDIA Dynamo's Llama-3.3-70B FP8 topology benchmark uses vLLM on H100/H200 with 8K input / 1K output tokens and 16 concurrent requests per GPU, comparing aggregated 4× TP4 with disaggregated layouts. It publishes a method but no result numbers (from a search-result summary) — [Dynamo Llama-3.3-70B topology benchmark](https://docs.nvidia.com/dynamo/benchmarks/llama-3-70b-topology)

### Inferences
- Rough priors per H100 at a conversational SLO:
  - About 5,000 output-dominated tokens/s for an 8B FP8 model with short outputs (MLPerf shape: 778 in / 73 out).
  - About 2,500-3,000 tokens/s per GPU for a 70B model on an 8-GPU TensorRT-LLM node.
  - Expect vLLM BF16 to be lower, and long-output or long-context shapes to differ a lot.
  - Use these only to put a model in the "under-used" bucket provisionally, labelled `documented`.
- MLPerf "tokens/s" for LLMs is generally understood as generated tokens per second. I did not confirm this definition in the rules text, so verify it before comparing with `generation_tokens` rates.

### Gaps
- I found no primary source for vLLM Llama-3.x-70B per-GPU throughput on H100 at a stated SLO. The NIM performance page no longer publishes tables. The MLCommons results tables were not opened directly.
- I found no published capacity numbers for embedding or reranker models on H100.

## 7. Which metrics apply to embedding and reranker (pooling) models served by vLLM?

### Takeaway
Pooling requests (embed, score, rerank) go through the same V1 output processor and update the same iteration stats. For these models the load signals are `vllm:prompt_tokens_total` (input tokens/s), `vllm:request_success_total`, `vllm:e2e_request_latency_seconds`, `vllm:num_requests_running`/`waiting` and queue time. Generation-token, ITL and TPOT metrics carry no meaning. TTFT is effectively the time to the pooled output. Capacity should be expressed in input tokens/s or requests/s at a latency SLO.

### Cited Findings
- The output processor calls `_update_stats_from_output(...)` for every engine-core output before checking whether it carries `pooling_output`. `IterationStats.update_from_output` adds `len(output.new_token_ids)` to generation tokens, and on the first (prefill) step records TTFT from `arrival_time` and the prompt-token stats (source) — [output_processor.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/engine/output_processor.py), [stats.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/stats.py)
- TPOT is recorded as zero for requests with one or fewer output tokens — [design doc](https://docs.vllm.ai/en/latest/design/metrics/)

### Inferences
- For pooling outputs `new_token_ids` is presumably empty, so `generation_tokens` stays near 0, ITL is not observed, and TPOT is 0. A "tokens/s" underuse rule based on generated tokens would wrongly call every embedding model idle. Use `rate(vllm:prompt_tokens_total)` and request rate instead, and detect the model type from the served model's task or from `generation_tokens ≈ 0` alongside non-zero prompt tokens.
- Embedding requests are short and highly batched, so a gauge-based duty cycle on `num_requests_running` will under-sample them badly. Use counter-based measures (`increase(prompt_tokens_total[1m]) > 0`, `rate(request_inference_time_seconds_sum)`).

### Gaps
- No vLLM documentation was found that describes metric semantics for pooling models; the points above come from reading the source code. I did not verify whether `kv_cache_usage_perc` is meaningful for encoder-only or cross-encoder models, or whether `new_token_ids` is empty for every pooling task. Check against a live embedding or reranker pod's `/metrics`.
