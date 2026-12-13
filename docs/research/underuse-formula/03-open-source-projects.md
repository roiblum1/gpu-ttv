# No project publishes an under-use score

Part of [the under-use formula review](README.md), 2026-12-07. Evidence labels are explained there.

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
