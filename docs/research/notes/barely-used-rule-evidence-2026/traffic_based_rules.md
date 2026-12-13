# Traffic-based rules for calling a served LLM idle or under-used (evidence as of 2026-12-13)

Method note. Source code and docs of open-source projects were read on 2026-12-13 with `gh api` at the release tag named for each fact. Vendor documentation was fetched the same day. Most vendor pages carry no date; where that is so, the note says "undated, fetched 2026-12-13". Labels:

- *published*: official docs, source code, or a peer-reviewed paper.
- *preprint*: arXiv with no stated peer review.
- *secondary*: a search-engine summary or third-party blog not checked against its original.
- *inferred*: my arithmetic or synthesis.

Facts carried over from the earlier report (`docs/research/llm-serving-underuse-formula.md`) are marked "(carried over)". They were not re-fetched.

The rule under test: over 24 h a served model is "barely used" if it had 0 requests, or fewer than 1 request per GPU per hour (`vllm:request_success_total` summed over its pods), or its GPUs averaged under 25% of rated power.

## Q1. Which signals do current (2025–2026) serving stacks and platforms use to scale a served model down or to zero, or to flag it idle, and with what thresholds and windows?

### Takeaway
Every current autoscaler and managed platform checked decides "idle" from **traffic** (requests, in-flight or concurrent requests, or queue), and sizes load from queue, KV-cache or token signals. **No idle decision uses GPU power, and none averages over 24 hours.** Scale-to-zero means "no requests (or no active trigger) for T". T defaults to 30–60 s in Knative, 5 min in KEDA and Azure Container Apps, 15 min in Baseten, and **1 hour** in Hugging Face, Vertex AI and Fireworks. Configurable maxima are 1 h (Run:ai, Baseten) and 8 h (Vertex AI). The only multi-day horizon found is Vertex AI's automatic undeploy of a model kept at zero for 30 days.

### Cited Findings

**Kubernetes building blocks**
- **KEDA** (v2.21.1, 2026-11-15; docs 2.21) *(published)* ([KEDA ScaledObject spec 2.21](https://github.com/kedacore/keda-docs/blob/main/content/docs/2.21/reference/scaledobject-spec.md); [KEDA scaling concepts 2.21](https://github.com/kedacore/keda-docs/blob/main/content/docs/2.21/concepts/scaling-deployments.md)):
  - `cooldownPeriod` defaults to 300 s: "The period to wait after the last trigger reported active before scaling the resource back to 0". `pollingInterval` defaults to 30 s, and `idleReplicaCount` supports only 0.
  - Activation (0↔1) is decided by `activationThreshold`, which defaults to 0. Activation happens only when the metric is greater than that value. "If the minimum replicas is >= 1, the scaler is always active and the activation value will be ignored."
- **Knative Serving KPA** (config on `main`; latest release knative-v1.24.2, 2026-12-08) *(published)* ([knative autoscaler ConfigMap](https://github.com/knative/serving/blob/main/config/core/configmaps/autoscaler.yaml)):
  - Defaults are `enable-scale-to-zero: "true"`, `stable-window: "60s"`, `scale-to-zero-grace-period: "30s"`, `scale-to-zero-pod-retention-period: "0s"`, `scale-down-delay: "0s"` and `container-concurrency-target-default: "100"`.
  - The grace period applies after "the revision stopped receiving requests for stable window". So with defaults, a revision with no requests for about 60 s, plus up to 30 s, goes to zero. The signal is request concurrency.
- **KServe** (v0.22.0-rc1, 2026-12-09) *(published)* ([llm_inference_service_types.go](https://github.com/kserve/kserve/blob/v0.22.0-rc1/pkg/apis/serving/v1alpha2/llm_inference_service_types.go)):
  - The `LLMInferenceService` `ScalingSpec` comments say "MinReplicas is the minimum number of replicas for the deployment during active scaling… For idle scale-down, use KEDA's idleReplicaCount instead."
  - Direct KEDA scaling requires at least one user-defined trigger. The deprecated WVA fields are kept only for compatibility.
  - KServe's documented LLM example targets `vllm:num_requests_running` = 2 per pod, minReplicas 1 ([KServe docs](https://kserve.github.io/website/docs/model-serving/generative-inference/autoscaling)) *(published, carried over)*.

**llm-d** (llm-d v1.1.0, 2026-12-07; llm-d-autoscaling v1.1.0, 2026-12-03)
- WVA is deprecated on `main`, and "KEDA is the autoscaling engine… reading inference metrics (queue depth, KV-cache utilization, and other vLLM/EPP signals) straight from Prometheus… No custom controller sits in that path" ([llm-d-autoscaling README](https://github.com/llm-d/llm-d-autoscaling/blob/main/README.md)) *(published)*.
- Scale-to-zero is optional:
  - "KEDA can remove all model server replicas when traffic is idle and reactivate the Deployment from an EPP Flow Control queue". "`cooldownPeriod` controls scale-down to zero; it does not control ordinary HPA scale-down while the minimum replica count is one or greater".
  - The ScaledObjects set scale-up and scale-down `stabilizationWindowSeconds` to 300 s.
  - "Scale-to-zero should be enabled only after one-to-N scaling is validated. Model cold-start time becomes request latency".
  - Source: [llm-d keda-epp architecture](https://github.com/llm-d/llm-d/blob/main/docs/architecture/autoscaling/keda-epp.md) *(published)*.
- Support for scale to zero varies by signal: "Supported" for in-flight/queue, "Supported (Needs Validation)" for two signals, "Not supported (`minReplicaCount` is at least 1)" for uncached-concurrency, and "Supported (via KEDA)" for SLO-aware ([llm-d workload-autoscaling README](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/README.md)) *(published)*. All shipped overlays use `minReplicaCount: 1` *(carried over)*.
- The same README describes an experimental Kueue setup in which "an idle model's GPUs are lent to a busy one and reclaimed by preemption" ([llm-d workload-autoscaling README](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/README.md)) *(published)*.
- llm-d's KEDA triggers are `llm_d_epp_inflight_requests` 16, queue size 1, pool saturation 0.7, token backlog 1.5 s and KV 0.8. llm-d also states that GPU utilisation "is often pegged near 100% during active batching regardless of actual load" ([llm-d](https://github.com/llm-d/llm-d/blob/main/guides/workload-autoscaling/README.md)) *(published, carried over)*.

**NVIDIA Dynamo planner** (v1.7.1, 2026-12-04) *(published)*
- Source: [planner-guide.md](https://github.com/ai-dynamo/dynamo/blob/v1.7.1/docs/fern/pages/developer-guide/knowledge-base/modular-components/planner/planner-guide.md); [defaults.py](https://github.com/ai-dynamo/dynamo/blob/v1.7.1/components/src/dynamo/planner/config/defaults.py).
- Defaults are `min_endpoint = 1` ("May be `0` for scale-to-zero compatibility") and `throughput_adjustment_interval_seconds = 180`.
- Idleness is read from engine forward-pass-metric (FPM) heartbeats and router request counters:
  - "Missing observations do not count as idle." "An explicit counter value of zero remains a valid idle observation."
  - "Fresh idle FPM can reduce an SLA pool without waiting for a cold performance model. A valid zero-demand throughput prediction can also reduce a pool without a capacity estimate."
  - "These model-independent idle paths retain at least one worker per active role, even when `min_endpoint: 0`".
- Sizing is request-rate ÷ per-worker capacity at SLA; the default policy reacts to queue depth and KV utilisation. The planner overview says "Request count alone does not describe how much capacity a workload needs" *(carried over)*.

**AIBrix** (v0.8.0, 2026-10-13) *(published)*
- KPA, APA and HPA scale on `num_requests_running`, `num_requests_waiting` and `gpu_cache_usage_perc`.
- The KPA example uses a 600 s stable window and a 60 s panic window (`observeWindowSeconds`/`panicWindowSeconds`).
- Time-of-day `spec.schedules` override min/max replicas.
- Source: [metric-based-autoscaling.rst](https://github.com/vllm-project/aibrix/blob/v0.8.0/docs/source/features/scaling-performance/autoscaling/metric-based-autoscaling.rst); [autoscaling.rst](https://github.com/vllm-project/aibrix/blob/v0.8.0/docs/source/features/scaling-performance/autoscaling/autoscaling.rst).

**vLLM production-stack** (chart vllm-stack-0.1.14, 2026-11-07) *(published, carried over)* ([autoscaling-keda.rst](https://github.com/vllm-project/production-stack/blob/main/docs/source/use_cases/autoscaling-keda.rst))
- The KEDA trigger is `vllm:num_requests_waiting`, threshold 5.
- The scale-to-zero recipe uses `minReplicaCount: 0` and a "traffic-based keepalive" `sum(rate(vllm:num_incoming_requests_total[1m]) > bool 0)`. That keepalive is "any request in the last minute"; the tutorial sets `cooldownPeriod: 360`.

**NVIDIA Run:ai** (API 2.26) *(published)* ([Run:ai inferences API 2.26](https://run-ai-docs.nvidia.com/api/2.26/workloads/inferences))
- Inference autoscaling metric is "one of the built-in metrics of 'throughput', 'concurrency' or 'latency', or any other available custom metric". "Only the 'throughput' and 'concurrency' metrics support scale-to-zero".
- When minReplicas is 0 and maxReplicas is 1, scaling follows network activity.
- `minReplicas` defaults to 1, and 0 allows scale-to-zero.
- `scaleToZeroRetentionSeconds` is "The minimum amount of time… the last replica will remain active after a scale-to-zero decision" (0–3600, default 0). `scaleDownDelaySeconds` ranges 0–3600, and `metricThresholdPercentage` defaults to 70.
- Run:ai's idle-GPU rule (zero GPU utilisation counted in whole 30 s windows) applies to Workspaces and Training, **not Inference** ([Run:ai 2.25 scheduling rules](https://run-ai-docs.nvidia.com/self-hosted/2.25/platform-management/policies/scheduling-rules)) *(published, carried over)*.
- The 2.25 inference overview gives no idle timeout for inference ([Run:ai 2.25 inference overview](https://run-ai-docs.nvidia.com/self-hosted/2.25/workloads-in-nvidia-run-ai/using-inference/nvidia-run-ai-inference-overview.md)) *(published)*.

**Amazon SageMaker AI inference components** (feature launched Nov/Dec 2024; older than 2025 but still the current doc, fetched 2026-12-13) *(published)*
- Source: [Scale an endpoint to zero instances](https://docs.aws.amazon.com/sagemaker/latest/dg/endpoint-auto-scaling-zero-instances.md).
- Scale-to-zero needs inference components and `MinInstanceCount` 0.
- The documented scale-in policy is target tracking on `SageMakerInferenceComponentInvocationsPerCopy` with `TargetValue: 1`, `ScaleInCooldown: 300` and `ScaleOutCooldown: 300`.
- Scale-out from zero uses a step policy on a CloudWatch alarm: `NoCapacityInvocationFailures` Sum > 1 over a 60 s period, 1 datapoint. "SageMaker AI emits this metric when an endpoint receives an inference request, but the endpoint has no active instances". Provisioning "takes several minutes".
- "Standard metrics, such as the `InvocationsPerInstance` metric, emit data once every minute"; the high-resolution concurrency metrics emit every 10 s. Requests are counted "until the model sends the last token" ([Define a scaling policy](https://docs.aws.amazon.com/sagemaker/latest/dg/endpoint-auto-scaling-add-code-define.html)) *(published)*.
- The AWS launch blog's scale-in timing could not be read (page body not returned) ([AWS ML blog](https://aws.amazon.com/blogs/machine-learning/unlock-cost-savings-with-the-new-scale-down-to-zero-feature-in-amazon-sagemaker-inference)).

**Google Vertex AI** (autoscaling page, undated, fetched 2026-12-13) *(published)* ([Vertex AI autoscaling](https://docs.cloud.google.com/vertex-ai/docs/predictions/autoscaling))
- Scale to zero is in Preview: `min_replica_count=0` and "the workload scales to zero replicas when there is no traffic".
- `idle_scaledown_period` (the duration of no traffic before scaling to zero) defaults to **1 h**, with a minimum of 5 min and a maximum of 8 h. `min_scaleup_period` also defaults to 1 h.
- "Models scaled to zero for more than 30 days are automatically undeployed." Requests that reach a model at zero get HTTP 429.
- Autoscaling targets are CPU utilisation (default 60%), GPU duty cycle (default 60%), and DCGM GPU utilisation (Preview). The rest are traffic signals: vLLM KV-cache usage (Preview), vLLM requests waiting (Preview), requests per minute per replica, and Pub/Sub queue size. The system adjusts every 15 s using the highest value in the previous 5-minute window.
- The v1beta1 API gives `IdleScaledownPeriod` limits of 300–28,800 s ([ScaleToZeroSpec](https://cloud.google.com/dotnet/docs/reference/Google.Cloud.AIPlatform.V1Beta1/latest/Google.Cloud.AIPlatform.V1Beta1.DedicatedResources.Types.ScaleToZeroSpec)) *(secondary, via search summary)*.

**GKE LLM inference autoscaling best practices** (undated, fetched 2026-12-13) *(published)* ([GKE best practices: autoscaling](https://docs.cloud.google.com/kubernetes-engine/docs/best-practices/machine-learning/inference/autoscaling))
- Queue size is recommended "when optimizing throughput and cost". It "directly correlates to request latency", and the page says to scale down when the queue is empty. Start the target at 3–5.
- Batch size is recommended for tighter latency targets.
- GPU utilisation "Does not measure how much work is being done while the GPU is active".
- GPU memory, for vLLM and TGI, which preallocate memory, "only works for scaling up, and won't scale down when traffic decreases".
- HPA defaults are a 5-minute scale-down stabilisation window and tolerance 0.1. Scale to zero is not discussed.
- GKE Inference Gateway (llm-d based) routes on KV-cache utilisation, queue length, prefix-cache indexes and active LoRA adapters. Google's benchmarking advice is "we do not recommend using GPU utilization for autoscaling inference workloads" ([About GKE Inference Gateway](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/about-gke-inference-gateway)) *(secondary, via search summary)*.

**Azure**
- **Azure ML managed online endpoints** (page updated 2026-10-19) *(published)* ([Online endpoints concept](https://learn.microsoft.com/en-us/azure/machine-learning/concept-endpoints-online)):
  - Autoscale goes through Azure Monitor with "metrics-based scaling such as CPU utilization >70%, schedule-based scaling such as peak business hour rules".
  - "For high availability, set the value to at least `3`".
  - The page says nothing about scale-to-zero or an idle timeout.
- **Azure Container Apps** (serverless GPUs; `scale-app.md` ms.date 2026-05-19) *(published)* ([ACA scale rules](https://github.com/MicrosoftDocs/azure-docs/blob/main/articles/container-apps/scale-app.md)):
  - Defaults are a 30 s polling interval, a **300 s cool-down period** and a 300 s scale-down stabilisation window. "Once the queue length is 0, KEDA waits for 300 seconds (cool down period) before scaling the app to 0."
  - The HTTP rule example scales on concurrent requests.

**Hosted inference platforms** (all undated, fetched 2026-12-13) *(published)*
- **Hugging Face Inference Endpoints** ([configuration guide](https://huggingface.co/docs/inference-endpoints/guides/configuration)):
  - "Automatic Scale-to-Zero: … how long the system should wait after the last request before scaling down to zero. Default is after 1 hour with no activity."
  - Scale-up triggers are hardware usage % or pending requests above a threshold "for more than 20 seconds", or (beta, vLLM/SGLang) KV-cache % or queued requests per replica.
  - An older HF page and a forum post cite a 15-minute idle figure ([HF autoscaling](https://huggingface.co/docs/inference-endpoints/autoscaling)) *(secondary)*, so the default appears to have changed.
- **Fireworks on-demand deployments** ([Fireworks autoscaling](https://docs.fireworks.ai/deployments/autoscaling.md)):
  - `--scale-to-zero-window` defaults to "1h" (min 5m), `--scale-down-window` to "10m", `--scale-up-window` to "30s", and `--min-replica-count` to 0.
  - Load targets are a `default` busy-ness target of 0.8, `tokens_generated_per_second`, `prompt_tokens_per_second`, `requests_per_second` and `concurrent_requests`.
- **Baseten** ([Baseten autoscaling](https://docs.baseten.co/deployment/autoscaling)):
  - `min_replica` defaults to 0, `scale_down_delay` to **900 s** (0–3600), `autoscaling_window` to 60 s, `concurrency_target` to 1, and `target_utilization_percentage` to 70%.
  - The page notes the target utilisation "is not GPU utilization".

**Cost and FinOps tools (GPU idle)**
- **OpenCost** (v1.121.x, 2026):
  - GPU usage is `avg_over_time(DCGM_FI_PROF_GR_ENGINE_ACTIVE)` per container. Opt-in LLM cost tracking reads vLLM token counters, and "Utilization = usage-based cost per million tokens / allocation-based cost per million tokens".
  - Sources: [metricsquerier.go](https://github.com/opencost/opencost/blob/develop/modules/prometheus-source/pkg/prom/metricsquerier.go); [OpenCost blog](https://opencost.io/blog/opencost-llmd-inference-cost/) *(published, carried over)*.
- **Kubecost** (Self-Hosted 2.x, references 2.5.0) *(published)* ([Kubecost GPU Optimization](https://www.ibm.com/docs/en/SSW0JQG_2.x/using-kubecost/navigating-the-kubecost-ui/savings/gpu-optimization.html)):
  - The "Remove" card flags "Containers which request a single GPU but are found to not use it". The look-back is whatever window the user selects.
  - Known limitation: "Kubecost currently infers utilization about all GPUs from a single averaged utilization number". There is no inference-specific or traffic-based rule.

**Other published idle definitions** *(carried over)*
- NVIDIA's internal fleet treats a workload as idle after "a full hour of continuous GPU inactivity" ([NVIDIA DC monitoring blog](https://developer.nvidia.com/blog/making-gpu-clusters-more-efficient-with-nvidia-data-center-monitoring/)).
- Red Hat gpu-pruner flags a workload when peak engine activity stays under 1% for 35 minutes. It covers KServe InferenceService ([Red Hat Developer, 2026-08-31](https://developers.redhat.com/articles/2026/08/31/stop-wasting-gpu-allocation-in-kubernetes-with-gpu-pruner)).
- HPE's ReclaimIdleResource scheduler plugin uses an example threshold of under 10% average utilisation over 3600 s. It targets training ([CNCF blog, 2026-01-20](https://www.cncf.io/blog/2026/01/20/reclaiming-underutilized-gpus-in-kubernetes-using-scheduler-plugins/)).

### Inferences
- Two families of signals exist *(inferred)*:
  - **Idle (go to zero):** "no traffic for T". The signal is a request counter, in-flight or concurrent requests, or a queue.
  - **Under-used (shrink 1→N):** queue, in-flight, KV-cache or token-backlog targets relative to a per-replica capacity.
  - No product uses a fixed requests-per-GPU-hour floor. Those that use a rate (Vertex requests per minute per replica, SageMaker invocations per copy, Fireworks requests_per_second) use it as a target per replica, not as an idle line.
- The tool's zero-request test is the same kind of signal as every scale-to-zero trigger found, so a traffic-based idle rule is mainstream practice. Its window is not. Every default idle timer is 1 h or less, and the longest configurable one found is 8 h (Vertex) *(inferred)*.
- Dynamo and llm-d both state the rule the tool already follows: a missing or absent series is not zero, and an explicit zero counter is a valid idle reading *(inferred alignment; the quotes are published)*.
- Platforms that scale on hardware metrics use GPU utilisation or duty cycle, never power. Google (GKE) and llm-d both warn against GPU utilisation for LLMs *(inferred from published sources)*.

### Gaps
- I did not obtain the default scale-in timing of SageMaker's target-tracking policy (how many minutes of zero invocations before 1→0); the AWS blog body did not load.
- AIBrix v0.8.0 docs contain no scale-to-zero or idle-timeout description (grep found none), and I did not read its source for a minReplicas=0 path.
- Azure ML and AI Foundry managed compute: I found no statement on scale-to-zero or an idle timeout for GPU online endpoints. The concept page, updated 2026-10-19, is silent.
- GKE Inference Gateway's exact InferencePool autoscaling metrics and recommended targets were seen only in search summaries.
- I did not check whether Run:ai 2.26 extends its idle-GPU policy to inference; 2.25 excludes it.

## Q2. Does any current tool use GPU power draw to judge whether a served model is used?

### Takeaway
**No.** None of the autoscalers, serving platforms or cost tools checked uses GPU power to decide that a served model is idle or under-used.

- **Dynamo:** uses power only as a projected budget ceiling for scale-ups.
- **Power-based idle heuristics:** the only ones found are vendor-blog rules for generic GPU pods (for example, under 50 W). These cannot fire on a GPU with an LLM loaded.
- **Ant Group's production study:** reports that services with zero inference traffic still show GPU utilisation from health checks, so hardware signals register activity when there is no user traffic.

### Cited Findings
- **NVIDIA Dynamo v1.7.1 power-aware budget** *(published)* ([examples/power-aware-budget/README.md](https://github.com/ai-dynamo/dynamo/blob/v1.7.1/examples/power-aware-budget/README.md)):
  - Per-GPU caps are set by annotation `dynamo.nvidia.com/gpu-power-limit` and applied by a Power Agent via NVML/DCGM. The Planner keeps "**projected** power draw within a configured rack/DGD budget when it scales replicas".
  - "The budget is a **projected** ceiling over the *requested* per-GPU caps, not a proven hardware limit… it holds scale-ups and allows scale-downs". It "does not guarantee the *effective* hardware draw stays under the budget."
  - Power plays no part in Dynamo's idle detection, which uses FPM heartbeats and request counters (see Q1).
- **No power signal in the other stacks:**
  - The llm-d repository tree has no power or energy files.
  - AIBrix v0.8.0's only "power" files are the `power_of_two` routing algorithm ([AIBrix tree](https://github.com/vllm-project/aibrix/tree/v0.8.0/pkg/plugins/gateway/algorithms)).
  - The Vertex AI, Hugging Face, Fireworks, Baseten, SageMaker, Run:ai, KServe, Knative, KEDA and production-stack scaling signals listed in Q1 include no power metric *(published; absence checked in the pages and source read)*.
- **Vertex AI** offers "GPU utilization (duty cycle)", default target 60%, and DCGM GPU utilisation (Preview) as hardware targets, but no power target ([Vertex AI autoscaling](https://docs.cloud.google.com/vertex-ai/docs/predictions/autoscaling)) *(published)*.
- **Kubecost and OpenCost** base GPU idle and usage on utilisation, not power: Kubecost on "a single averaged utilization number" ([Kubecost](https://www.ibm.com/docs/en/SSW0JQG_2.x/using-kubecost/navigating-the-kubecost-ui/savings/gpu-optimization.html)), OpenCost on `DCGM_FI_PROF_GR_ENGINE_ACTIVE` *(published; OpenCost carried over)*.
- **Cast.ai blog** (author Kunal Das; date unconfirmed, image paths suggest July 2026) *(secondary, vendor blog)* ([cast.ai](https://cast.ai/blog/gpu-cost-monitoring-kubernetes/)):
  - Its idle rule for any GPU pod is `avg_over_time(DCGM_FI_DEV_GPU_UTIL[30m]) < 20` together with large free framebuffer (`DCGM_FI_DEV_FB_FREE > 40000`), held for 30 minutes. `DCGM_FI_DEV_POWER_USAGE` under 50 W is listed as an "idle power floor".
  - The rule is not inference-specific.
- **Ant Group "ModelLess"** (arXiv 2611.32634v1, 24 Nov 2026; production fleet of H20 cards) *(preprint)* ([ModelLess](https://arxiv.org/html/2611.32634v1)):
  - Services with no inference traffic: "their request rate is recorded as zero, and their GPU utilization comes from health checks, not inference."
  - "Of about 4,000 cards, about 3,000 belong to services with no traffic at all".
- **Loaded-idle power** *(preprint, carried over)* ([arXiv 2605.23918](https://arxiv.org/html/2605.23918)):
  - With a model loaded and no requests, draw is 122 W (lab) and 146 W (production) on H100 SXM; the rated power is 700 W.
  - It is 234 W on B200 (1000 W) and 103 W on L40S (350 W). That is 17–29% of rating.

### Inferences
- Cast.ai's 50 W floor cannot fire on any GPU in this fleet that has a vLLM model loaded: H100 loaded idle is 122–146 W and L40S is 103 W. Its free-framebuffer condition cannot fire either, because vLLM preallocates about 90% of memory *(inferred)*.
- ModelLess's health-check observation is direct production evidence that hardware activity signals can call a zero-traffic model "used". Traffic counters are the discriminating signal *(inferred)*.
- Dynamo's use of power, as a projected budget cap and not a utilisation signal, is the only power-aware serving control found. It does not support using power to judge use *(inferred)*.

### Gaps
- I found no paper or tool that validates a power threshold (absolute or % of rated power) as an idle or under-use test for served models.
- I could not read NVIDIA's "GPU capacity recovery" FAQ page (HTTP 403) ([NVIDIA perspectives](https://perspectives.nvidia.com/ai-infrastructure/total-cost-of-ownership/task/faq/gpu-capacity-recovery-infrastructure-management/)).

## Q3. What do 2025–2026 production trace studies show about near-zero per-model traffic, burstiness, and the window lengths used?

### Takeaway
Recent production studies agree on four points:
- **Most deployed models are idle most of the time:**
  - Alibaba (three-week trace): the median active model is idle in 96% of hours.
  - Novita (Prism): models are idle more than 70% of the time.
  - Alibaba (Aegaeon): 94% of models carried 1.35% of requests on 17.7% of GPUs.
  - Ant Group: about three-quarters of long-tail service cards had no traffic at all in the studied week.
- **Per-model traffic is bursty:** minute-level coefficient of variation is above 1 and predictability across days is poor.
- **Analysis windows are short:** 2-minute activity, 1–5-minute rate bins, and hourly "active hours". Daily bins are used only for volume.
- **No 2025–2026 study defines "barely used" on a 24-hour request average.**

### Cited Findings
- **C2CServe** (arXiv 2605.19481v1, 19 May 2026; Alibaba "GenTD26" trace: three weeks, 3.5 M requests, 87–89 models, 300+ GPUs; calendar dates not given) *(preprint)* ([C2CServe](https://arxiv.org/html/2605.19481v1)):
  - "83% of models are active in fewer than 20% of observed hours". "the median active model is idle for 96% of observed hours".
  - "one model's peak often coincides with another model's idle period".
  - The paper does not define "active hour"; it uses hourly bins. The model count is inconsistent (89 in §2.1, 87 in §9.1).
- **Prism** (arXiv 2505.04021v3, 10 Jun 2026; comments say OSDI'26) *(preprint)* ([Prism v3](https://arxiv.org/html/2505.04021v3)):
  - Four traces: Hyperbolic (24 models, 4 months), Novita AI (16 models, 1 month), Arena-Battle (129 models, 16 months) and Arena-Chat (84 models, 11 days).
  - In the Novita trace, "models are idle for over 70% of the time on average". "23%–50% of models are active concurrently on average".
  - A model is active if it "received at least one request in the past two minutes". The active set changes 54–766 times per hour.
  - Many Hyperbolic and Novita models have "more than 40–100 idle intervals per hour (>10 s each)". Many have per-minute request-rate CV > 1.
  - Day-to-day Pearson correlations of each model's rate series "cluster near zero".
  - A long-tail figure (about 60% of models → about 25% of requests) appeared only in a search summary of an earlier version and was not found in v3 *(secondary)*.
- **ModelLess** (Ant Group, arXiv 2611.32634v1, 24 Nov 2026; two one-week periods: a regular week and the National Day holiday week; H20 cards) *(preprint)* ([ModelLess](https://arxiv.org/html/2611.32634v1)):
  - Population: services whose "request rate is at most 0.05 QPS" on a reference day, with ≤10 instances and ≤10 cards and existing more than a day. That is "about 1,000 services using about 4,000 cards".
  - Of these, "about 3,000 [cards] belong to services with no traffic at all". 243 services (1,182 cards) had valid traffic in at least one week.
  - "about half of the services have a mean rate above 0.05 QPS" in the regular week (some scaled up after selection).
  - Idle ("parked") means no request for θ seconds, with θ tested at {30, 60, 120, 300, 600, 1800} s.
  - At θ = 60 s, 47.8% of the regular week's GPU-time is parked (52.6% at θ = 30 s). The median parked segment is 62 s, but **59% of parked GPU-seconds lie in segments longer than one hour**.
  - With a 240 s cold start, only 7.8% of GPU-time is reclaimable under the latency gate. Measured cold starts were 244–277 s.
- **"A Year in LLM Serving"** (arXiv 2608.13573v1; the page stamp read "03 Jul 2026", which conflicts with the 2608 ID, so the date is unverified) *(preprint)* ([A Year in LLM Serving](https://arxiv.org/html/2608.13573v1)):
  - Data: an anonymised serverless platform, 2025-04-11 to 2026-04-12, 6.12 B requests, 9,174 models (3,922 public, 5,252 private) and 875,921 serving instances.
  - Daily active models rose "from fewer than 100 early in the trace to more than 400 at its peak".
  - Most models have minute-level inter-arrival CV > 1. Traffic peaks in UTC afternoon and evening on weekdays.
  - Windows used: minutely (burstiness), hourly (rates, active instances) and daily (volume, active models).
  - For DeepSeek-V3.2, active instances "closely follows the reduction in total token volume processed per hour".
- **ServeGen** (Alibaba Model Studio; arXiv 2505.09999v2, 5 Jun 2025; NSDI 2026; Jan–Apr 2025 data, 12 models, 3.54 B requests, O(10K) GPUs) *(published)* ([arXiv](https://arxiv.org/html/2505.09999v2); [NSDI'26](https://www.usenix.org/conference/nsdi26/presentation/xiang-servegen)):
  - Short-term arrivals are often bursty (CV ≫ 1), with diurnal peaks in the afternoon and "extreme rate shifts" for code. Reasoning workloads have CV ≈ 1 or below.
  - Clients are concentrated: of 2,412 M-small clients, the top 29 send 90% of requests.
  - Windows: rate and CV in **5-minute** bins, inter-arrival in 20-minute windows, length ranges in 1-hour windows.
  - The paper gives no per-model idle share.
- **SageServe** (Microsoft Office 365; arXiv 2502.14617v3, 12 Nov 2025; ACM POMACS, DOI 10.1145/3771576; one-week traces from Nov 2024 and Jul 2025, three US regions, 4 production models, over 10 M requests/day) *(published)* ([SageServe v3](https://arxiv.org/html/2502.14617v3)):
  - Interactive traffic shows "clear diurnal periodicity with weekends quiescing". Request rate rose about 5× from Nov 2024 to Jul 2025.
  - The baseline production autoscaler scales out above 70% and in below 30% "effective memory utilization" (KV-cache proxy), with a 15 s cooldown and 2–3 instances per endpoint.
  - SageServe forecasts per-model TPS **hourly** (ARIMA) and re-plans hourly. It reports up to 25% GPU-hour savings.
- **Aegaeon** (Alibaba Cloud Model Studio; SOSP 2025) *(published, carried over)* ([Aegaeon](https://ennanzhai.github.io/pub/sosp25-aegaeon.pdf)):
  - 94.1% of 779 models received 1.35% of 167.6 M requests but held 17.7% of 30,000 GPUs. These models averaged under 0.2 requests/s per GPU (720 per GPU-hour).
  - Pooling cut one service from 1,192 GPUs to 213.
- **BurstGPT** (KDD 2025; Azure OpenAI GPT services, 10.31 M traces over 213 days; collection period predates 2025) *(published)* ([arXiv 2401.17644](https://arxiv.org/abs/2401.17644)):
  - The dataset "includes frequent unsuccessful requests". This matters for counting failures as demand. Relevant despite older data because it is the main public multi-month trace with failures recorded.
- **Azure public LLM traces:** the Azure public dataset lists LLM inference traces for Nov 2023 and May 2024 only ([AzurePublicDataset](https://github.com/Azure/AzurePublicDataset)) *(secondary, via search summary)*. I found no 2025–2026 Azure per-model trace.

### Inferences
- Across five independent fleets (Alibaba ×2, Novita/Hyperbolic, Ant Group, Microsoft), the dominant serving waste is whole hours of zero traffic on dedicated replicas, not low traffic spread evenly *(inferred)*.
  - ModelLess: 0.478 × 0.59 ≈ 28% of GPU-time sits in idle gaps longer than an hour, among services that did get traffic *(inferred arithmetic)*.
  - C2CServe: the median model is active about 1 hour a day (4% of 24 h) *(inferred arithmetic)*.
- Such hour-scale gaps are invisible to a 24-hour verdict unless the whole day is empty. A model with one busy hour and 23 empty hours passes the tool's rule if that hour carries at least 24 × GPUs requests *(inferred)*.
- "A Year in LLM Serving": fewer than 100 to just over 400 daily-active models out of 9,174 seen in the year suggests that on any day most models in such a catalogue get zero requests *(inferred)*. It does not show those models held GPUs (the platform is serverless).
- The industry unit of analysis is the hour or shorter. Daily aggregates appear only as volume summaries *(inferred)*.

### Gaps
- No study gives a distribution of requests per GPU-hour per model in a form that can be placed directly against the "1 per GPU-hour" line. Only Aegaeon's 720/GPU-hour and ModelLess's 0.05 QPS per service entry line are quantitative anchors.
- C2CServe does not define "active hour" (one request, or more).
- I did not examine Mooncake (Kimi) traces. They cover a single provider's model mix and were not read this session.
- "A Year in LLM Serving" gives no share of models or hours with zero requests in the text I read.

## Q4. Compared with these, is "fewer than 1 request per GPU per hour over 24 hours" lenient or strict, and is a 24-hour or an hourly window closer to practice?

### Takeaway
The rule is **very lenient** on both axes:
- **Rate:** it flags only deployments 18–720 times below the published long-tail lines.
- **Time:** it needs a full day of evidence, while scale-to-zero timers default to 30 s–1 h and research counts idle hours.
- **Bias:** it is conservative, with few false "barely used" verdicts, and it understates waste.

An **hourly** window, "no requests in the hour", is much closer to practice: NVIDIA's one-hour idle definition, the 1-hour defaults of Hugging Face, Vertex AI and Fireworks, and C2CServe's active-hours metric. A 24-hour window matches nothing found except daily volume reporting. The only longer horizon found is Vertex AI's 30-day auto-undeploy of a model kept at zero, which is a dead-model rule.

### Cited Findings
- **Rate anchors per GPU-hour:**
  - Aegaeon's pooled long-tail models averaged under 0.2 req/s per GPU, which is 720 per GPU-hour ([Aegaeon, SOSP 2025](https://ennanzhai.github.io/pub/sosp25-aegaeon.pdf)) *(published, carried over)*.
  - ModelLess entered services at "at most 0.05 QPS" with ≤10 cards ([ModelLess](https://arxiv.org/html/2611.32634v1)) *(preprint)*.
  - DistServe's colocated baseline serves about 1.6 req/s per A100, roughly 5,760 per GPU-hour ([DistServe, OSDI 2024](https://arxiv.org/html/2401.09670)). This is a 2024 source, still the standard goodput definition *(published, carried over)*.
- **Rate targets per replica in managed platforms** (setpoints, not idle lines):
  - SageMaker's scale-to-zero example targets 1 invocation per copy ([AWS](https://docs.aws.amazon.com/sagemaker/latest/dg/endpoint-auto-scaling-zero-instances.md)). It is a 1-minute standard metric: "Standard metrics… emit data once every minute" ([AWS](https://docs.aws.amazon.com/sagemaker/latest/dg/endpoint-auto-scaling-add-code-define.html)) *(published)*.
  - Vertex AI offers "requests per minute per replica" ([Vertex AI](https://docs.cloud.google.com/vertex-ai/docs/predictions/autoscaling)) *(published)*.
- **Idle timers** (no traffic for T before releasing GPUs) *(published)*:

  | Timer | T | Source |
  |---|---|---|
  | Knative | about 60 s stable window + 30 s grace | [Knative](https://github.com/knative/serving/blob/main/config/core/configmaps/autoscaler.yaml) |
  | production-stack keepalive | 1 min | [production-stack](https://github.com/vllm-project/production-stack/blob/main/docs/source/use_cases/autoscaling-keda.rst) |
  | KEDA and Azure Container Apps | 300 s | [KEDA](https://github.com/kedacore/keda-docs/blob/main/content/docs/2.21/reference/scaledobject-spec.md); [ACA](https://github.com/MicrosoftDocs/azure-docs/blob/main/articles/container-apps/scale-app.md) |
  | Baseten | 900 s | [Baseten](https://docs.baseten.co/deployment/autoscaling) |
  | Red Hat gpu-pruner | 35 min | [Red Hat](https://developers.redhat.com/articles/2026/08/31/stop-wasting-gpu-allocation-in-kubernetes-with-gpu-pruner) |
  | Hugging Face | 1 h | [HF](https://huggingface.co/docs/inference-endpoints/guides/configuration) |
  | Vertex AI | 1 h default, 8 h max | [Vertex AI](https://docs.cloud.google.com/vertex-ai/docs/predictions/autoscaling) |
  | Fireworks | 1 h default, 5 min min | [Fireworks](https://docs.fireworks.ai/deployments/autoscaling.md) |
  | Run:ai last-replica retention | ≤ 3600 s | [Run:ai](https://run-ai-docs.nvidia.com/api/2.26/workloads/inferences) |
  | NVIDIA internal fleet | 1 h of continuous inactivity | [NVIDIA](https://developer.nvidia.com/blog/making-gpu-clusters-more-efficient-with-nvidia-data-center-monitoring/) (carried over) |

- **Long-horizon rule:** "Models scaled to zero for more than 30 days are automatically undeployed" ([Vertex AI](https://docs.cloud.google.com/vertex-ai/docs/predictions/autoscaling)) *(published)*.
- **Research windows:** 2-minute activity and per-minute CV ([Prism](https://arxiv.org/html/2505.04021v3)); 5-minute rate bins ([ServeGen](https://arxiv.org/html/2505.09999v2)); hourly active hours ([C2CServe](https://arxiv.org/html/2605.19481v1)); hourly forecasting and re-planning ([SageServe](https://arxiv.org/html/2502.14617v3)); 30 s–30 min parking thresholds ([ModelLess](https://arxiv.org/html/2611.32634v1)) *(preprints, SageServe and ServeGen published)*.

### Inferences
- **Rate (inferred arithmetic):**
  - The tool's line is fewer than 1 request per GPU-hour, so a g-GPU deployment needs fewer than 24·g requests per day to be flagged.
  - ModelLess's long-tail entry line is 0.05 QPS = 180 requests/hour per service. That is 18 req/GPU-hour on a 10-card service and 180 on a 1-card one, so the tool's line sits **18–180× lower**.
  - It sits **720× lower** than Aegaeon's pooled tail and about **5,760× lower** than DistServe's per-GPU goodput example.
  - By these standards the rule flags only "nearly dead" models.
- **Time (inferred arithmetic):**
  - The zero-request test needs 24 h of silence. That is 24× the 1-hour default of Hugging Face, Vertex AI and Fireworks, 288× KEDA's and Azure Container Apps' 5 minutes, and 3× Vertex's 8-hour maximum.
  - Every platform default would already have released the GPUs of a model that the tool still counts as "in use" because of one request in the day.
- **Where the rule is stricter than practice:** the rate test scales with GPU count (an 8-GPU deployment needs at least 192 requests/day to escape). No scale-to-zero timer found scales with deployment size; they are binary no-traffic tests. Normalising per GPU does match how Aegaeon and ModelLess express their long-tail lines *(inferred)*.
- **Better window:** per-hour zero-request counting, which turns idle hours into GPU-hours, matches NVIDIA's one-hour definition, the 1-hour platform defaults and C2CServe's active-hours measure. It would capture the hour-plus gaps that hold about 59% of parked GPU-time in ModelLess *(inferred)*. A 24-hour view remains useful as a daily summary and a "dead all day" label. A multi-day horizon (Vertex AI's 30 days) is precedent for a separate "abandoned deployment" flag *(inferred)*.
- **Soundness of a traffic-based rule:** it is sound and mainstream for idle (zero traffic). For under-use above zero, every system checked compares demand (queue, in-flight requests, KV-cache, tokens) to a per-replica capacity or target, not to a fixed request count per GPU-hour. The traffic family is right, but "requests" without capacity is the weakest member of it *(inferred)*.
- **Caveats on the request counter:** in-flight and concurrency signals and SageMaker's per-copy counts track a request "until the model sends the last token" ([AWS](https://docs.aws.amazon.com/sagemaker/latest/dg/endpoint-auto-scaling-add-code-define.html)) *(published)*. BurstGPT shows failed requests are frequent in production ([BurstGPT](https://arxiv.org/abs/2401.17644)) *(published)*, and ModelLess shows health checks keep zero-traffic services' GPUs "utilised" ([ModelLess](https://arxiv.org/html/2611.32634v1)) *(preprint)*. A completed-request counter that includes aborts or errors, or that sees probe traffic, therefore overstates use *(inferred)*.

### Gaps
- No source publishes an industry-standard "requests per GPU-hour" idle or under-use threshold. The comparison rests on two long-tail entry lines (Aegaeon, ModelLess) and a goodput example (DistServe), not on a consensus number.
- I could not confirm how many minutes of zero invocations SageMaker's target-tracking policy needs before going from 1 to 0 copies, nor whether Vertex AI's "no traffic" counts health probes.
- No source reports how often a 24-hour versus a 1-hour zero-traffic test disagrees on the same production trace. That would need the tool's own hourly counter history.
