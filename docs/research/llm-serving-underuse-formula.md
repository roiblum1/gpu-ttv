# Judge served models against measured capacity

The current rule finds dead models well and measures under-use badly. It should be presented to managers as a dead-model detector, not as a measure of how well served models use their GPUs. Zero requests over a complete 24-hour count is a fact and should stay. The other two tests miss most of the waste they are meant to find. "Fewer than 1 request per GPU per hour" fires only when a deployment runs at about **0.02% of a published per-GPU serving rate**, which is **720 times below** the line Alibaba already treated as waste. "Under 25% of rated power" **cannot fire on an L40S or A100 PCIe that has a model loaded**. On a B200 it sits only 16 W above loaded idle, and on an H100 it means roughly "busy less than 15–30% of the time", while a replica decoding one stream all day passes. No open-source project or paper publishes a formula for an under-used served model. OpenCost 1.121 and piqc report something close; NVIDIA Dynamo, AIBrix, llm-d and KServe with KEDA detect under-use only in order to scale. The one published building block they all share is **capacity at a latency SLO**, which DistServe calls goodput. The replacement is a set of four measures, each evaluated per hour:

- **Idle hours:** no real requests in the hour. This needs no capacity figure.
- **Load ratio:** U = observed tokens/s ÷ benchmarked tokens/s at the SLO.
- **Over-provisioned GPU-hours:** replicas held minus replicas needed.
- **Saturation guards:** so that a busy hour is never counted as waste.

Wherever no benchmark exists, the result reads "capacity unknown". Change the time grain and demote the power test first: neither needs a benchmark or a new permission. Until those changes land, today's "barely used" number is a floor on serving waste, not its size.

*Evidence labels:*

- ***published*:** a peer-reviewed paper, vendor or project documentation, or project source code.
- ***preprint*:** an arXiv paper with no stated peer review.
- ***secondary*:** a third-party page or search excerpt not checked against its original.
- ***inferred*:** arithmetic or synthesis in this report that no source states.

*Facts about this tool cite its own files.*

## One request per GPU-hour sits 720 times below Alibaba's waste line

The zero-request test (`NO_REAL_DEMAND`) is the sound part. A complete count of zero requests is not an estimate. It needs no capacity model, and it matches how published idle detectors work: NVIDIA's internal fleet treats a workload as idle after "a full hour of continuous GPU inactivity" ([NVIDIA](https://developer.nvidia.com/blog/making-gpu-clusters-more-efficient-with-nvidia-data-center-monitoring/)) *(published)*. Three caveats apply.

- **Synthetic traffic counts as use.** The EPP counters and their synthetic-traffic filter were dropped, so every served model is flagged `user_attribution_unverified` (`docs/adr/0009-five-teams-and-manager-dashboards.md`). A health probe or warm-up script can make a dead model look used.
- **Failed requests count as demand.** `vllm:request_success_total` keeps a series for every finish reason, including `abort` and `error` ([vLLM loggers.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/metrics/loggers.py)) *(published)*. The tool counts these as demand (assumption A1 in `docs/discovery.md`), so a client stuck in a retry loop keeps a broken model "in use".
- **The 24-hour window is too coarse.** One request at 09:00 clears a model for the whole day.

The one-request line is where the rule stops working. Two published scales show how low it sits:

- **DistServe** defines goodput as the highest request rate a system sustains while 90% of requests meet both the TTFT and TPOT SLOs, and uses goodput per GPU as its cost metric. The colocated baseline in its worked example serves about **1.6 requests/s per A100**, roughly **5,760 requests per GPU-hour** ([DistServe, OSDI 2024](https://arxiv.org/html/2401.09670)) *(published)*.
- **Alibaba's Aegaeon study** found that 94.1% of 779 models received only 1.35% of 167.6M requests, yet held **17.7% of 30,000 GPUs**. These models averaged under **0.2 requests/s per GPU (720 per GPU-hour)**, while a single model can reach "several requests per second per GPU instance". Pooling them cut one service from 1,192 GPUs to 213 ([Aegaeon, SOSP 2025](https://ennanzhai.github.io/pub/sosp25-aegaeon.pdf)) *(published)*.

Against those scales, 1 request per GPU-hour flags a deployment only at about 0.02% of a published capacity, 720 times below what Alibaba pooled away *(inferred)*. In time terms, Aegaeon's busy-probability formula `1 − e^(−λT)`, with a 17 s mean request time, gives a duty cycle of about **0.5%** at one request per hour *(inferred from the published formula)*. ADR-0009 says openly that this line was chosen as "the most lenient line that still catches the models nobody uses". The problem is that managers read the result as the size of serving waste.

Requests are also the wrong unit:

- **Request size varies about tenfold.** In Azure production traces, coding requests had a median of 1,500 prompt and 13 output tokens; conversation requests had 1,020 and 129. That is a tenfold spread in decode work per request ([Splitwise, ISCA 2024](https://arxiv.org/html/2311.18677)) *(published)*.
- **Batching changes what a replica can absorb.** On one A100, batch 64 delivered 14× the throughput of batch 1 at 4× the latency ([Databricks](https://www.databricks.com/blog/llm-inference-performance-engineering-best-practices)) *(published, vendor blog)*.
- **Embedding and reranker models generate no tokens.** Their output path records prompt tokens and TTFT but no generated tokens ([vLLM output_processor.py](https://github.com/vllm-project/vllm/blob/main/vllm/v1/engine/output_processor.py)) *(published)*. One HTTP request can carry many inputs, so their load is in prompt tokens *(inferred)*.
- **A 24-hour average hides shape.** A model at full capacity for 2 hours and idle for 22 averages the same 8% as one at 8% all day. The right fix differs: scale to zero at night for the first, a smaller GPU or pooling for the second *(inferred)*.

| Test | What it really detects | Main failure | Verdict |
|---|---|---|---|
| 0 requests in 24 h | A model nobody called all day | Probes and failed calls count as use; one call clears 23 idle hours | Keep; evaluate per hour |
| < 1 request per GPU per hour over 24 h | Deployments at about 0.02% of a published capacity | Wrong unit and scale; ignores batching, request size and model type | Keep only as a "nearly dead" label |
| ≥ 1 request but < 25% of rated power over 24 h | GPUs within a few points of loaded idle | Cannot fire on L40S or A100 PCIe; misses steady light decode; passes silently when power is missing | Remove as a waste trigger |

## A loaded idle GPU already draws 17–29% of its rating

The power test assumes rated power is the right denominator, and measurements say it is not. Any vLLM server opens a CUDA context, and an open context pins the SM clock at full boost. A GPU with a model loaded and no requests therefore draws far more than its bare idle power ([The Model Parking Tax, arXiv 2605.23918](https://arxiv.org/html/2605.23918)) *(preprint)*:

| GPU (rated) | Bare idle | Loaded, no requests | Share of rating | 25% line | Can the test fire on a loaded idle GPU? |
|---|---|---|---|---|---|
| H100 SXM (700 W) | 72–73 W | 122 W lab, 146 W production | 17–21% | 175 W | Yes, with 30–50 W of margin |
| B200 (1000 W) | 182 W | 234 W | 23% | 250 W | Barely: 16 W of margin |
| A100 PCIe (300 W) | 54 W | 80 W | 27% | 75 W | No |
| L40S (350 W) | 36 W | 103 W | 29% | 87.5 W | No |

Other preprints broadly agree, with one outlier:

- **xPU-athalon** puts idle at about **20% of TDP** on A100, H100 and MI300, decode at **50–60%** and prefill at **75–100%** ([arXiv 2604.10852](https://arxiv.org/html/2604.10852)) *(preprint)*.
- **The outlier:** a 2026 preprint, seen only in an excerpt, puts H100 idle near 43% ([arXiv 2603.17280](https://arxiv.org/pdf/2603.17280)) *(secondary)*. If that holds on our cards, the rule never fires.

Take an H100 whose loaded floor is about 125 W. Its 24-hour mean crosses 175 W at a duty cycle of about 29% if active draw is 300 W, or about 14% at 480 W. On an H100, the test therefore means "busy less than 15–30% of the time" *(inferred)*.

The test also misses the case it was added for: requests that arrive but use the GPU poorly.

- **Decode power barely tracks load.** Decode is memory-bound, and its power "does not vary when increasing the number of tokens to process". Cutting an H100's power cap from 700 W to 350 W barely affects token latency ([Splitwise](https://arxiv.org/html/2311.18677)) *(published)*.
- **Another dataset shows a rise.** Data derived from the ML.ENERGY leaderboard shows H100 decode power rising from about 300 W at batch 1 to about 600 W at batch 128 ([vLLM Semantic Router power model](https://vllm-sr.ai/docs/v0.3/fleet-sim/power-model/)) *(secondary)*. The shape of the curve therefore depends on the setup.
- **Either way, light decode passes.** A replica decoding one stream all day draws about 43–60% of its rating. It passes the test while using a small fraction of its batch capacity *(inferred)*.
- **Daily averaging flags the wrong pattern.** Twenty-three idle hours at 20% plus one busy hour at 55% average 21.5%, so that model is flagged; the steady single-stream replica is not *(inferred)*.

The other GPU signals cannot fill the gap:

- **Framebuffer use proves only that a model is resident.** vLLM reserves 90% of memory by default (92%, or 100% with the extensible KV cache, on current main) ([vLLM cache.py](https://github.com/vllm-project/vllm/blob/main/vllm/config/cache.py)) *(published)*, so `FB_USED` is high whether or not the model is used.
- **`GPU_UTIL` and `GR_ENGINE_ACTIVE` measure duty cycle.** They answer "is any kernel running?" ([NVIDIA/DCGM issue #64](https://github.com/NVIDIA/DCGM/issues/64)) *(published)*. llm-d's guide says GPU utilisation "is often pegged near 100% during active batching regardless of actual load" ([llm-d](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/README.md)) *(published)*.
- **Busy is not the same as working.** A profiling study of vLLM decode on an H100 found the decode GEMMs about 72% SM-busy while using about **7.9% of compute** and **64% of DRAM throughput** ([arXiv 2609.12923](https://arxiv.org/abs/2609.12923)) *(preprint)*.

The most faithful DCGM gauge of decode intensity is therefore `DCGM_FI_PROF_DRAM_ACTIVE`, which NVIDIA says peaks around 0.8 in practice ([DCGM feature overview](https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/feature-overview.html)) *(published)*. For prefill and embedding work, tensor-pipe activity plays that role.

Four implementation details in this tool make the power test worse:

- **It will lose its metric on upgrade.** dcgm-exporter 4.9.0 (6 Nov 2026) renamed `DCGM_FI_DEV_POWER_USAGE` to `DCGM_FI_DEV_BOARD_POWER_WATTS`, changed utilisation from a percentage to a 0–1 ratio, and added `DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS` ([release 4.9.0](https://github.com/NVIDIA/dcgm-exporter/releases/tag/4.9.0)) *(published)*. `src/ttv/sources/thanos.py` hard-codes the old power and power-limit names. When power is missing, `_serving` in `src/ttv/gpu_rows.py` returns `SERVING_IN_USE` with no flag, so a GPU Operator upgrade would switch the test off silently.
- **The 24-hour mean has no coverage check.** It is an `avg_over_time` of a gauge that dcgm-exporter collects every 30 s by default ([dcgm-exporter defaults](https://github.com/NVIDIA/dcgm-exporter/blob/main/internal/pkg/appconfig/defaults.go)) *(published)*, taken with no sample count. Exporter restarts and gaps bias it unseen. `increase()` of the energy counter would give exact mean watts *(inferred)*.
- **Partial readings look complete.** `_by_gpus` in `src/ttv/cluster_view.py` averages only the pods that have a reading.
- **The idle floors are bare-idle values.** The floors in `config/policy.example.yaml` (H100 80 W, B200 185 W) match bare idle, not loaded idle. On the power page, an H100 serving zero requests therefore reads about 7–11% "work" *(inferred)*.

## No project publishes an under-use score, but all share capacity at SLO

The direct answer to "is there an open-source project for this" is no. Only two tools report an under-used served model, and neither fits.

**OpenCost 1.121** (July 2026) added opt-in LLM cost tracking that reads vLLM token counters. It defines "Utilization = usage-based cost per million tokens / allocation-based cost per million tokens" ([OpenCost blog](https://opencost.io/blog/opencost-llmd-inference-cost/)) *(published)*. Three things keep it from fitting:

- Its GPU usage is `avg_over_time(DCGM_FI_PROF_GR_ENGINE_ACTIVE)` ([metricsquerier.go](https://github.com/opencost/opencost/blob/develop/modules/prometheus-source/pkg/prom/metricsquerier.go)) *(published)*, the duty cycle that llm-d calls unreliable.
- It mixes money into the signal.
- The project lists "improving idle-GPU detection for LLM-specific patterns" as ongoing work ([CNCF](https://www.cncf.io/blog/2026/08/05/opencost-1-121-0-first-of-a-kind-kubernetes-inference-cost-tracking/)) *(published)*.

**piqc** calls a GPU idle below 60% utilisation, using an `nvidia-smi` snapshot taken by exec into pods. It computes MFU from generated tokens only ([table_generator.py](https://github.com/paralleliq/piqc/blob/main/src/piqc/generators/table_generator.py)) *(published)*. Exec breaks our read-only rule, and its opt-in phone-home telemetry is unsuitable for an air-gapped site ([telemetry.py](https://github.com/paralleliq/piqc/blob/main/src/piqc/telemetry.py)) *(published)*. Its one reusable idea is to label low utilisation "signals to investigate (verify against traffic data)" rather than confirmed waste ([piqc](https://github.com/paralleliq/piqc)), which matches this tool's "to check" group (`docs/adr/0014-daily-report.md`).

The autoscalers detect under-use only in order to act on it, and they converge on one equation:

- **NVIDIA Dynamo's planner** sizes `replicas = max(ceil(demand_rps / (throughput_target_utilization × per-worker capacity)), floor)`. Capacity here is "the request rate that the perf model estimates one worker sustains under the SLA targets" ([Dynamo planner design](https://github.com/ai-dynamo/dynamo/blob/main/docs/fern/pages/developer-guide/knowledge-base/modular-components/planner/planner-design.md)). Its overview states that "request count alone does not describe how much capacity a workload needs" ([Dynamo planner overview](https://github.com/ai-dynamo/dynamo/blob/main/docs/fern/pages/developer-guide/knowledge-base/modular-components/planner/overview.md)) *(published)*.
- **AIBrix's optimizer** solves for the cheapest mix of replicas that covers the observed request mix within an SLO, using benchmark profiles per GPU type ([AIBrix](https://github.com/vllm-project/aibrix/blob/main/docs/source/features/scaling-performance/autoscaling/optimizer-based-autoscaling.rst)) *(published)*.
- **The llm-d router** scores each endpoint's saturation as `max(queue / 5, KV usage / 0.8)` ([llm-d-router](https://github.com/llm-d/llm-d-router/blob/main/pkg/epp/framework/plugins/flowcontrol/saturationdetector/utilization/README.md)) *(published)*.
- **llm-d's Workload Variant Autoscaler**, now deprecated, carried the only published scale-down line found: a model-level utilisation of **0.70**, "below which scale-down is safe" ([WVA v0.9](https://github.com/llm-d/llm-d-autoscaling/blob/release-0.9/docs/developer-guide/saturation-scaling-config.md)) *(published, deprecated)*.

KEDA recipes disagree on both the signal and the number. KServe targets 2 running requests per pod ([KServe](https://kserve.github.io/website/docs/model-serving/generative-inference/autoscaling)), llm-d's OpenShift overlay 16 in-flight requests ([llm-d overlay](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/keda-epp/optimized-baseline/overlays/ocp/inflight/scaledobject.yaml)), and production-stack a queue of 5 ([production-stack](https://github.com/vllm-project/production-stack/blob/main/docs/source/use_cases/autoscaling-keda.rst)) *(published)*. These are per-deployment tuning knobs, not portable constants.

Published idle definitions all mean "activity near zero for a window", never a share of rated power:

- **NVIDIA:** one hour of continuous inactivity.
- **Red Hat's gpu-pruner:** peak engine activity under 1% for 35 minutes ([Red Hat Developer](https://developers.redhat.com/articles/2026/08/31/stop-wasting-gpu-allocation-in-kubernetes-with-gpu-pruner)) *(published)*.
- **Run:ai:** whole 30-second windows at zero utilisation. Run:ai does not apply this rule to inference at all ([Run:ai](https://run-ai-docs.nvidia.com/self-hosted/2.25/platform-management/policies/scheduling-rules)) *(published)*.

No source checked for this report validated a power-based idle line. None of the NVIDIA, Red Hat, Google, academic or open-source sources read publishes an "under X% of capacity" threshold for inference. The formula pieces exist: goodput, required replicas, saturation scores, and memory-bandwidth utilisation ([Databricks](https://www.databricks.com/blog/llm-inference-performance-engineering-best-practices)). Nobody has assembled them into an auditable per-model ledger that keeps unknown apart from zero. Any under-use threshold is a policy choice and must be labelled as one *(inferred)*.

## Four hourly measures replace the 24-hour rule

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

### Calibrate capacity per model, GPU and request shape

Capacity is the highest load at which p95 TTFT and p95 ITL still meet the SLO. Measure it per model, GPU type, precision, TP/PP/DP layout, vLLM version, request shape and SLO. The tools exist and run offline once their images are mirrored:

- `vllm bench sweep serve_workload`. Its docs say `--workload-var max_concurrency` "produces more reliable results" ([vLLM sweeps](https://github.com/vllm-project/vllm/blob/main/docs/benchmarking/sweeps.md)).
- GuideLLM's `sweep` profile ([GuideLLM](https://github.com/vllm-project/guidellm)).
- inference-perf, with its goodput constraints ([inference-perf](https://github.com/kubernetes-sigs/inference-perf)).
- AIPerf's `max-concurrency-under-sla` recipe ([AIPerf](https://github.com/ai-dynamo/aiperf/blob/main/docs/sweeping/search-recipes.md)). AIPerf replaces GenAI-Perf, which is deprecated ([perf_analyzer](https://github.com/triton-inference-server/perf_analyzer)) *(published)*.

Take the request shape from the `vllm:request_prompt_tokens` and `vllm:request_generation_tokens` histograms and generate synthetic text of that shape. That way no prompt content is read and no dataset is downloaded. Until owners state their SLOs, MLPerf's pairs are reasonable defaults: TTFT 2 s / TPOT 100 ms for conversational Llama 3.1 8B (500 ms / 30 ms interactive), and 2 s / 200 ms for Llama 2 70B ([MLCommons rules](https://github.com/mlcommons/inference_policies/blob/master/inference_rules.adoc)) *(published)*.

A benchmark loads a serving deployment, which counts as a write under this project's rules. The approved lab cluster runs vLLM on CPU, so capacity needs an approved window on real GPUs. Store each result as a versioned row labelled `lab-tested`. Until a row exists, two weaker denominators may stand in, each shown with its label:

- **Owner-configured:** the owner's own KEDA target per replica.
- **Documented:** a published prior. For example, Red Hat's MLPerf v5.1 run of Llama 3.1 8B FP8 on one H100 with vLLM 0.10.0 sustained **5,104 tokens/s** under the Server SLO, and an L40S sustained **1,207**. The workload averaged 778 input and 73 output tokens ([Red Hat](https://www.redhat.com/en/blog/efficient-and-reproducible-llm-inference-red-hat-mlperf-inference-v51-results)) *(published)*.

Re-benchmark when the vLLM version changes or when the ratio of computed prompt tokens to output tokens drifts beyond a policy band, such as ±30% *(inferred)*.

Calibrate the two thresholds, 0.10 and ρ = 0.70, in a dry run of at least seven days:

- **Look at hourly distributions of U per model class.** These replace the requests-per-GPU-hour percentiles planned in `docs/discovery.md` (I2).
- **Check the verdicts against models whose owners know the answer:** one known-busy, one known-idle and one known-bursty.
- **Cross-check U against concurrency.** L(h) should agree with the mean of `vllm:num_requests_running`.
- **Store hourly aggregates in Postgres for the calibration history.** The sandbox's user-workload Prometheus held 1.05 days, and the engine keeps 25 hours of counter samples (`docs/discovery.md`). Neither covers a week.
- **Learn each GPU's loaded-idle power floor.** Take its power during hours with a model resident and engine activity near zero, instead of using datasheet or bare-idle values.

### Unknown stays unknown at every input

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

## Change the time grain and the power rule first

The cheapest changes come first:

1. **Move the zero-traffic test to an hourly grain.** The engine already keeps per-pod counter readings for 25 hours in `serving_counter_samples`. Idle hours per deployment therefore need no new source, no new permission and no benchmark. This turns `NO_REAL_DEMAND` from a once-a-day verdict into GPU-hours, and it should be the largest single increase in counted serving waste with the fewest disputes *(inferred)*.
2. **Stop charging `LOW_USE` on `basis: power`.** Keep power as evidence, and fix how it is read:
   - Compute the mean from the energy counter.
   - Add a coverage count.
   - Accept both the pre-4.9 and post-4.9 DCGM names.
   - Read the enforced power limit.
   - Learn loaded-idle floors per GPU.
   - Flag missing power instead of passing the model.
3. **Read the token and time counters already in each pod's `/metrics` response:**
   - `generation_tokens_total`
   - `prompt_tokens_by_source_total{source="local_compute"}`
   - `request_inference_time_seconds_sum`
   - `num_requests_waiting_by_reason`
   - `kv_cache_usage_perc`
   - `num_preemptions_total`
   - `engine_sleep_state`

   This is the same GET the engine makes today. Store hourly aggregates so a week of history exists.
4. **Build the capacity table for the models holding the most GPU-hours.** Start with documented priors and owners' KEDA targets, each labelled. Add benchmarks as approved GPU windows allow.
5. **Turn on U and over-provisioned GPU-hours only after a dry run of at least seven days and a review.** Then retire the one-request line, or keep it as a "nearly dead" label.

Each step is a policy change. Bump `policy_version` and update ADR-0002 rows 18–19, ADR-0009 and `config/policy.example.yaml` in the same change, and keep the `scan.waste` log fields stable (ADR-0011).

For managers, report three GPU-hour numbers, never summed into one:

- **Idle hours:** certain.
- **Over-provisioned hours:** an estimate, shown with its capacity basis and evidence label.
- **Hours of unknown use:** shown as "No data".

Beside them, show GPU-hours held for availability, as a decision that belongs to managers.

## Conclusion

The published production data says the largest serving waste is structural, not marginal: one dedicated replica for each rarely used model is how Alibaba ended up with 17.7% of its GPUs serving 1.35% of its requests. A per-hour idle count plus a "held for availability" column will make that structure visible in this fleet. Fixing it is a decision for managers, not a tuning knob for the tool. The options are scale to zero (a KEDA minimum of 0, or production-stack's traffic keepalive), pooling several models per GPU, or a MIG slice for small models. A 7B FP16 model needs 14 GB, and an H200 can be cut into seven 1g.18gb slices ([NVIDIA MIG profiles](https://docs.nvidia.com/datacenter/tesla/mig-user-guide/latest/supported-mig-profiles.html)), though no source measured throughput at an SLO on such a slice. The tool's job is to keep those three things apart: certain idle hours, over-provisioning that depends on a capacity figure, and availability choices.

The capacity table is the one expensive piece, and it pays twice. The same rows that score under-use also answer the question managers ask before every GPU purchase: how many GPUs does this model need at this traffic? Power, meanwhile, moves from verdict to witness. It is useful for confirming that a card is idle or working, and for the energy view. It is never the reason a served model is called waste.
