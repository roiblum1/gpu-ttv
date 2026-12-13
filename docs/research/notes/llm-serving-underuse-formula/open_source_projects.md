# Open-source projects that measure, report or act on how well served LLMs use their GPUs (survey as of 2026-12-07)

Method note: most facts below were read directly from the projects' GitHub repositories (default branch, fetched 2026-12-07 with `gh api`), so versions and dates come from GitHub's release API. Where a claim comes only from a search-engine summary or a vendor blog, it is marked as such. "Latest release" means the newest non-prerelease tag unless stated otherwise.

## 1. vLLM production-stack (router, autoscaling, Grafana dashboards)

### Takeaway
production-stack (Apache-2.0, chart `vllm-stack-0.1.14`, 2026-11-07) is a Helm reference deployment with a Python router and a KEDA recipe. It scales on raw vLLM queue depth (`vllm:num_requests_waiting`, threshold 5) and ships a Grafana dashboard of load and latency signals. It has no utilisation, efficiency or waste metric of its own.

### Cited Findings
- Repo `vllm-project/production-stack`: Apache-2.0, ~2.75k stars, latest release `vllm-stack-0.1.14` published 2026-11-07. It describes itself as "vLLM's reference system for K8S-native cluster-wide deployment" — [GitHub repo](https://github.com/vllm-project/production-stack)
- The router's routing modes (enum `RoutingLogic`) are `roundrobin`, `session`, `kvaware`, `loadaware` ("KV-cache-aware placement weighted by live engine load"), `prefixaware`, `disaggregated_prefill`, `disaggregated_prefill_orchestrated` and `priority` — [routing_logic.py](https://github.com/vllm-project/production-stack/blob/main/src/vllm_router/routers/routing_logic.py)
- KEDA recipe: a Prometheus trigger with `metricName: vllm:num_requests_waiting`, `query: vllm:num_requests_waiting`, `threshold: '5'` ("Scale up when the queue exceeds 5 pending requests", "Check metrics every 15 seconds"). The tutorial asset uses `minReplicaCount: 1`, `maxReplicaCount: 2`, `pollingInterval: 15`, `cooldownPeriod: 360`. Prometheus Adapter is "not required for KEDA autoscaling" — [autoscaling-keda.rst](https://github.com/vllm-project/production-stack/blob/main/docs/source/use_cases/autoscaling-keda.rst); [keda-scaled-object.yaml](https://github.com/vllm-project/production-stack/blob/main/tutorials/assets/keda-scaled-object.yaml)
- Scale-to-zero recipe: `minReplicaCount: 0` plus a "traffic-based keepalive" trigger, `query: sum(rate(vllm:num_incoming_requests_total[1m]) > bool 0)` with `threshold: "1"`. The documented HPA behaviour example is scale-down `stabilizationWindowSeconds: 300` with at most 50% every 60 s — [autoscaling-keda.rst](https://github.com/vllm-project/production-stack/blob/main/docs/source/use_cases/autoscaling-keda.rst)
- Grafana dashboard (`helm/dashboards/vllm-dashboard.json`) panels and PromQL: Available vLLM instances `sum(max by (server) (vllm:healthy_pods_total))`; Average Latency `avg(vllm:e2e_request_latency_seconds_sum) / avg(vllm:e2e_request_latency_seconds_count)`; Current QPS `vllm:current_qps`; Average ITL `avg(vllm:request_time_per_output_token_seconds_sum)/avg(..._count)`; TTFT distribution; Running `vllm:num_requests_running`; Pending `vllm:num_requests_waiting`; GPU KV usage `vllm:kv_cache_usage_perc`; KV cache hit rate `vllm:gpu_prefix_cache_hits_total / vllm:gpu_prefix_cache_queries_total`; router CPU, memory and disk — [vllm-dashboard.json](https://github.com/vllm-project/production-stack/blob/main/helm/dashboards/vllm-dashboard.json)

### Inferences
- The dashboard's latency panels divide cumulative `_sum` by `_count` without `rate()`, so they show lifetime averages, not current behaviour. Its hit-rate panel also divides two cumulative counters. These panels are not reusable as-is for windowed under-use measurement.
- Nothing here measures GPU-hours versus useful work. The reusable parts are the signal choice (queue depth, running requests, KV usage) and the keepalive pattern, which detects "no traffic in the last minute" (a zero-traffic idle detector).

### Gaps
- I did not verify which component emits `vllm:num_incoming_requests_total`, `vllm:current_qps` and `vllm:healthy_pods_total`. They look like router-side metrics, not engine metrics.
- I did not read the `vllm-model-metrics-dashboard.json` or the LMCache dashboard.

## 2. llm-d (router / inference scheduler, autoscaling incl. "workload variant autoscaler", saturation detection, KV-cache-aware routing) and its metrics

### Takeaway
llm-d (Apache-2.0, v1.1.0, 2026-12-07) explicitly rejects GPU utilisation as a load signal: "GPU utilization is often pegged near 100% during active batching regardless of actual load". It scales with KEDA on router (EPP) demand signals. The Workload Variant Autoscaler (WVA) is **deprecated**, with its last release v0.9.0 on 2026-08-13. The router (renamed `llm-d/llm-d-router`, v1.1.0, 2026-12-04) holds the most precise published saturation formulas in the ecosystem, and they can be inverted into an under-use score.

### Cited Findings
**Versions and repo moves**
- `llm-d/llm-d` v1.1.0 published 2026-12-07 (Apache-2.0). The `llm-d/llm-d-inference-scheduler` repo now redirects to `llm-d/llm-d-router` ("llm-d Router: The intelligent entry point for inference requests"), v1.1.0 2026-12-04. `llm-d-incubation/workload-variant-autoscaler` and `llm-d/llm-d-workload-variant-autoscaler` redirect to `llm-d/llm-d-autoscaling` ("Variant optimization autoscaler…"), v1.1.0 2026-12-03 — GitHub API metadata for [llm-d](https://github.com/llm-d/llm-d), [llm-d-router](https://github.com/llm-d/llm-d-router), [llm-d-autoscaling](https://github.com/llm-d/llm-d-autoscaling)
- "The Workload-Variant-Autoscaler (WVA) is deprecated… The last supported code… are on the `release-0.9` branch, released as `v0.9.0`… everything WVA has moved untouched into `legacy/`… staging for removal." Also: "KEDA is the autoscaling engine… No custom controller sits in that path." — [llm-d-autoscaling README](https://github.com/llm-d/llm-d-autoscaling/blob/main/README.md); v0.9.0 published 2026-08-13 ([release](https://github.com/llm-d/llm-d-autoscaling/releases/tag/v0.9.0))

**Why not GPU utilisation**
- "Traditional autoscaling indicators like resource utilization metrics (CPU/GPU) are often lagging indicators… GPU utilization is often pegged near 100% during active batching regardless of actual load, making it an entirely unreliable signal." — [guides/workload-autoscaling/README.md](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/README.md)
- "CPU/GPU utilization is a lagging, unreliable signal for LLM inference - GPU utilization sits near 100% during active batching regardless of real load" — [autoscaling-workflow.md](https://github.com/llm-d/llm-d-autoscaling/blob/main/docs/developer-guide/autoscaling-workflow.md)
- The guide says "an inference accelerator pins high at both low and high concurrency" — [keda-epp/README.md](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/README.md)

**KEDA strategies and thresholds (llm-d/llm-d main)**
- Strategy menu: In-flight (default, recommended, no Flow Control), Queue (needs Flow Control), Saturation (experimental), Token-aware, Uncached-concurrency (P/D only), SLO-aware (EPP-estimated TTFT/TPOT ÷ SLO via a Prometheus recording rule and a KEDA expr-lang formula), plus Kueue rebalancing for shared GPU budgets. "Cost optimization: None - scales based on load signals only" for all but SLO-aware ("Minimizes replicas needed to meet the SLO") — [workload-autoscaling README](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/README.md)
- EPP metrics behind each signal: `llm_d_epp_inflight_requests` (in-flight, keyed by `producer_name`), `llm_d_epp_flow_control_queue_size`, `llm_d_epp_flow_control_pool_saturation` (keyed by `inference_pool`), `llm_d_epp_request_running`. "If a series is absent, check the Prometheus target first rather than treating absence as zero." — [keda-epp/README.md](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/README.md)
- OpenShift overlay thresholds (`overlays/ocp/*/scaledobject.yaml`):
  - in-flight: `threshold: "16"`, min 1 / max 8 replicas.
  - queue: `threshold: "1"` (queue) plus `"16"` (running), min 1 / max 8.
  - saturation: `threshold: "0.7"` (pool saturation) plus `"16"` (running), min 1 / max 10.
  - All overlays: `pollingInterval: 15`, `cooldownPeriod: 300`, `stabilizationWindowSeconds: 300` for both scale-up and scale-down.
  - The triggers point at `thanos-querier.openshift-monitoring.svc.cluster.local:9091` with `authModes: bearer`, using a `keda-epp-metrics-reader` ServiceAccount bound to `cluster-monitoring-view`.
  - Sources: [ocp/queue scaledobject](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/optimized-baseline/overlays/ocp/queue/scaledobject.yaml), [ocp/saturation scaledobject](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/optimized-baseline/overlays/ocp/saturation/scaledobject.yaml), [ocp/inflight scaledobject](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/optimized-baseline/overlays/ocp/inflight/scaledobject.yaml), [keda-epp README](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/README.md)
- Token-aware autoscaling:
  - Rule: `replicas = ceil( queued_tokens ÷ peakPrefillThroughput ÷ threshold )`. The co-located rule is `max(ceil(backlog_s / 1.5), ceil(kv / 0.8))`, so the current bottleneck wins.
  - Inputs: `llm_d_epp_inflight_tokens` ("Uncached prompt tokens dispatched to an endpoint but not yet prefilled") and `vllm:kv_cache_usage_perc`.
  - `peakPrefillThroughput` is calibrated as `V_P = CHUNK_SIZE / median(TTFT)` on an idle stack. Reference values are `15928` tok/s (Qwen3-32B / H100-80GB / TP=2) and `33821` (gpt-oss-120b / H200, P/D).
  - On scale-down, the guide notes a past bug where `llm_d_epp_inflight_tokens` series were not pruned, so "the fleet would scale up but not down". It was fixed by llm-d-router#2577.
  - Source: [keda-epp-token-aware/README.md](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp-token-aware/README.md)
- Kueue rebalancing: "an idle model's GPUs are lent to a busy one and reclaimed by preemption" (experimental) — [workload-autoscaling README](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/README.md)
- llm-d PromQL reference:
  - Tier-1 "GPU Utilization" is `avg by(gpu, node) (DCGM_FI_DEV_GPU_UTIL or nvidia_gpu_duty_cycle)`.
  - P/D rows: "Prefill worker utilization" `avg by(pod) (vllm:num_requests_running{pod=~".*prefill.*"})` and "Decode KV cache utilization" `avg by(pod) (vllm:kv_cache_usage_perc{pod=~".*decode.*"})`.
  - Source: [docs/operations/observability/promql.md](https://github.com/llm-d/llm-d/blob/main/docs/operations/observability/promql.md)

**Router saturation detectors (llm-d-router main)**
- Utilization detector, a "roofline model":
  - Formulas: `EndpointScore = max(QueueDepth / QueueThreshold, KVCacheUsage / KVCacheThreshold)` and `PoolSaturation = Average(EndpointScore)`.
  - Defaults: `queueDepthThreshold` 5, `kvCacheUtilThreshold` 0.8, `metricsStalenessThreshold` "200ms", `stalenessPolicy` "saturated" (stale endpoints score 1.0), `headroom` 0.0.
  - Scrape-lag credit: `Credit = max(0, InFlightRequests - (WaitingQueueSize + RunningRequestsSize))`.
  - Heterogeneous caveat: "it treats all endpoints equally regardless of their physical capacity."
  - Source: [utilization detector README](https://github.com/llm-d/llm-d-router/blob/main/pkg/epp/framework/plugins/flowcontrol/saturationdetector/utilization/README.md)
- Concurrency detector: `PoolSaturation = Aggregate Inflight Load / Aggregate Pool Capacity`, with each endpoint's capacity set by `maxConcurrency` or `maxTokenConcurrency`. It has modes `requests`, `tokens` and `hybrid` and per-endpoint `EndpointLimit = Capacity * (1 + Headroom)` — [concurrency detector README](https://github.com/llm-d/llm-d-router/blob/main/pkg/epp/framework/plugins/flowcontrol/saturationdetector/concurrency/README.md)
- Scorers:
  - KV-cache scorer: `score = 1 - kvCacheUsagePercent` ([kvcacheutilization README](https://github.com/llm-d/llm-d-router/blob/main/pkg/epp/framework/plugins/scheduling/scorer/kvcacheutilization/README.md)).
  - Queue scorer: `(maxQueue - queue)/(maxQueue - minQueue)` over candidates ([queuedepth README](https://github.com/llm-d/llm-d-router/blob/main/pkg/epp/framework/plugins/scheduling/scorer/queuedepth/README.md)).
  - Other scorer plugins include `activerequest`, `runningrequests`, `tokenload`, `loadaware`, `latency`, `prefix`, `loraaffinity`, `contextlengthaware` and `sessionaffinity` (directory listing of `pkg/epp/framework/plugins/scheduling/scorer/` in [llm-d-router](https://github.com/llm-d/llm-d-router)).
- vLLM metric mapping used by the router's extractor:
  - Specs: `queuedRequestsSpec: "vllm:num_requests_waiting"`, `runningRequestsSpec: "vllm:num_requests_running"`, `kvUsageSpec: "vllm:kv_cache_usage_perc"`, `loraSpec: "vllm:lora_requests_info"` and `cacheInfoSpec: "vllm:cache_config_info"`.
  - `deferredRequestsSpec` is `vllm:num_requests_kv_fetch_by_stage{stage="in_progress"}`.
  - Source: [extractor/metrics README](https://github.com/llm-d/llm-d-router/blob/main/pkg/epp/framework/plugins/datalayer/extractor/metrics/README.md)

**WVA v0.9 (deprecated) — the only llm-d component with an explicit scale-down utilisation boundary**
- Saturation config (`wva-saturation-scaling-config` ConfigMap):
  - Defaults: `kvCacheThreshold` 0.80, `queueLengthThreshold` 5, `kvSpareTrigger` 0.10, `queueSpareTrigger` 3. V1 spare capacity is `kvCacheThreshold - current_kv_usage` and `queueLengthThreshold - current_queue_length`.
  - V2 (token/capacity-based, default since v0.9.0) uses `scaleUpThreshold` 0.85 and `scaleDownBoundary` 0.70 ("Model-level utilization boundary below which scale-down is safe"). Its internals carry `TotalCapacity`, `TotalDemand` and `Utilization`.
  - Source: [saturation-scaling-config.md @ release-0.9](https://github.com/llm-d/llm-d-autoscaling/blob/release-0.9/docs/developer-guide/saturation-scaling-config.md)

### Inferences
- The utilisation detector's `PoolSaturation` (max of queue/threshold and KV/threshold, averaged) and the concurrency detector's in-flight/capacity are ready-made "how loaded is this pool" ratios. A sustained low value over long windows (for example hours below 0.2–0.3) is a defensible "under-used" signal, more honest than DCGM utilisation. But `llm_d_epp_flow_control_pool_saturation` only exists when Flow Control is on.
- WVA V2's `Utilization = TotalDemand / TotalCapacity`, with 0.70 as the "safe to scale down" boundary, is the closest thing to a published under-use threshold in the llm-d family. It is deprecated, so treat it as prior art, not a dependency. The formula's exact meaning is inferred from field names; I did not read the analyzer code.
- Token-aware calibration (`V_P = chunk / median TTFT`) is a cheap, documented way to get per-replica capacity in tokens/s. That capacity is the denominator a tokens-per-GPU-hour efficiency ratio needs.

### Gaps
- I did not read `docs/architecture/autoscaling/keda-epp.md` (threshold rationale) or the SLO-aware recording rule.
- I did not confirm whether the `llm-d-autoscaling` v1.1.0 release ships anything executable beyond blueprints.
- I did not read the WVA V2 analyzer source, so the exact `Utilization` computation is unverified.

## 3. Kubernetes Gateway API Inference Extension (endpoint picker) — which vLLM metrics it scores on

### Takeaway
GIE (Apache-2.0, v1.6.2, 2026-09-17) defines the model-server metrics contract: queued requests, running requests, KV-cache utilisation, plus optional block size, number of GPU blocks and LoRA info. The full EPP implementation and its scorers have **moved to `llm-d/llm-d-router`**. GIE keeps the InferencePool API, a lightweight reference EPP and conformance tests.

### Cited Findings
- "The Endpoint Picker (EPP), InferenceObjective and InferenceModelRewrite APIs, and Body Based Router (BBR) packages have moved to new repositories: EPP and associated APIs: llm-d/llm-d-router… No new code will be accepted… This repository will continue to host the lightweight EPP (LWEPP) and the InferencePool API… conformance tests." — [GIE README](https://github.com/kubernetes-sigs/gateway-api-inference-extension/blob/main/README.md)
- Latest release v1.6.2, 2026-09-17, Apache-2.0 — [GitHub releases](https://github.com/kubernetes-sigs/gateway-api-inference-extension/releases)
- Model Server Protocol: servers "MUST provide" these metrics (exact names may differ, but types and semantics must match):
  - TotalQueuedRequests (Gauge): `vllm:num_requests_waiting`, TRT-LLM `nv_trt_llm_request_metrics{request_type=waiting}`, `trtllm_num_requests_waiting`, SGLang `sglang:num_queue_reqs`.
  - TotalRunningRequests: `vllm:num_requests_running`, `sglang:num_running_reqs`.
  - KVCacheUtilization: `vllm:kv_cache_usage_perc`, `sglang:token_usage`, `trtllm_kv_cache_utilization`.
  - Optional BlockSize and NumGPUBlocks from `vllm:cache_config_info` (labels `block_size`, `num_gpu_blocks`).
  - LoRA: `vllm:lora_requests_info` (labels `max_lora`, `running_lora_adapters`, `waiting_lora_adapters`).
  - Status is "Partially implemented".
  - Source: [003-model-server-protocol](https://github.com/kubernetes-sigs/gateway-api-inference-extension/blob/main/docs/proposals/003-model-server-protocol/README.md)
- The scorers themselves (queue, KV-cache, prefix, LoRA) are documented in llm-d-router; see section 2 — [llm-d-router scorers](https://github.com/llm-d/llm-d-router/tree/main/pkg/epp/framework/plugins/scheduling/scorer)

### Inferences
- For a waste platform, GIE's table is the useful artefact: an engine-neutral mapping (vLLM, SGLang, TRT-LLM) of queue, running and KV signals. Any "served-model load" formula built on these three works across engines.

### Gaps
- I did not verify the default scorer weights in the current llm-d-router "optimized-baseline" profile.

## 4. KServe (KEDA-based autoscaling for LLMs, LLMInferenceService) and Knative KPA concurrency

### Takeaway
KServe (Apache-2.0; stable v0.21.0, 2026-09-25; v0.22.0-rc0, 2026-11-28) scales LLMs through KEDA. Its examples target `vllm:num_requests_running` (target 2 per pod with Prometheus, 4 with OTel), and KEDA is "only available in Standard mode". The `LLMInferenceService` (v1alpha2) controller reconciles a direct `spec.scaling.keda` ScaledObject and marks WVA as unsupported. Knative KPA concurrency is still available in Serverless mode, but Red Hat's own testing found it a "poor proxy for load" for vLLM.

### Cited Findings
- Releases: v0.21.0 2026-09-25; v0.22.0-rc0 2026-11-28 — [kserve releases](https://github.com/kserve/kserve/releases)
- KServe 0.21 generative-inference autoscaling docs:
  - Mode: "Autoscaling using KEDA is only available in Standard mode."
  - Prometheus example: `serving.kserve.io/autoscalerClass: "keda"`, `backend: "prometheus"`, `query: vllm:num_requests_running`, `type: Value`, `value: "2"`, minReplicas 1 / maxReplicas 5. The page's example: 6 concurrent requests yields 3 replicas.
  - OTel example: `backend: "opentelemetry"`, `value: "4"`. It needs kedify-otel v0.0.6 with its validation webhook disabled, because vLLM metric names fail its constraints.
  - Source: [KServe docs: generative inference autoscaling](https://kserve.github.io/website/docs/model-serving/generative-inference/autoscaling)
- LLMInferenceService controller (`pkg/controller/v1alpha2/llmisvc/scaling.go`):
  - It "manages direct spec.scaling.keda", creating a KEDA ScaledObject per workload (main and prefill roles, plus DisaggregatedSet role scalers).
  - It deletes legacy HPAs.
  - For `spec.scaling.wva` it reports `WVAUnsupportedReason`: "WVA autoscaling is no longer supported; autoscaling is disabled. Remove spec.scaling.wva and configure direct KEDA scaling if needed".
  - Source: [scaling.go](https://github.com/kserve/kserve/blob/master/pkg/controller/v1alpha2/llmisvc/scaling.go)
- Knative KPA defaults (Knative v1.24 docs): stable window `60s`, panic window percentage `10.0`, panic threshold `200.0` (panic when traffic is 2× what current replicas can handle), max scale-up rate 1000.0, max scale-down rate 2.0 — [Knative KPA docs](https://knative.dev/docs/serving/autoscaling/kpa-specific/)
- Red Hat performance validation (Alberto Perdomo, Red Hat Developer, 2025-11-26; ODH 2.33.0, OCP 4.18.8, vLLM v0.6.6, Llama-3.1-8B):
  - The KEDA ScaledObject used three triggers: median ITL `histogram_quantile(0.5, sum by(le)(rate(vllm:time_per_output_token_seconds_bucket[5m])))` with threshold `0.07` (SLO p50 ITL ≤ 75 ms), `sum(vllm:num_requests_waiting)` threshold `2`, and average GPU KV cache threshold `0.6`. Settings were `pollingInterval: 5`, `cooldownPeriod: 10`, max 7 replicas, and Thanos with bearer auth.
  - Knative concurrency is "a poor proxy for load" and "not designed to optimize for ITL". KNative-100 never scaled beyond one pod (51.9% errors).
  - "The KPA left 30% of our cluster capacity idle while failing its performance targets."
  - The article queries `vllm:gpu_cache_utilization_percent` in the ScaledObject but names `vllm:gpu_cache_usage_perc` elsewhere, an internal inconsistency.
  - Source: [Red Hat Developer article](https://developers.redhat.com/articles/2025/11/26/autoscaling-vllm-openshift-ai-model-serving)

### Inferences
- Since KServe's LLM path and RHOAI both converge on KEDA over vLLM/EPP metrics, a waste platform can read the **same** series the autoscaler reads. The ScaledObject's own `minReplicaCount` and its targets (for example 2 running per pod) give a natural "designed capacity per replica". Observed load divided by that target, over time, is an under-use ratio that matches what the owner configured.
- Knative's per-pod concurrency target (default `container-concurrency-target-default`, not on the fetched page) is a weak capacity proxy for LLMs, for the reasons Red Hat gives.

### Gaps
- The fetched Knative page did not list `container-concurrency-target-default`, the target-utilisation percentage or the scale-to-zero grace period. Commonly cited defaults (100 and 70%) were not verified this session.
- I did not read the `LLMInferenceService` `ScalingSpec.KEDA` API fields (triggers templated by KServe or free-form).

## 5. KEDA ScaledObjects driven by vLLM Prometheus metrics: common recipes and thresholds

### Takeaway
KEDA (Apache-2.0, v2.21.1, 2026-11-15) is now the common scaling engine for production-stack, llm-d, KServe/LLMInferenceService and RHOAI (as the Custom Metrics Autoscaler Operator on OpenShift). The published recipes disagree on signal and threshold, and none is derived from a measured per-replica capacity except llm-d's token-aware path.

### Cited Findings
- KEDA latest v2.21.1 (2026-11-15), Apache-2.0 — [kedacore/keda](https://github.com/kedacore/keda/releases)
- "On OpenShift, follow the Custom Metrics Autoscaler Operator documentation" — [llm-d workload-autoscaling README](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/README.md)
- Recipe catalogue, with sources:

| Recipe | Signal (PromQL) | Threshold | Source |
|---|---|---|---|
| production-stack | `vllm:num_requests_waiting` | 5 | [autoscaling-keda.rst](https://github.com/vllm-project/production-stack/blob/main/docs/source/use_cases/autoscaling-keda.rst) |
| production-stack scale-to-zero keepalive | `sum(rate(vllm:num_incoming_requests_total[1m]) > bool 0)` | 1 | same |
| KServe 0.21 | `vllm:num_requests_running` | 2 per pod (Prometheus); 4 (OTel) | [KServe docs](https://kserve.github.io/website/docs/model-serving/generative-inference/autoscaling) |
| llm-d in-flight (default) | `sum(llm_d_epp_inflight_requests{…})` | 16 | [ocp/inflight](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/optimized-baseline/overlays/ocp/inflight/scaledobject.yaml) |
| llm-d queue | `llm_d_epp_flow_control_queue_size` + `llm_d_epp_request_running` | 1 and 16 | [ocp/queue](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/optimized-baseline/overlays/ocp/queue/scaledobject.yaml) |
| llm-d saturation | `max(llm_d_epp_flow_control_pool_saturation)` + running | 0.7 and 16 | [ocp/saturation](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/optimized-baseline/overlays/ocp/saturation/scaledobject.yaml) |
| llm-d token-aware | `llm_d_epp_inflight_tokens / V_P` (s of backlog); `vllm:kv_cache_usage_perc` | 1.5 s; 0.8 | [token-aware README](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp-token-aware/README.md) |
| Red Hat OpenShift AI test | p50 ITL; `sum(vllm:num_requests_waiting)`; avg KV cache | 0.07 s; 2; 0.6 | [Red Hat Developer](https://developers.redhat.com/articles/2025/11/26/autoscaling-vllm-openshift-ai-model-serving) |
| AIBrix KPA example | `gpu_cache_usage_perc` (pod metric) | 0.5 | [AIBrix metric-based autoscaling](https://github.com/vllm-project/aibrix/blob/main/docs/source/features/scaling-performance/autoscaling/metric-based-autoscaling.rst) |
| AIBrix KPA example (multi-metric) | `num_requests_running`, `num_requests_waiting` | 1 and 1 (larger recommendation wins) | same |

- llm-d warns that on OpenShift a trigger without bearer auth gets 401/403 from Thanos. "No `fallback` is configured, so autoscaling fails visibly rather than looking healthy while doing nothing." — [keda-epp README](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/README.md)
- Secondary (search summaries, pages not fetched): Google's GKE guidance favours queue size and calls GPU utilisation a weak LLM autoscaling signal. Together AI recommends concurrency (in-flight) as a safe default. AWS EKS guidance uses queue depth and p95 latency — [GKE autoscaling best practices](https://docs.cloud.google.com/kubernetes-engine/docs/best-practices/machine-learning/inference/autoscaling.md.txt); [Together AI blog](https://together.ai/blog/autoscaling-endpoints-for-llm-inference); [AWS EKS](https://docs.aws.amazon.com/eks/latest/userguide/ml-inference-autoscaling-thresholds.md)

### Inferences
- Thresholds are per-deployment tuning knobs (2, 5 or 16 requests; 0.5–0.8 KV), not portable constants. A waste platform should not hard-code one. It should read each model's own ScaledObject (targets, min/max replicas) if one exists, or derive capacity from a benchmark (section 10).
- `minReplicaCount ≥ 1` with near-zero traffic is the most common structural cause of LLM idle GPU-hours in these recipes. llm-d's table marks scale-to-zero "Supported" for the in-flight/queue and SLO-aware paths, "Supported (Needs Validation)" for saturation and token-aware, and "Not supported" for uncached-concurrency ([workload-autoscaling README](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/README.md)). All shipped llm-d overlays use `minReplicaCount: 1`.

### Gaps
- I found no community survey of production thresholds. The table only reflects project defaults and examples.

## 6. AIBrix (ByteDance, now under vllm-project): autoscaler algorithms, GPU optimizer, heterogeneous GPU, metrics

### Takeaway
AIBrix (Apache-2.0, v0.8.0, 2026-10-13) offers three reactive scalers (HPA, Knative-style KPA, its own APA) and one proactive "optimizer-based" scaler. The GPU optimizer combines offline per-GPU-type benchmark profiles (with an SLO and a relative GPU cost) with the live request-size mix. A Mélange ILP solver picks the cheapest replica mix, which it emits as `vllm:deployment_replicas`. This is the most complete open-source "capacity vs demand at minimum cost" engine, but it needs Redis, the AIBrix gateway plugin and request tracing.

### Cited Findings
- `vllm-project/aibrix`: Apache-2.0, ~5.2k stars, v0.8.0 published 2026-10-13 — [GitHub](https://github.com/vllm-project/aibrix)
- Scalers:
  - KPA "maintains two time windows: a longer stable window and a shorter panic window" and "fetches and maintains metrics internally" (not via Prometheus).
  - APA "has fluctuation parameter which acts as minimum buffer before triggering scaling up and down to prevent oscillation".
  - Windows are configurable via `observeWindowSeconds` / `panicWindowSeconds`; the example uses 600/60 with `gpu_cache_usage_perc` target `0.5`.
  - The KPA example uses both `num_requests_running` and `num_requests_waiting` at target `"1"`; "KPA and APA use the larger of the replica recommendations from the two metrics".
  - Optional `autoscaling.aibrix.ai/scale-down-cooldown-window` and `hold-scale-down-on-metric-failure` annotations exist.
  - Source: [metric-based-autoscaling.rst](https://github.com/vllm-project/aibrix/blob/main/docs/source/features/scaling-performance/autoscaling/metric-based-autoscaling.rst)
- Engine-neutral metric names: `num_requests_running`, `num_requests_waiting`, `gpu_cache_usage_perc`, `time_to_first_token_seconds`, `e2e_request_latency_seconds`, `vllm:deployment_replicas` ("produced by the GPU optimizer rather than the engine"). These map to vLLM, SGLang, xLLM and TRT-LLM names — [aibrix-autoscaler.rst](https://github.com/vllm-project/aibrix/blob/main/docs/source/designs/aibrix-autoscaler.rst)
- Optimizer-based autoscaler:
  - Request tracing (`AIBRIX_GPU_OPTIMIZER_TRACING_FLAG=true`, off by default) records each request's token statistics in Redis.
  - `aibrix_benchmark` measures a deployment per GPU type across input/output length patterns, and `aibrix_gen_profile` turns that into "a capacity profile for a chosen SLO and GPU cost".
  - The optimizer "solves for the replica count per deployment that covers the observed request mix within the SLO at minimum cost" and exposes `vllm:deployment_replicas` at `/metrics/<namespace>/<deployment>`.
  - SLO options: `--tput`/`--tt` (req/s, tok/s), `--e2e`/`--ttft`/`--tpat`/`--tpot`, `--percentile` 0/50/90/99, and `--cost` (relative GPU cost, default 1.0).
  - Example log: "cost $51.3324, coverage: 72.62180974477958%: [deepseek-llm-7b-chat-v100: 2($51.3324)]". The docs also say it "ensures that the GPU capacity is fully used but not overloaded".
  - Source: [optimizer-based-autoscaling.rst](https://github.com/vllm-project/aibrix/blob/main/docs/source/features/scaling-performance/autoscaling/optimizer-based-autoscaling.rst)
- The solver is Mélange ("Cost Efficient Large Language Model Serving by Exploiting GPU Heterogeneity", arXiv 2404.14527) — [melange README](https://github.com/vllm-project/aibrix/blob/main/python/aibrix/aibrix/gpu_optimizer/optimizer/solver/melange/README.md)
- Gateway routing algorithms present in code (`pkg/plugins/gateway/algorithms/`): `least`, `throughput`, `prefixcache`, `slo`, `vtc`, `pack_load`, `power_of_two`, `queue_router`, `pd`, `simple_session_affinity`, `random` — [aibrix repo tree](https://github.com/vllm-project/aibrix/tree/main/pkg/plugins/gateway/algorithms)

### Inferences
- AIBrix's profile (capacity per GPU type under an SLO) multiplied by observed demand gives "required replicas". Required ÷ actual replicas (or GPUs) is a direct under-use ratio, and the optimizer already computes the required side. The "coverage" figure in its log may be related, but its definition was not verified.
- On air-gapped OpenShift with KServe/llm-d, adopting the AIBrix control plane would mean a second gateway. Reusing the **method** (offline profile per GPU type × observed token mix → required GPUs) is more practical than adopting the component.

### Gaps
- I did not read the heterogeneous-GPU doc in detail or verify how "coverage" is defined.
- I did not confirm whether AIBrix publishes any per-deployment utilisation or efficiency metric beyond `vllm:deployment_replicas`.

## 7. NVIDIA Dynamo planner (SLA-based scaling on TTFT/ITL), NVIDIA NIM metrics, Triton Model Analyzer

### Takeaway
The Dynamo Planner (Dynamo v1.7.1, 2026-12-04; Apache-2.0 per SPDX headers) is the most sophisticated open-source LLM capacity controller. It runs a slow predictive loop: forecast demand, then `replicas = max(ceil(demand_rps / (throughput_target_utilization × per-worker capacity)), floor)`. It also runs a fast reactive loop on queue tokens, KV utilisation and estimated TTFT/ITL against the SLA, and it detects idleness from engine forward-pass heartbeats. It is tied to Dynamo's own operator, frontend and router. NIM exposes vLLM-style metrics (and in 2.x passes backend metrics through). Triton Model Analyzer is an offline configuration-search tool, not a runtime monitor.

### Cited Findings
- Dynamo releases: stable v1.7.1 (2026-12-04), v1.7.0 (2026-11-24). Its GitHub license field reads NOASSERTION because the LICENSE file carries extra third-party notices; doc files carry `SPDX-License-Identifier: Apache-2.0` — [ai-dynamo/dynamo releases](https://github.com/ai-dynamo/dynamo/releases); [planner overview](https://github.com/ai-dynamo/dynamo/blob/main/docs/fern/pages/developer-guide/knowledge-base/modular-components/planner/overview.md)
- Planner purpose: "Match serving capacity to changing demand and use GPUs efficiently." "Request count alone does not describe how much capacity a workload needs." The default policy "reacts to queue depth and KV cache utilization"; the `sla` target sizes against TTFT/ITL — [planner overview](https://github.com/ai-dynamo/dynamo/blob/main/docs/fern/pages/developer-guide/knowledge-base/modular-components/planner/overview.md)
- Optimisation targets:
  - `throughput` (default; built-in queue-depth and KV-utilisation thresholds), `latency` (more aggressive thresholds), `load` (user supplies "prefill queue-token and decode KV-utilization thresholds") and `sla` (performance-model estimates; throughput-based and/or load-based scaling).
  - Modes are `disagg` (default), `agg`, `prefill` and `decode`.
  - Source: [choose-planner-mode.md](https://github.com/ai-dynamo/dynamo/blob/main/docs/fern/pages/developer-guide/knowledge-base/modular-components/planner/choose-planner-mode.md)
- Planner design:
  - Throughput sizing: `replicas = max(ceil(demand_rps / (throughput_target_utilization × per-worker capacity)), endpoint floor)`. Here `demand_rps` is the predicted request count divided by the observation window, and capacity is "the request rate that the perf model estimates one worker sustains under the SLA targets". The default `throughput_target_utilization` is `1.0`; below 1.0 adds headroom, above it (max 2.0) plans fewer replicas.
  - Predictors are Constant, ARIMA, Kalman and Prophet.
  - Interpolators map (throughput_per_gpu, ISL) → TTFT and (throughput_per_gpu, context_length) → ITL.
  - SLA load rule: "Scale up if ALL engines' estimated TTFT/ITL > SLA; scale down if ALL < SLA * sensitivity", at ±1 replica per interval.
  - Idleness: "A pool is idle when every fresh FPM [forward-pass metric] observation of the pool is idle"; idle pools skip the scale-down gates. "Idleness is read from FPM heartbeats".
  - Scale-down gates: an in-flight veto (≥20 arrivals and completions < ratio × arrivals), spacing `min(factor × mean request duration, 600 s)`, and a hold of `floor(k × G / g)` consecutive ticks, followed by a cooldown.
  - Source: [planner-design.md](https://github.com/ai-dynamo/dynamo/blob/main/docs/fern/pages/developer-guide/knowledge-base/modular-components/planner/planner-design.md)
- Planner defaults (`components/src/dynamo/planner/config/defaults.py`): `throughput_adjustment_interval_seconds = 180`, `load_adjustment_interval_seconds = 5`, `load_scaling_down_sensitivity = 80` (0–100), `load_min_observations = 5`, `throughput_target_utilization = 1.0`, `max_throughput_scaling_replicas = 8`, `throughput_metrics_source = "frontend"`. Prefill/decode queue-token and KV-rate thresholds default to `None` (set per target) — [defaults.py](https://github.com/ai-dynamo/dynamo/blob/main/components/src/dynamo/planner/config/defaults.py)
- The Global Planner enforces a GPU budget across pools, using `gpu_per_replica` read from the DGD's `resources.limits["nvidia.com/gpu"]` — [global_planner/gpu_cost.py](https://github.com/ai-dynamo/dynamo/blob/main/components/src/dynamo/global_planner/gpu_cost.py)
- NIM for LLMs (1.13/1.14 docs, per search summary): metrics at `/v1/metrics` include `gpu_cache_usage_perc`, `num_requests_waiting`, `num_requests_running`, `num_request_max`, `prompt_tokens_total`, `generation_tokens_total`, `time_to_first_token_seconds` and `e2e_request_latency_seconds`. A NIM 2.0.3 page says NIM passes through the backend's native metrics — [NIM 1.13 observability](https://docs.nvidia.com/nim/large-language-models/1.13.0/observability.html); [NIM 2.0.3 logging & observability](https://docs.nvidia.com/nim/large-language-models/2.0.3/reference/logging-and-observability.html)
- Triton Model Analyzer: Apache-2.0, v1.58.0 (2026-09-30). It searches model configurations (Optuna, Quick, Brute) under "QoS Constraints… a latency budget to filter out model configurations", with LLM support and multi-model profiling on one GPU — [model_analyzer README](https://github.com/triton-inference-server/model_analyzer)

### Inferences
- Dynamo's sizing formula is the canonical "required replicas" equation. Inverting it gives an under-use ratio: `required_replicas / actual_replicas`, where `required = ceil(demand / capacity_at_SLA)`. With demand from vLLM token counters and capacity from a benchmark (GuideLLM, inference-perf, Model Analyzer, AIBrix profile), this works without Dynamo installed.
- Dynamo's FPM-heartbeat idleness ("every engine reports an idle forward pass") is a better idle signal than DCGM utilisation. But it is Dynamo-specific; vLLM outside Dynamo does not publish FPM heartbeats to Prometheus (not verified).
- NIM is a container product under NVIDIA's commercial licence, not open source (general knowledge, not verified this session). It is relevant only as a metric source.

### Gaps
- I did not extract the built-in numeric thresholds for the `throughput` and `latency` targets.
- I did not verify NIM 2.x metric names (the docs say they pass vLLM's through) or NIM's licence terms.
- I did not check whether Model Analyzer's LLM mode (GenAI-Perf) is still maintained against current vLLM.

## 8. OpenCost / Kubecost GPU idle cost allocation: how they compute GPU idle/efficiency

### Takeaway
OpenCost (CNCF, Apache-2.0, latest v1.121.5, 2026-11-25) measures GPU usage as `avg_over_time(DCGM_FI_PROF_GR_ENGINE_ACTIVE)` per container (0–1). Since **v1.121.0 (2026-07-20)** it also has opt-in LLM inference cost tracking (`INFERENCE_COST_ENABLED=true`). That feature reads `vllm:prompt_tokens_total` / `vllm:generation_tokens_total` and publishes `llm_total_hourly_cost`, `llm_cost_per_million_tokens` and `llm_cache_savings_fraction` under two cost bases (allocation vs usage). Their ratio is OpenCost's published "Utilization" formula. It is the closest open-source match to a "served model under-use" report, and it runs entirely on in-cluster Prometheus.

### Cited Findings
- Releases: v1.121.0 published 2026-07-20, v1.121.1 2026-08-05, v1.121.5 2026-11-25 (latest), Apache-2.0 — [opencost releases](https://github.com/opencost/opencost/releases)
- GPU usage queries in OpenCost source:
  - Per-container average: `avg(avg_over_time(DCGM_FI_PROF_GR_ENGINE_ACTIVE{container!=""}[%s])) by (container, pod, namespace, pod_uid, …)`; the max variant uses `max_over_time`.
  - Device info and uptime come from `DCGM_FI_DEV_DEC_UTIL` series. The code comment says "DCGM_FI_PROF_GR_ENGINE_ACTIVE metric is a float between 0-1."
  - Sources: [metricsquerier.go](https://github.com/opencost/opencost/blob/develop/modules/prometheus-source/pkg/prom/metricsquerier.go); [allocation_helpers.go](https://github.com/opencost/opencost/blob/develop/pkg/costmodel/allocation_helpers.go)
- Cost bases (inference doc): **Allocation** = "`max(request, usage) × price` + idle share + shared infra share. Reconciles to the infrastructure bill." **Usage** = "Actual resource consumption only… idle and shared infrastructure costs are excluded." — [docs/inference-cost-tracking.md](https://github.com/opencost/opencost/blob/develop/docs/inference-cost-tracking.md)
- Inference metrics:
  - `llm_total_hourly_cost` is an hourly $ rate gauge with labels `model_name`, `model_version`, `namespace`, `cost_basis`, `workload_type` ("currently always set to `inference`").
  - `llm_cost_per_million_tokens` has a `phase` of blank, `prompt` or `generation`, and an `allocation_method` of `compute_time` (split by vLLM prefill/decode time), `prefix_caching_off` or `multiplier` (fixed output/input ratio, default 2.5×).
  - `llm_cache_savings_fraction` is the fraction of prompt tokens served from the KV cache.
  - The model is joined via pod label `llm-d.ai/model`, which "Must match the `model_name` label on vLLM Prometheus metrics". Shared infra is marked by `llm-d.ai/inference-shared=true`, and the default collection interval is 2m.
  - The doc notes: "`costBasis=allocation` includes idle time. A GPU reserved for an hour but processing very few tokens will show a high $/M token rate."
  - Source: [docs/inference-cost-tracking.md](https://github.com/opencost/opencost/blob/develop/docs/inference-cost-tracking.md)
- Utilisation formula: "Utilization = usage-based cost per million tokens / allocation-based cost per million tokens". The proof of concept ran on "one cluster with 109 GPUs and 30 models". Ongoing work includes "improving idle-GPU detection for LLM-specific patterns" and "measuring wasted GPU capacity" — [OpenCost blog, 2026-07-21](https://opencost.io/blog/opencost-llmd-inference-cost/); [CNCF blog, 2026-08-05](https://www.cncf.io/blog/2026/08/05/opencost-1-121-0-first-of-a-kind-kubernetes-inference-cost-tracking/)
- The OpenCost specification defines cluster idle cost as asset costs minus workload costs (search summary of the spec page) — [OpenCost specification](https://www.opencost.io/docs/specification)
- Kubecost (commercial, IBM/Apptio) added NVIDIA GPU cost monitoring in 2.4 (Oct 2024). Its blog moved to the IBM community site, and I could not fetch the efficiency formula — [Kubecost 2.4 blog (redirects to IBM community)](https://community.ibm.com/community/user/blogs/dee-zeis/2024/10/22/kubecost-brings-nvidia-gpu-cost-monitoring-for-ai-workloads-in-2-4)
- Vendor heuristic (Cast.ai blog, via search summary only, not fetched): flag a pod idle when `DCGM_FI_DEV_GPU_UTIL` < 20% for 30 minutes, plus large free framebuffer — [cast.ai blog](https://cast.ai/blog/gpu-cost-monitoring-kubernetes/)

### Inferences
- OpenCost's GPU "usage" is GR_ENGINE_ACTIVE: the share of time any graphics/compute engine is busy. For continuous-batching vLLM, that is high whenever any request is in flight (consistent with llm-d's "pegged near 100%" observation). So OpenCost's `usage` basis will understate LLM waste at low but non-zero traffic. Its per-token cost ratio is more informative than its GPU usage ratio.
- OpenCost's $/M-token with allocation basis rises as traffic falls, so it is a monotonic under-use indicator. It prices with cloud or custom price sheets and mixes money into the signal; the project's rule to keep GPU-hours physical and price at query time means its token-based structure is reusable, but its money metrics should not become the ledger.
- Air-gap fit: OpenCost reads `PROMETHEUS_SERVER_ENDPOINT` only and needs no SaaS. On-prem GPU prices need custom pricing (not verified in the docs read).

### Gaps
- I did not read OpenCost's on-prem custom GPU pricing configuration.
- I did not read exactly how `usage` cost for GPUs is computed in the inference module (whether GR_ENGINE_ACTIVE × price).
- I did not find Kubecost's GPU efficiency formula in a fetchable primary source.

## 9. Run:ai (now NVIDIA) idle GPU reclaim/consolidation logic, and Red Hat OpenShift AI's model monitoring

### Takeaway
Run:ai's idle-GPU rule is defined on **zero GPU utilisation** counted in 30-second windows (`runai_gpu_idle_seconds_per_workload`). It applies to Workspaces and Training, **not Inference**. Run:ai inference autoscaling uses Knative with latency, throughput, concurrency or custom triggers. Its open-source scheduler core, KAI Scheduler (Apache-2.0, v0.19.1, 2026-12-01), does quota-based consolidation and reclaim, not utilisation-based reclaim. RHOAI 3.x documents llm-d/vLLM observability and KEDA autoscaling, but I found no RHOAI-native "under-utilised model" score.

### Cited Findings
- Run:ai scheduling rules (self-hosted 2.25):
  - The "Idle GPU Time Limit" uses `runai_gpu_idle_seconds_per_workload`, which "determines the total duration of zero GPU utilization within each 30-second interval. If the GPU remains idle throughout the 30-second window, 30 seconds are added to the idleness sum"; otherwise the count resets.
  - The limit applies to Preemptible Workspaces, Non-preemptible Workspaces and Training. It must be shorter than the workload-duration rule, and new rules do not apply to existing workloads.
  - Source: [Run:ai scheduling rules 2.25](https://run-ai-docs.nvidia.com/self-hosted/2.25/platform-management/policies/scheduling-rules)
- Run:ai inference (2.25):
  - Autoscaling "Defines minimum and maximum replicas and set metric-based thresholds", triggered by "latency, throughput, or concurrency, or by custom metrics".
  - Metrics track "GPU utilization, request throughput, and latency".
  - Single-node inference uses Knative Serving ("Knative is not used" for multi-node). No idle timeout for inference is described.
  - Source: [Run:ai inference overview 2.25](https://run-ai-docs.nvidia.com/self-hosted/2.25/workloads-in-nvidia-run-ai/using-inference/nvidia-run-ai-inference-overview)
- KAI Scheduler (`kai-scheduler/KAI-Scheduler`, formerly `NVIDIA/KAI-Scheduler`): Apache-2.0, v0.19.1, 2026-12-01 — [GitHub](https://github.com/kai-scheduler/KAI-Scheduler)
- Per search summary of NVIDIA's open-sourcing blog (not fetched): KAI runs consolidation, reclaim and preempt actions each scheduling cycle; consolidation moves allocated pods to place pending jobs — [NVIDIA blog](https://developer.nvidia.com/blog/nvidia-open-sources-runai-scheduler-to-foster-community-collaboration/)
- Related non-Run:ai prior art: HPE's "ReclaimIdleResource" scheduler plugin preempts lower-priority GPU pods whose average DCGM GPU utilisation over a window is below a threshold. The example annotations are `resource-idle-usage-threshold: "10.0"`, `resource-idle-seconds: "3600"` and `toleration-seconds: "3600"`, with a window "typically 30–60 minutes". No repo or licence is given, and it targets training, not inference — [CNCF blog 2026-01-20](https://www.cncf.io/blog/2026/01/20/reclaiming-underutilized-gpus-in-kubernetes-using-scheduler-plugins/)
- RHOAI:
  - Per search snippets of docs that returned HTTP 403 to my fetch: RHOAI 3.4 has a chapter "Distributed Inference with llm-d Observability". It says vLLM servers expose `/metrics` on port 8000 with "token throughput, request latency distributions, KV cache utilization, request queue depth, and model loading status".
  - Chapter 7 is "Automatically scale Distributed Inference with llm-d model deployments" (KEDA).
  - Sources: [RHOAI 3.4 llm-d observability](https://docs.redhat.com/en/documentation/red_hat_openshift_ai_self-managed/3.4/html/deploy_models_using_distributed_inference_with_llm-d/monitoring-llmd-deployments); [RHOAI 3.4 llm-d autoscaling](https://docs.redhat.com/en/documentation/red_hat_openshift_ai_self-managed/3.4/html/deploy_models_using_distributed_inference_with_llm-d/autoscaling-llmd-model-deployments)
- Red Hat "AI Observability Metric Summarizer" quickstart (search summary): a vLLM metrics view plus a hardware view with the optional DCGM exporter — [Red Hat AI quickstart](https://docs.redhat.com/es/learn/ai-quickstarts/rh-openshift-ai-observability-summarizer); [Red Hat Developer 2026-01-19](https://developers.redhat.com/articles/2026/01/19/transform-complex-metrics-actionable-insights-ai-quickstart)

### Inferences
- Run:ai's "zero utilisation for a full 30 s window" definition is strict. A served model receiving one request every few minutes would never accrue idle time, so it is unsuitable for inference under-use. That is presumably why Run:ai does not apply it to inference.
- RHOAI's "model monitoring" (TrustyAI) is historically about bias and drift, not GPU efficiency. That is general knowledge, not verified this session; the `trustyai-service-operator` repo (v1.38.0, 2025-06-09) was not inspected.

### Gaps
- I did not fetch the Run:ai idle-timeout default values or the action taken (suspend vs terminate).
- I did not fetch the RHOAI 3.x dashboards' exact panels (the Red Hat docs returned 403 to WebFetch).
- I did not verify KAI Scheduler's consolidation and reclaim logic in source.

## 10. Projects explicitly about LLM serving efficiency or waste scoring (tokens per GPU-hour, cost per token, MBU dashboards, benchmark-derived capacity)

### Takeaway
Three open-source sources directly produce efficiency numbers:
1. vLLM itself, since PR #30738 merged 2025-12-18. `--enable-mfu-metrics` exposes analytic FLOP and byte counters per GPU, so MFU and MBU become a PromQL division by hardware peak.
2. OpenCost's $/M-token metrics (section 8).
3. piqc, a small Apache-2.0 scanner (v1.12.0, 2026-12-03) that reports idle $/day, MFU and $/1K tokens. Its heuristics are crude (nvidia-smi snapshot, 60% threshold), and it has opt-in phone-home and lead-capture features.

Benchmark tools (GuideLLM, inference-perf, llm-d-benchmark, Model Analyzer) provide the SLO-compliant capacity denominator, but none turns it into a live under-use report.

### Cited Findings
- **vLLM MFU/MBU counters** (vLLM latest v0.34.0, 2026-11-16):
  - `enable_mfu_metrics: bool = False` — "Enable Model FLOPs Utilization (MFU) metrics."
  - Counters: `vllm:estimated_flops_per_gpu_total`, `vllm:estimated_read_bytes_per_gpu_total` and `vllm:estimated_write_bytes_per_gpu_total` ("for Model Flops Utilization calculations").
  - Documented PromQL: TFLOPS = `rate(vllm:estimated_flops_per_gpu_total[1m]) / 1e12`; GB/s = `(rate(vllm:estimated_read_bytes_per_gpu_total[1m]) + rate(vllm:estimated_write_bytes_per_gpu_total[1m])) / 1e9`.
  - The module is "Analytic flops/memory estimation… for transformer components". It was introduced in commit a0b782f9c "[Metrics] Model FLOPs Utilization estimation (#30738)", 2025-12-18.
  - Sources: [vllm/v1/metrics/perf.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/perf.py); [vllm/config/observability.py](https://github.com/vllm-project/vllm/blob/main/vllm/config/observability.py); [usage/metrics.md](https://github.com/vllm-project/vllm/blob/main/docs/usage/metrics.md)
- Other vLLM efficiency-relevant metrics:
  - `vllm:iteration_tokens_total` (histogram of tokens per engine step).
  - `vllm:prompt_tokens_total` and `vllm:generation_tokens_total` (counters).
  - `vllm:request_queue_time_seconds`, `vllm:request_prefill_time_seconds`, `vllm:request_decode_time_seconds` and `vllm:request_inference_time_seconds`.
  - `vllm:request_num_preemptions`.
  - KV residency: `vllm:kv_block_lifetime_seconds`, `vllm:kv_block_idle_before_evict_seconds`, `vllm:kv_block_reuse_gap_seconds`.
  - Sources: [usage/metrics.md](https://github.com/vllm-project/vllm/blob/main/docs/usage/metrics.md); [design/metrics.md](https://github.com/vllm-project/vllm/blob/main/docs/design/metrics.md)
- **piqc** (`paralleliq/piqc`, Apache-2.0, 31 stars, v1.12.0 2026-12-03, created 2025-11-02):
  - Self-description: "Free, read-only GPU waste scanner for Kubernetes inference clusters… Finds idle GPUs, oversized GPU tiers".
  - Waste types: "Idle allocation — pods holding GPU resources with near-zero compute utilization", "Tier misplacement", "Dark capacity — GPU nodes with no pods scheduled", fragmentation and pending GPU pods.
  - Report columns: GPU Util, MFU, $/1K tokens, $/hr, Idle $/day; it describes an MFU "healthy range: 30–60%".
  - Its summary labels low GPU utilisation as "Signals to investigate… (verify against traffic data)", while unallocated nodes and tier misplacement count as "Confirmed waste".
  - Source: [piqc README](https://github.com/paralleliq/piqc)
- piqc code (`src/piqc/generators/table_generator.py`):
  - `_IDLE_THRESHOLD = 60  # utilization % below which a GPU is considered idle`.
  - `MFU = observed_FLOPS / peak_FLOPS`, with `observed_FLOPS = 2 × param_count × generation_tokens_per_sec` (scraped from a single pod).
  - `idle_cost_per_day — GPU dollars spent on unused GPU time (1 - avg util), for every deployment`.
  - Peak TFLOPS comes from a built-in table, with A100 312 TFLOPS as the fallback.
  - Source: [table_generator.py](https://github.com/paralleliq/piqc/blob/main/src/piqc/generators/table_generator.py)
- piqc data collection and network behaviour:
  - GPU metrics are collected "from pods by executing nvidia-smi" ([gpu_collector.py](https://github.com/paralleliq/piqc/blob/main/src/piqc/collectors/gpu_collector.py)).
  - Opt-in benchmark telemetry posts to `https://telemetry.paralleliq.ai/v1/benchmarks` (`--contribute-benchmarks`) ([telemetry.py](https://github.com/paralleliq/piqc/blob/main/src/piqc/telemetry.py)).
  - An interactive "lead capture" prompt sends name, company and email when the user accepts; it is disabled when non-interactive or with `PIQC_NO_LEAD_CAPTURE` ([leadcapture.py](https://github.com/paralleliq/piqc/blob/main/src/piqc/leadcapture.py)).
- **GuideLLM** (`vllm-project/guidellm`, Apache-2.0, v0.8.1 2026-10-08): "SLO-aware Benchmarking and Evaluation Platform". It "Captures complete latency and token-level statistics for SLO-driven evaluation", has profiles `synchronous`, `concurrent`, `users`, `throughput`, `constant`, `poisson` and `sweep` ("Run a sweep that identifies the maximum performance and maximum rates for the model"), and ships scenarios such as `rhaiis/concurrent-1k-1k-equal` — [guidellm README](https://github.com/vllm-project/guidellm)
- **inference-perf** (`kubernetes-sigs/inference-perf`, Apache-2.0, v0.7.1 2026-11-28; wg-serving): TTFT, TPOT, ITL and normalised TPOT; input, output and total tokens/s; "Goodput Measurement: Measure rate of requests meeting your SLO constraints"; "Automatic Saturation Detection: Find the limits of your system via sweeps"; vLLM, SGLang and TGI server-side metrics — [inference-perf README](https://github.com/kubernetes-sigs/inference-perf)
- **llm-d-benchmark** v1.0.0 (2026-10-16, Apache-2.0) is the harness behind llm-d-autoscaling's test bed — [llm-d-benchmark](https://github.com/llm-d/llm-d-benchmark); [llm-d-autoscaling README](https://github.com/llm-d/llm-d-autoscaling/blob/main/README.md)
- `ray-project/llmperf` is archived (last release v2.0, 2023-12-06) — [GitHub](https://github.com/ray-project/llmperf)
- **Kepler** (CNCF Sandbox, Apache-2.0, v0.14.3 2026-12-04) monitors the energy use of Kubernetes workloads — [kepler](https://github.com/sustainable-computing-io/kepler)
- **KubeAI** (Apache-2.0, v0.25.1 2026-11-10) autoscales "based on the average active number of requests", with per-model `targetRequests` (example 250), `scaleDownDelaySeconds` and system `interval: 15s`, `timeWindow: 10m`. It holds requests during scale-from-zero — [KubeAI autoscaling docs](https://github.com/kubeai-project/kubeai/blob/main/docs/how-to/configure-autoscaling.md)

### Inferences
- With `--enable-mfu-metrics`, MBU per served model becomes `GB/s ÷ HBM peak` and MFU becomes `TFLOPS ÷ dense peak`. Both are physical, cost-free signals that fit the "GPU-hours physical, money at query time" rule. Decode-bound LLM serving is memory-bandwidth bound, so MBU is the more meaningful of the two for under-use. The estimates are analytic (from model shape and scheduled tokens), so label them as estimates, and they are off by default: enabling them needs a vLLM arg change, which is outside a read-only platform's control.
- piqc's formulas are not suitable as a production definition:
  - The 60% "idle" threshold contradicts llm-d's guidance that utilisation is pegged high under batching.
  - Its MFU counts only generation tokens (2·P·tok/s), ignoring prefill FLOPs.
  - Utilisation is a point-in-time nvidia-smi snapshot via pod exec, which conflicts with a strict read-only, no-exec policy.
  - It also pulls manifests from raw GitHub URLs, so it would need mirroring for air-gap.
  - What is worth reusing is its taxonomy: idle allocation vs tier misplacement vs dark capacity vs fragmentation, with "confirmed" vs "investigate" labelling.
- Benchmark-derived capacity (GuideLLM sweep, inference-perf goodput or saturation, Dynamo/AIBrix profiles, llm-d `V_P`) is the missing denominator for a principled under-use ratio: `observed_token_rate ÷ (replicas × SLO-compliant tokens/s per replica)`.

### Gaps
- I found no open-source Grafana dashboard that ships MBU/MFU panels for vLLM; only the PromQL hint in vLLM's source.
- I did not verify which vLLM model architectures `perf.py` supports, or its accuracy.
- I did not find an open-source tool that computes "tokens per GPU-hour" as a named metric. OpenCost's $/M-token is the nearest, and it is money-based.

## 11. Are there any open-source "under-utilized model" detectors or reports, and what formula do they use?

### Takeaway
Only two open-source tools explicitly *report* an under-used served model: piqc (heuristic: GPU util < 60%, idle $ = cost × (1 − util)) and OpenCost ≥1.121 (Utilization = usage-based ÷ allocation-based $/M tokens). Several controllers implicitly detect under-use to *act* on it by scaling down: the llm-d/KEDA saturation and in-flight thresholds, WVA V2 `scaleDownBoundary` 0.70 (deprecated), Dynamo's FPM idle and SLA × 0.8 rule, and AIBrix's optimizer. None produces an auditable per-model ledger of idle GPU-hours that keeps unknown separate from zero. The formulas exist; a report built on them does not.

### Cited Findings
- piqc: `_IDLE_THRESHOLD = 60`; idle cost per day = GPU dollars × (1 − avg util) for every deployment; MFU = 2 × params × generation tok/s ÷ peak FLOPS; low utilisation is labelled "signals to investigate (verify against traffic data)" — [table_generator.py](https://github.com/paralleliq/piqc/blob/main/src/piqc/generators/table_generator.py); [piqc README](https://github.com/paralleliq/piqc)
- OpenCost: "Utilization = usage-based cost per million tokens / allocation-based cost per million tokens"; allocation = `max(request, usage) × price + idle share + shared infra share`; GPU usage = `avg_over_time(DCGM_FI_PROF_GR_ENGINE_ACTIVE)` — [OpenCost blog](https://opencost.io/blog/opencost-llmd-inference-cost/); [inference-cost-tracking.md](https://github.com/opencost/opencost/blob/develop/docs/inference-cost-tracking.md); [metricsquerier.go](https://github.com/opencost/opencost/blob/develop/modules/prometheus-source/pkg/prom/metricsquerier.go)
- llm-d router: `EndpointScore = max(QueueDepth / QueueThreshold, KVCacheUsage / KVCacheThreshold)`, `PoolSaturation = Average(EndpointScore)` with defaults 5 and 0.8; concurrency detector `PoolSaturation = Aggregate Inflight Load / Aggregate Pool Capacity` — [utilization README](https://github.com/llm-d/llm-d-router/blob/main/pkg/epp/framework/plugins/flowcontrol/saturationdetector/utilization/README.md); [concurrency README](https://github.com/llm-d/llm-d-router/blob/main/pkg/epp/framework/plugins/flowcontrol/saturationdetector/concurrency/README.md)
- WVA v0.9 (deprecated): `scaleDownBoundary` 0.70, "Model-level utilization boundary below which scale-down is safe"; `scaleUpThreshold` 0.85; V1 spare-capacity triggers KV 0.10, queue 3 — [saturation-scaling-config.md @ release-0.9](https://github.com/llm-d/llm-d-autoscaling/blob/release-0.9/docs/developer-guide/saturation-scaling-config.md)
- Dynamo: `replicas = max(ceil(demand_rps / (throughput_target_utilization × per-worker capacity)), endpoint floor)`; scale down if all engines' estimated TTFT/ITL < SLA × sensitivity (`load_scaling_down_sensitivity = 80`, on a 0–100 scale, presumably meaning 0.8; the mapping was not verified in code); an idle pool means every fresh forward-pass observation is idle — [planner-design.md](https://github.com/ai-dynamo/dynamo/blob/main/docs/fern/pages/developer-guide/knowledge-base/modular-components/planner/planner-design.md); [defaults.py](https://github.com/ai-dynamo/dynamo/blob/main/components/src/dynamo/planner/config/defaults.py)
- AIBrix GPU optimizer: minimum-cost replica mix covering the observed request mix within the SLO, from per-GPU-type profiles (Mélange ILP); output `vllm:deployment_replicas` — [optimizer-based-autoscaling.rst](https://github.com/vllm-project/aibrix/blob/main/docs/source/features/scaling-performance/autoscaling/optimizer-based-autoscaling.rst)
- Run:ai: idle = full 30 s windows of zero GPU utilisation, summed (`runai_gpu_idle_seconds_per_workload`); not applied to inference — [Run:ai scheduling rules](https://run-ai-docs.nvidia.com/self-hosted/2.25/platform-management/policies/scheduling-rules)
- HPE ReclaimIdleResource (training): average DCGM utilisation < 10% over a 3600 s window, then preemptible by higher priority — [CNCF blog](https://www.cncf.io/blog/2026/01/20/reclaiming-underutilized-gpus-in-kubernetes-using-scheduler-plugins/)
- Open problem noted by OpenCost: "improving idle-GPU detection for LLM-specific patterns" is listed as ongoing work — [CNCF blog](https://www.cncf.io/blog/2026/08/05/opencost-1-121-0-first-of-a-kind-kubernetes-inference-cost-tracking/)

### Inferences
#### Formula families found, and what each says about "under-use"

| Family | Formula (as published) | Signals | Under-use reading | Weakness for LLMs |
|---|---|---|---|---|
| Hardware busy-time | `avg_over_time(DCGM_FI_PROF_GR_ENGINE_ACTIVE)` (OpenCost); `DCGM_FI_DEV_GPU_UTIL` (llm-d Tier-1, piqc via nvidia-smi); zero-util 30 s windows (Run:ai) | DCGM / nvidia-smi | low busy-time ⇒ idle | Near 100% whenever any batch runs (llm-d). Only catches near-zero traffic. |
| Saturation (roofline) | `max(queue/Qthr, KV/KVthr)` averaged over pod (llm-d utilisation detector) | `vllm:num_requests_waiting`, `vllm:kv_cache_usage_perc` | sustained low saturation ⇒ over-provisioned | Thresholds are tuning knobs; unweighted across heterogeneous pods. |
| Concurrency / capacity | in-flight ÷ Σ`maxConcurrency` (llm-d concurrency detector); running ÷ KEDA target (KServe 2/pod, llm-d 16); KubeAI active ÷ `targetRequests` | EPP in-flight, `vllm:num_requests_running` | ratio ≪ 1 ⇒ under-used | Capacity is a configured guess, not measured. |
| Demand ÷ SLO capacity | `ceil(demand / (util_target × per-worker capacity))` (Dynamo); profile × request mix → min-cost replicas (AIBrix); `tokens ÷ V_P` (llm-d token-aware); WVA V2 demand/capacity with 0.70 boundary | token counters + benchmark profile | required ÷ actual replicas ≪ 1 ⇒ under-used | Needs a per model × GPU × engine benchmark. |
| Latency headroom | scale down if all est. TTFT/ITL < sensitivity × SLA (Dynamo; default sensitivity 80 on a 0–100 scale) | TTFT/ITL histograms | large SLA headroom ⇒ over-provisioned | Needs an SLA per model. |
| Work efficiency | MFU = TFLOPS ÷ peak; MBU = GB/s ÷ peak BW (vLLM counters); piqc MFU = 2·P·gen tok/s ÷ peak | `vllm:estimated_*_per_gpu_total` | low MFU/MBU ⇒ GPU doing little useful work | Off by default; analytic estimate; low MFU is normal for decode. |
| Money | usage $/Mtok ÷ allocation $/Mtok (OpenCost); (1 − util) × $/hr (piqc) | token counters + allocation + price | ratio ≪ 1 ⇒ paying for idle | Mixes money into the signal; util input inherits DCGM's weakness. |

#### Implications for "is this served model under-using its GPUs?"
- No existing project answers the question as an auditable per-model report with GPU-hours, owner, lower bounds and "unknown ≠ zero". The building blocks are reusable:
  - The GIE/llm-d metric contract (queue, running, KV) gives engine-neutral load.
  - vLLM token counters give demand. Rate prompt and generation separately; don't add them as "work".
  - A benchmark capacity (GuideLLM sweep or inference-perf goodput at the SLO, or the KEDA target the owner configured) gives the denominator.
  - Optionally, vLLM MFU/MBU counters give a physical cross-check.
- A defensible, project-compatible definition (my synthesis, not found verbatim anywhere):
  - `required_replicas(t) = ceil(observed_demand(t) / per_replica_capacity_at_SLO)`, following Dynamo and AIBrix.
  - `idle_GPU_hours = Σ_t (actual_replicas(t) − max(required_replicas(t), min_floor)) × GPUs_per_replica × Δt`.
  - Report "capacity unknown" when no benchmark or KEDA target exists, rather than falling back to DCGM utilisation.
  - Report exact-zero-traffic intervals (the production-stack keepalive test, `rate(...) == 0`) separately as the high-confidence idle class. They need no capacity model.
- OpenCost ≥1.121 could serve as a cross-check, or an alternative money view, for the same models, since it joins on `llm-d.ai/model` and runs on in-cluster Prometheus/Thanos. Its GPU "usage" basis should not be used as the under-use signal, for the GR_ENGINE_ACTIVE reason above.
- Anything requiring an external SaaS or phone-home is unsuitable: piqc's continuous mode pushes to the Paralleliq platform with an API key, its telemetry and lead capture are opt-in, and the AIBrix and Dynamo control planes would be heavy second stacks. Everything else surveyed runs in-cluster.

### Gaps
- No primary-source survey of how widely these formulas are used in production.
- No open-source tool found that reports per-model idle GPU-hours over time (as opposed to an instantaneous $ rate) for served LLMs.
- I could not verify whether OpenCost's inference tracking handles multi-cluster/Thanos label sets or P/D-disaggregated deployments, or how it treats missing vLLM metrics (zero vs unknown).
