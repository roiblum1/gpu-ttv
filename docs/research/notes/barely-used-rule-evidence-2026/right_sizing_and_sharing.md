# Right-sizing and GPU sharing for LLM inference: does "our model can't consume the whole server" justify GPUs that serve little traffic?

Research date: 2026-12-13. Evidence labels: **published** (paper, official docs, project source/README, vendor's own blog or report), **preprint** (arXiv, no stated peer review), **secondary** (third-party page, or an official page seen only as a search excerpt and not opened), **inferred** (my arithmetic or synthesis; no source states it). Each source carries its publication or last-updated date where the page shows one. Everything is 2025–2026 unless flagged. The earlier report (`docs/research/llm-serving-underuse-formula.md`) already covers Aegaeon, DistServe goodput, loaded-idle power and the 720× gap. Those are reused here only where needed and are marked as such.

## Q1. How do current serving stacks size a deployment, and does a model that cannot use 8 GPUs get fewer GPUs or more replicas?

### Takeaway
Every current stack sizes a deployment by **memory fit first**: use the smallest tensor-parallel (TP) group that holds the weights plus enough KV cache, then add **replicas (data parallel)** for throughput. The stacks do not use "the server has 8 GPUs" as a sizing input. NVIDIA's own gpt-oss-120b recipe runs **eight TP1 replicas on an 8-GPU H200/B200 server**, not one 8-GPU instance. A model that cannot use 8 GPUs is meant to run on 1, 2 or 4 GPUs, with replicas added only when traffic needs them. Only the largest MoE models (DeepSeek-V3/R1 at FP8, Llama 4 Maverick FP8, Kimi-class) need a whole 8-GPU server or more just to load.

### Cited Findings
**vLLM's official sizing rule (published, vLLM docs v0.34.0, page footer 2026-10-15)**
- "if the model fits on a single GPU, distributed inference is probably unnecessary. Run inference on that GPU." — [vLLM Parallelism and Scaling v0.34.0](https://docs.vllm.ai/en/v0.34.0/serving/parallelism_scaling/)
- For a model "too large for a single GPU but fits on a single node with multiple GPUs, use *tensor parallelism*". For a model too large for one node, combine tensor and pipeline parallelism. — [same](https://docs.vllm.ai/en/v0.34.0/serving/parallelism_scaling/)
- The stopping rule: "Increase the number of GPUs and nodes until there is enough GPU memory for the model." Separately, if the reported KV-cache size or maximum concurrency is too low "for your throughput needs", "add more GPUs or nodes". So GPUs beyond weight fit are justified by **throughput need**, not by the server's GPU count. — [same](https://docs.vllm.ai/en/v0.34.0/serving/parallelism_scaling/)
- For non-NVLink GPUs such as the L40S, the page recommends pipeline over tensor parallelism, citing "higher throughput and lower communication overhead". — [same](https://docs.vllm.ai/en/v0.34.0/serving/parallelism_scaling/)
- The page gives no general guidance on running replicas for throughput. It mentions data parallelism only for MoE ("Data Parallel attention with Expert or Tensor Parallel MoE layers"). — [same](https://docs.vllm.ai/en/v0.34.0/serving/parallelism_scaling/)

**gpt-oss-120b: one GPU per instance, replicas to fill a server (published)**
- vLLM's official recipe serves gpt-oss-120b on Blackwell B200 with `--tensor-parallel-size 1`. Hopper (H100/H200) is "same as Blackwell without `kv-cache-dtype` and without the FlashInfer MoE flags", which implies TP1. "Flexible parallelism (TP 2/4/8)" is listed as an option, and the A100 80GB runs it single-card or at TP4. The page is undated; its newest artefact is image tag `nightly-20260316`. — [vLLM recipe: openai/gpt-oss-120b](https://recipes.vllm.ai/openai/gpt-oss-120b.md)
- NVIDIA Dynamo's recipe (docs v1.7.1, undated) deploys it on vLLM as "8x B200, 8x TP1 replicas" and "8x H200, 8x TP1 replicas" (aggregated, KV-aware routing). The disaggregated variants use 2 prefill + 6 decode (B200) and 4 prefill + 4 decode (H200), all on one 8-GPU node. The TensorRT-LLM variants use 4×GB200 at TP4/EP4, or 1 prefill GPU + 4 decode GPUs. — [NVIDIA Dynamo recipe gpt-oss-120b v1.7.1](https://docs.nvidia.com/dynamo/v1.7.1/recipes/gpt-oss-120b)

**Large MoE models: the whole server is the minimum (secondary unless noted)**
- SGLang's DeepSeek-V3/R1 page lists recommended FP8 configurations of 8× H200, 8× B200, 8× MI300X, or 2×8× H100/H800/H20. Quantised weights (W4A8/AWQ/MXFP4/NVFP4) fit on 4× H200 or "8/4× B200". The single-node 8×H200 example uses `--enable-dp-attention --tp 8 --dp 8`. — [SGLang DeepSeek V3 usage](https://docs.sglang.io/basic_usage/deepseek_v3.html) *(secondary: official docs seen in a search excerpt, not opened)*
- llm-d's Wide Expert-Parallelism guide deploys DeepSeek-R1-0528 with prefill DP16/EP16 and decode DP16/EP16 on 32 GPUs (H200 or B200), with InfiniBand or RoCE. — [llm-d Wide EP guide](https://llm-d.ai/docs/dev/guides/wide-ep-lws) *(secondary: search excerpt)*
- llm-d's guide index lists per-model guides. Kimi-K3.1-Pro runs prefill as 3 instances at TP=8, EP=8 and decode as 1 instance at DP=16, EP=16 on GB300 ("3P1D"). Other guides cover DeepSeek-V4-Pro (GB200 NVL72), GLM-5.2-FP8 (H200), Nemotron 3 Ultra 550B (H200) and Qwen3.5-397B-A17B-FP8 (TPU 7x). — [llm-d guides README (main branch, read 2026-12-13)](https://github.com/llm-d/llm-d/tree/main/guides) *(published)*
- vLLM's Llama 4 launch post (2025-04-05) serves Scout with 1M context and Maverick (FP8) with about 430K context on 8× H100. An INT4 Scout that fits one H100 was "work in progress". — [vLLM blog: Llama 4 in vLLM](https://vllm.ai/blog/2025-04-05-llama4) *(secondary: search excerpt)*

**Mid-size models: a TP menu, not a fixed 8 (secondary/published)**
- The NVIDIA NIM support matrix lists Llama 3.3 70B Instruct profiles at TP 1, 2, 4 and 8 in BF16, FP8 and NVFP4. — [NIM for LLMs support matrix](https://docs.nvidia.com/nim/large-language-models/reference/support-matrix) *(secondary: search excerpt)*
- vLLM's sleep-mode benchmark ran Qwen3-235B-A22B-Instruct-2507-FP8 at TP=4 (blog dated 2025-10-26). — [vLLM blog: Zero-Reload Model Switching](https://vllm.ai/blog/2025-10-26-sleep-mode) *(published)*
- NVIDIA Dynamo's recipe index lists Qwen3-32B, Qwen3-32B FP8 and Qwen3-235B-A22B FP8. The 235B entry is a 16-GPU TensorRT-LLM matrix. — [Dynamo recipes browse](https://docs.nvidia.com/dynamo/recipes/browse.md) *(secondary: search excerpt)*

**GPU memory per card, for the arithmetic below (published, NVIDIA MIG docs, last updated 2026-11-04)**
- H100 SXM 80 GB, H200 141 GB, B200 180 GB, B300 288 GB. — [NVIDIA Supported MIG Profiles](https://docs.nvidia.com/datacenter/tesla/mig-user-guide/latest/supported-mig-profiles.html)

### Inferences
- **Weight fit by model size (inferred: parameters × bytes per parameter, ignoring KV cache and activations):**
  - A 7–8B model at BF16 is about 16 GB of weights: about 20% of an H100, 11% of an H200, 9% of a B200 and 6% of a B300. Every stack's rule puts it on one GPU, or on a MIG slice (Q2).
  - A 70B dense model is about 70 GB at FP8 and about 140 GB at BF16. FP8 fits one H200, B200 or B300 with room for KV cache. BF16 needs 2× H100, or one B200/B300.
  - gpt-oss-120b runs TP1 on H100/H200/B200 per the vLLM and Dynamo recipes above.
  - Qwen3-235B-A22B FP8 is about 235 GB of weights, so it needs about 4 Hopper GPUs (TP4 in vLLM's own test). On a B300 it would fit in roughly one card's memory, with KV cache needing more (not verified by any source).
  - DeepSeek-V3/R1 FP8 needs 8× H200 or 8× B200, or 4 cards when quantised.
- **The argument fits some models and not others.** For 8B, 70B, gpt-oss-120b and Qwen3-30B/32B-class models, "can't consume the whole server" is true but beside the point: published practice is to give them 1–4 GPUs, and the remaining GPUs go to other replicas or other models. For DeepSeek, Kimi or Maverick-class models, the model *can* consume the whole server and needs it just to load. If such a model gets little traffic, the fix is consolidation (one shared endpoint for all users), scale-to-zero, or a quantised 4-GPU footprint. A smaller per-model footprint is not available.
- **Under Kubernetes the question is what the pods request.** A pod that requests 2 GPUs leaves the other 6 schedulable for anyone else. If a model "holds" 8 GPUs, then either it requested TP8 or replicas it does not need, or the node is reserved for it (taints, node selectors, a dedicated pool). Both are sizing or allocation choices made by the owner, not properties of the model.
- **The tool's per-GPU threshold rewards right-sizing.** "Fewer than 1 request per GPU per hour" scales with GPUs held. Right-sizing an 8-GPU deployment to 1 GPU cuts the bar from 8 requests per hour to 1. It also concentrates load, raising per-GPU power toward the 25% line. So right-sizing, not exemption, is the action that clears the flag.

### Gaps
- I did not open the per-model vLLM recipe pages for Llama 3.3 70B, Qwen3 dense or MoE, or Llama 4. Their exact recommended TP on H200, B200 or B300 is unverified. The recipes.vllm.ai index page shows no GPU counts.
- I found no official B300-specific sizing table for these models.
- The llm-d inference-scheduling guide's default model, replica count and TP could not be read: the guide URLs returned 404 and the index gives no counts.
- I found no source that states the rule "run replicas rather than raise TP when the model fits" in one sentence. It is implied by the vLLM docs plus the Dynamo 8× TP1 recipe.

## Q2. What GPU-sharing options exist in 2025–2026 for small or low-traffic models?

### Takeaway
The options are mature and documented. The main ones are:
- **MIG:** 7 hardware-isolated slices on H100, H200, B200 and B300, but not on the L40S.
- **Fractions, time-slicing and MPS:** NVIDIA Run:ai fractions, dynamic fractions and GPU memory swap, the open-source KAI scheduler, and Dynamo's GPU-fractioning forks.
- **Kubernetes DRA:** GA core; partitionable devices and consumable capacity are beta and on by default from v1.36.
- **Inside vLLM:** sleep mode (wake in 0.1–3 s instead of a 30–100+ s reload) and multi-LoRA.
- **Multiplexing systems:** Aegaeon (SOSP 2025), Prism/kvcached (OSDI 2026, in production on more than 10K GPUs), CrossPool (2026 preprint).
- **Scale-to-zero:** KServe and llm-d via WVA plus KEDA.

NVIDIA's own 2026 measurements show packing three models onto about 1.5 H100s kept 91–100% of throughput. The industry treats a model that does not need a whole GPU as a reason to share the GPU.

### Cited Findings
**MIG (published, NVIDIA MIG User Guide, last updated 2026-11-04)**

| GPU | Smallest slice (×7) | Mid slices | Half |
|---|---|---|---|
| H100 80GB | `1g.10gb` | `1g.20gb` ×4, `2g.20gb` ×3 | `3g.40gb` ×2 |
| H200 141GB | `1g.18gb` | `1g.35gb` ×4, `2g.35gb` ×3 | `3g.71gb` ×2 |
| B200 180GB | `1g.23gb` | `1g.45gb` ×4, `2g.45gb` ×3 | `3g.90gb` ×2 |
| B300 288GB | `1g.34gb` | `1g.67gb` ×4, `2g.67gb` ×3 | `3g.135gb` ×2 |

- Each `1g` slice has 1/8 of the memory and 1/7 of the SMs. — [NVIDIA Supported MIG Profiles](https://docs.nvidia.com/datacenter/tesla/mig-user-guide/latest/supported-mig-profiles.html)
- The supported-GPU list covers Ampere and newer data-centre parts (A100, A30, H100, H200, H20, B200, B300, GB200, GB300, RTX PRO Blackwell). **No Ada Lovelace GPU (L40S) is listed**, so L40S cannot be MIG-partitioned. — [NVIDIA MIG Supported GPUs](https://docs.nvidia.com/datacenter/tesla/mig-user-guide/latest/supported-gpus.html) *(published; the L40S point is inferred from its absence)*

**MIG versus time-slicing measured on an inference mix (published, NVIDIA Technical Blog, 2026-03-25)**
- The setup was 3× A100 running Parakeet ASR, Magpie TTS and Nemotron-Nano-VL-8B. Light models "may require only 10 GB of VRAM" but "occupy an entire GPU in standard Kubernetes deployments", with GPU compute utilization that "often hovers near 0-10%".
- Both MIG (two `3g.40gb` slices) and time-slicing cut the node from 3 GPUs to 2, freeing one GPU for another LLM instance.
- Under heavy load, MIG served "~1.00 req/s per GPU" against a 0.74 baseline. Time-slicing served "~0.76 req/s per GPU".
- Consolidation may add "100-200 ms" of latency. Time-slicing has no hardware fault isolation, and MIG is recommended as the production default.
- Source: [NVIDIA: Maximize AI Infrastructure Throughput by Consolidating Underutilized GPU Workloads](https://developer.nvidia.com/blog/maximize-ai-infrastructure-throughput-by-consolidating-underutilized-gpu-workloads/)

**NVIDIA Run:ai fractions, dynamic fractions and memory swap (published, NVIDIA Technical Blog, 2026-02-27, H100)**
- Problem statement: "most inference deployments leave significant GPU capacity idle" because each model gets a full GPU as a precaution. Embeddings, rerankers and small LLMs "rarely need an entire GPU". Teams keep "multiple replicas always-on with dedicated GPUs even during low-traffic or idle periods".
- **Fractions with bin packing:** a 7B LLM, a 12B VLM and a 30B MoE ran on about 1.5 H100s instead of 3, keeping 91–100% of dedicated-GPU throughput. For example, Mistral-7B ran at 834 tok/s, matching its dedicated result, and Nemotron-3-Nano-30B ran at 582 vs 614 tok/s. The blog reports about 2× utilization, freeing about 50% of capacity.
- **Dynamic fractions** (request plus burstable limit): up to 1.4× throughput and 1.7× lower p50 latency against static fractions.
- **GPU memory swap:** three models ran on half the GPUs. Time to first token after idle was 1.2–4.0 s, against 75–180 s for scale-from-zero (44–61× faster).
- Source: [NVIDIA: Maximizing GPU Utilization with NVIDIA Run:ai and NVIDIA NIM](https://developer.nvidia.com/blog/maximizing-gpu-utilization-with-nvidia-runai-and-nvidia-nim)

**Run:ai docs details (secondary: search excerpt)**
- Fractions are allocatable "from zero up to the full device memory". Dynamic fractions are off by default and need an administrator to enable them.
- Memory swap moves an idle workload's GPU data to CPU RAM while the pod keeps running. It is enabled per node with `run.ai/swap-enabled=true` and cannot be combined with strict or fair time-slicing.
- Sources: [Run:ai GPU Fractions](https://run-ai-docs.nvidia.com/self-hosted/2.25/platform-management/runai-scheduler/resource-optimization/fractions); [Run:ai GPU Memory Swap](https://run-ai-docs.nvidia.com/saas/platform-management/runai-scheduler/resource-optimization/memory-swap)

**KAI scheduler and Dynamo many-model serving**
- KAI Scheduler is NVIDIA's open-source (Apache-2.0) Kubernetes GPU scheduler, derived from Run:ai. It supports fractional GPU requests through a pod annotation such as `gpu-fraction: "0.5"`, with a reservation pod holding the physical GPU. — [KAI Scheduler GitHub](https://github.com/NVIDIA/KAI-Scheduler) *(published)*
- By default, open-source KAI sharing does not enforce memory isolation or a compute share: the annotation is scheduling accounting only. — [OpenNebula KAI guide](https://docs.opennebula.io/7.4/solutions/ai_factory_blueprints/containerized_ai_execution/nvidia_kai_scheduler/) *(secondary)*
- NVIDIA Dynamo documents KAI and GPU-fractioning forks that add per-pod SM and memory limits via CUDA MPS. — [Dynamo: Build the KAI scheduler and GPU fractioning forks](https://docs.nvidia.com/dynamo/latest/many-model-serving/build-the-kai-scheduler-and-gpu-fractioning-forks) *(secondary: search excerpt)*
- Dynamo's many-model-serving page (docs v1.7.1, undated) compares fixed SM and memory fractions against KAI+HAMi, which partitions memory and time-slices compute. It states: "At light per-model load, a dedicated GPU sits mostly idle, and packing two models onto it recovers that idle capacity." It also says: "For every pair of models that can tolerate that, you free a whole GPU." — [NVIDIA Dynamo many-model serving](https://docs.nvidia.com/dynamo/latest/many-model-serving) *(published)*
- KAI Scheduler v0.19.1 was released 2026-12-01. It does quota-based consolidation and reclaim, not utilisation-based reclaim. *(published; from the earlier notes `docs/research/notes/llm-serving-underuse-formula/open_source_projects.md`, not re-read)*

**Kubernetes Dynamic Resource Allocation (published)**
- The Kubernetes v1.34 release blog (2025-09-01) says DRA "has graduated to GA". — [Kubernetes v1.34: DRA has graduated to GA](https://kubernetes.io/blog/2025/09/01/kubernetes-v1-34-dra-updates/)
- **Conflict:** the current DRA concept page (docs v1.37) shows the feature state "Stable since Kubernetes v1.35", first available in v1.30, with the gate locked on. The blog says GA in 1.34; the docs' feature-state widget says 1.35. — [Kubernetes DRA concept](https://kubernetes.io/docs/concepts/scheduling-eviction/dynamic-resource-allocation/)
- Per the DRA Features page (docs v1.37):
  - **Partitionable devices** (for example MIG-style slices drawn from shared counters): "Beta since Kubernetes v1.36; enabled by default".
  - **Consumable capacity** ("allows the same devices to be consumed by multiple independent ResourceClaims, with the Kubernetes scheduler managing how much of the device's capacity is used up by each claim"): "Beta since Kubernetes v1.36; enabled by default". It was introduced as alpha in v1.34 ([blog 2025-09-18](https://www.kubernetes.io/blog/2025/09/18/kubernetes-v1-34-dra-consumable-capacity/)).
  - **Device compatibility groups:** alpha in v1.37.
  - Source: [Kubernetes DRA Features](https://kubernetes.io/docs/concepts/resource-management/dynamic-resource-allocation/dra-features/)
- Limitation: "The Kubernetes scheduler doesn't support preemption for DRA resources." — [Kubernetes DRA concept](https://kubernetes.io/docs/concepts/scheduling-eviction/dynamic-resource-allocation/)

**vLLM sleep mode (published, vLLM blog, 2025-10-26)**
- Problem: two models that each fit a GPU but not together. Keeping both loaded costs 2× memory, and reloading costs "30-100+ seconds per switch".
- Level 1 offloads weights to CPU; Level 2 discards them.
- Results:
  - Wake from sleep is "18-200x faster than full reload".
  - On an A100, Level-1 wake took 0.26 s (Qwen3-0.6B) and 0.82 s (Phi-3-vision). The average Level-2 switch took 0.85 s and 2.58 s, against 37.6 s and 58.1 s without sleep.
  - The approach was tested up to Qwen3-235B-A22B FP8 at TP=4.
- Source: [vLLM blog: Zero-Reload Model Switching with vLLM Sleep Mode](https://vllm.ai/blog/2025-10-26-sleep-mode)
- vLLM exposes the sleep state as the metric `vllm:engine_sleep_state`. *(published; from the earlier notes `formulas_and_blind_spots.md`)*

**Multi-LoRA (published, vLLM docs, latest, footer 2026-12-09)**
- "Adapters can be efficiently served on a per-request basis with minimal overhead." Adapter requests run alongside base-model requests when `max_loras` is set high enough, and adapters can be loaded at runtime through API endpoints. The runtime-loading endpoint carries a warning not to use it in production outside a trusted environment.
- Implication: many fine-tunes of one base model can share one deployment instead of one deployment each.
- Source: [vLLM LoRA Adapters](https://docs.vllm.ai/en/latest/features/lora/)

**Multi-model multiplexing systems**
- **Aegaeon (Alibaba; published, SOSP 2025, October 2025).** 94.1% of 779 models received 1.35% of 167.6M requests yet held 17.7% of 30,000 GPUs. Token-level pooling cut one service from 1,192 GPUs to 213. — [Aegaeon, SOSP'25](https://ennanzhai.github.io/pub/sosp25-aegaeon.pdf) *(figures reused from the earlier report, not re-read)*
- **Prism (published, OSDI'26 per the arXiv comments; v1 2025-05-06, v3 2026-06-10).** "Inference providers must maintain availability for many LLMs, including low-volume but essential models". It uses GPU-memory ballooning across models for spatial and temporal sharing. Its driver, kvcached, is "deployed in production environments across 10K+ GPUs". — [arXiv 2505.04021](https://arxiv.org/abs/2505.04021)
- **CrossPool (preprint, 2026-06-23).** "most models receive sparse requests and remain cold", and "reserving worst-case KV capacity per model wastes memory". It reports up to 10.4× lower P99 TBT than a kvcached-based multi-LLM baseline. — [arXiv 2606.24506](https://arxiv.org/abs/2606.24506)
- **C2CServe (preprint, 2026-05-19).** Dedicated GPUs waste memory under sparse traffic. Plain MIG slices have too little HBM for modern weights, so it streams weights from CPU memory to MIG instances over NVLink-C2C. On GH200 it cut cold start by up to 7.1× (dense) and 4.6× (MoE), with over 95% TTFT/TPOT attainment. — [arXiv 2605.19481](https://arxiv.org/abs/2605.19481)
- The same paper reportedly analyses a 3-week Alibaba trace of 89 models in which "83% of models [are] active in under 20% of observed hours". — [C2CServe PDF](https://arxiv.org/pdf/2605.19481) *(secondary: search excerpt; the PDF body could not be decoded to confirm it)*

**Scale-to-zero on KServe and llm-d**
- KServe's LLMInferenceService autoscaling: `spec.scaling` creates a VariantAutoscaling CR, and "WVA is the sole source of scaling decisions". Decisions use inference signals such as "KV cache utilization", queue depth and saturation.
  - The HPA actuator's idle scale-down is "Not supported (min 1 replica)".
  - The KEDA actuator's `idleReplicaCount` "allows scaling below minReplicas when no triggers are active". The page does not say explicitly that 0 is allowed.
  - Source: [KServe: Autoscaling LLMInferenceService with WVA (docs "next", 2026)](https://kserve.github.io/website/docs/next/model-serving/generative-inference/llmisvc/autoscaling/llmisvc-autoscaling) *(published)*
- KServe 0.17's release notes say the WVA+KEDA path "supports idle scale-to-zero via idleReplicaCount". — [KServe 0.17 release blog](https://kserve.github.io/website/blog/kserve-0.17-release) *(secondary: search excerpt)*
- Red Hat OpenShift AI 3.5 docs say WVA is a Developer Preview. Scale-to-zero needs `idleReplicaCount: 0` with `minReplicas` ≥ 1. Model-server metrics are unavailable at zero replicas, so scale-up needs another trigger. — [RHOAI 3.5: Automatically scale llm-d deployments](https://docs.redhat.com/en/documentation/red_hat_openshift_ai_self-managed/3.5/html/deploy_models_using_distributed_inference_with_llm-d/autoscaling-llmd-model-deployments) *(secondary: search excerpt)*

### Inferences
- **Every vendor sharing mechanism starts from the owners' premise.** NVIDIA Run:ai, Dynamo many-model serving, MIG guidance, Prism, Aegaeon and CrossPool all begin from "a model that does not need the whole GPU". Their remedy is to share or reclaim the GPU, not to accept the idle capacity. "The model can't use it" is the stated motivation for these tools.
- **Concrete reclaim paths on this fleet's hardware:**
  - An 8B model fits a `1g.23gb` (B200), `1g.34gb` (B300) or `1g.35gb` (H200) slice with KV room, or a `2g` slice for more compute.
  - A 70B FP8 model fits a `3g.90gb` (B200) or `3g.135gb` (B300) half-GPU.
  - L40S cannot use MIG, so the options there are fractions, time-slicing or MPS, sleep/swap, or moving the model.
  - Throughput on a slice must be benchmarked per model; Q1 and the earlier report found no published benchmark of an 8B model on H200 or B200 MIG.
- **Sharing has a real cost, but it is small next to zero traffic.** Consolidation may add 100–200 ms of latency, and fractions lost 0–9% of throughput. A model receiving fewer than 1 request per GPU per hour has no latency SLO under pressure that these figures would threaten.
- **Sleep and swap change the trade-off for daily idle models.** A model waking in about 1–4 s (memory swap, sleep mode), instead of 75–180 s from zero, means even "must stay warm" models need not pin a dedicated GPU.

### Gaps
- No public benchmark found of vLLM on H200, B200 or B300 MIG slices for 7–70B models (throughput or latency at an SLO).
- KAI Scheduler's GPU-sharing isolation behaviour was confirmed only from secondary pages.
- The NVIDIA GPU DRA driver's support for MIG and partitionable devices on H200/B200/B300 was not checked.
- Aegaeon follow-up results (beyond the numbers above) and Prism's quantitative savings were not read; the Prism abstract gives none.
- Whether `idleReplicaCount: 0` (true scale-to-zero) is GA in a released KServe version, rather than "next" docs or Developer Preview, is unconfirmed.

## Q3. What do FinOps, cloud-provider and vendor guides from 2025–2026 say about GPUs held by an inference workload that cannot use them?

### Takeaway
No FinOps or cloud source exempts them. The FinOps Foundation measures **used ÷ provisioned GPU-hours** and names "**model too small for the GPU**" as a cause of its "Low-Persistent" class. For real-time inference that class's prescribed actions are to share the GPU (MIG, time-slicing), quantize, or move to a smaller GPU. The FinOps guidance makes one concession that the owners could legitimately claim: some low utilization in real-time inference "is structural: it is the price of the latency SLO". Even that is reported as a **separate, explicitly chosen "required availability headroom" line**, not erased. Only the remainder is "avoidable idle capacity".

### Cited Findings
**FinOps Foundation, "FinOps for AI Overview" (published, last updated 2026-12-02)**
- KPI "Resource utilization efficiency": "Share of provisioned GPU or accelerator capacity used". Formula: "Used capacity / Provisioned capacity". Example: "800 / 1,000 GPU hours = 80%".
- "Rightsize instances, and use CPUs for experiments and light models that do not need GPUs."
- "Autoscale GPU capacity with demand, and shut down idle instances outside working hours."
- "Use inference optimization frameworks and serverless options for sporadic workloads."
- Provisioned throughput is a "Fixed block of throughput, billed whether used or not", with the risk "Low utilization; may cost more per token than on-demand".
- "Tag training separately from inference, and production separately from experimentation."
- Source: [FinOps for AI Overview](https://www.finops.org/wg/finops-for-ai-overview/)

**FinOps Foundation, "Optimizing GPU Utilization on AWS" (published, last updated 2026-11-18; contributors listed, no single author)**

The page classifies GPUs by peak utilization and hourly maximum over a window:

| Class | Rule | Reads as / causes | Actions (real-time inference unless noted) |
|---|---|---|---|
| Idle | 0% peak and "0% in every hour"; "Idle is defined exactly" | "No kernel ran during the window" | — |
| Low-Spiky | Peak ≥ [60]%, typical hourly max ≤ [10]% | "Capacity sized for occasional bursts" | "Autoscale on concurrency or queue depth; size minimum replicas to base load; host several models per endpoint" |
| Low-Persistent | Peak < [30]%, hourly max "low but non-zero most hours" | "Always on, never pushed". Causes: "Model too small for the GPU, batch size too small, data pipeline starving the GPU" | "Enable continuous batching; share the GPU (MIG, time-slicing); quantize; move to a smaller GPU or AWS Inferentia". For development: "Use a GPU slice or a smaller GPU" |
| High-Sustained | Peak ≥ [60]%, hourly max ≥ [40]% | — | — |

- The bracketed thresholds "are placeholders to calibrate against the fleet's own distribution".
- "Some low average utilization in real-time inference is structural: it is the price of the latency SLO." The page advises checking TTFT and ITL percentiles before changing a real-time endpoint.
- **Reserved versus productive GPU-hours:** "The gap is the price of availability." The illustrative month reserves 115,200 GPU-hours, split 60% productive, 25% "required availability headroom" and 15% "avoidable idle capacity". The page concludes: "Nonproductive capacity costs $230,400, but only the avoidable idle portion, $86,400, is an optimization opportunity." It recommends showback of reserved-but-idle GPU-hours per team.
- Sharing: "Time-slicing and shared endpoints: let several low-traffic models share one GPU without hard isolation." MIG "splits one GPU into isolated instances, each with its own memory and SMs".
- Source: [FinOps Foundation: Optimizing GPU Utilization on AWS](https://www.finops.org/?p=31499) (canonical URL not shown on the page)

**FinOps Foundation insight, "When You Can't Cancel the GPU Reservations, Put Them to Work" (published, 2026-12-03, Jonathan Morley)**
- "When a reservation is a deliberate investment, stop debating its size and decide what it does while idle."
- "Add capacity reservation waste to your regular reviews, and break out idle CPU and memory on GPU nodes."
- Source: [FinOps: Put AI GPU reservations to work](https://www.finops.org/insights/put-ai-gpu-reservations-to-work/)

**Cast AI, 2026 State of Kubernetes Optimization Report (published vendor report, 2026-04-21)**
- "Rightsizing that runs once at deployment is not rightsizing."
- Teams "over-specify resource requests as a defensive measure", and inflated requests "rarely get revisited after deployment".
- "utilization swings widely, suggesting provisioning is sized for peak demand rather than typical load."
- "GPU sharing, despite being well understood among MLOps engineers, is nearly absent in practice."
- Sources: [Cast AI report page](https://cast.ai/reports/kubernetes-optimization-report/); [press release](https://cast.ai/press-release/2026-state-of-kubernetes-optimization-report/)

**NVIDIA's framing (published vendor blogs and docs)**
- "most inference deployments leave significant GPU capacity idle", and small models "rarely need an entire GPU". — [NVIDIA blog 2026-02-27](https://developer.nvidia.com/blog/maximizing-gpu-utilization-with-nvidia-runai-and-nvidia-nim)
- "At light per-model load, a dedicated GPU sits mostly idle". — [Dynamo many-model serving](https://docs.nvidia.com/dynamo/latest/many-model-serving)
- Support models that "may require only 10 GB of VRAM" "occupy an entire GPU", leaving compute "underutilized". — [NVIDIA blog 2026-03-25](https://developer.nvidia.com/blog/maximize-ai-infrastructure-throughput-by-consolidating-underutilized-gpu-workloads/)

**Counterpoint the owners may cite (published)**
- NVIDIA Run:ai's built-in idle-GPU timeout (full 30-second windows of zero utilization) applies to Workspaces and Training, **not Inference**. — [Run:ai scheduling rules 2.25](https://run-ai-docs.nvidia.com/self-hosted/2.25/platform-management/policies/scheduling-rules) *(from the earlier notes `open_source_projects.md`, not re-read)*

### Inferences
- **The definitions converge on one measure.** FinOps' utilization KPI (used ÷ provisioned), Cast AI's "provisioned … cycles that produce useful output" and NVIDIA's "dedicated GPU sits mostly idle" all count a GPU held by a workload that cannot use it as **unused provisioned capacity**. None of them carves out "the workload's shape made it unusable". The FinOps class table names "model too small for the GPU" as a cause to fix, not an excuse.
- **The legitimate concession is narrow.** It covers latency headroom for a model with real, SLO-bound traffic (Low-Spiky: busy at peak, quiet otherwise). Even then FinOps sizes "minimum replicas to base load" and reports the headroom separately as a chosen cost.
- **The rule sits far below that concession.** A model with zero requests, or fewer than 1 request per GPU-hour, is not using headroom; it fits FinOps' Idle or Low-Persistent class. The earlier report shows 1 request per GPU-hour is about 0.02% of a published per-GPU capacity.
- **Run:ai's exclusion is a reclaim policy, not a waste definition.** It concerns automatically suspending inference endpoints, not whether idle inference GPUs count as unused. NVIDIA's own Run:ai inference features (fractions, swap, scale-to-zero) exist to recover that capacity.
- **A reporting design consistent with FinOps:** keep "barely used" as reported, and optionally add an owner-declared "availability floor" (minimum replicas × GPUs per replica at the smallest viable footprint) shown as a separate, chosen line. GPUs above the smallest viable footprint stay counted as right-sizing opportunity.

### Gaps
- No FinOps Foundation glossary entry formally defines "over-provisioned inference" or "idle GPU" for inference beyond the classes above.
- I did not find 2025–2026 Google Cloud, Azure or AWS Well-Architected text read first-hand that defines inference GPU waste. Only the FinOps-on-AWS page (which names AWS services) was read.
- The FinOps "Optimizing GPU Utilization on AWS" page uses GPU-utilization percent (duty cycle), not request or token load. Its thresholds are placeholders, not an industry standard.

## Q4. What quantitative 2025–2026 data exists on GPU utilization in inference or enterprise Kubernetes fleets?

### Takeaway
Fleet telemetry and surveys agree that most provisioned GPUs do little work:
- **Cast AI:** about **5%** average GPU utilization across tens of thousands of Kubernetes clusters (2025 to April 2026, AI labs excluded), with provisioned GPUs matching requested GPUs one-to-one where no sharing was enabled.
- **VentureBeat survey:** **79%** of 218 enterprises report GPUs busy half the time or less.
- **Hyperscaler papers:** long-tail models hold a large share of GPUs for a tiny share of requests (Aegaeon: 17.7% of GPUs for 1.35% of requests).

None of these sources splits inference from training cleanly, and each defines "utilization" differently.

### Cited Findings
**Cast AI 2026 State of Kubernetes Optimization Report (published vendor telemetry, 2026-04-21)**
- Scope: "tens of thousands of Kubernetes clusters" on AWS, GCP and Azure, "covering January 1 to December 31, 2025, and until April 2026 for GPU utilization".
- GPU utilization is "averaging just 5% across the clusters we analyzed". The definition is "percentage of total provisioned GPU compute cycles that produce useful output across a 24-hour period".
- "Clusters from AI Labs are not included in the statistics", because they "usually have a very intense use of GPUs for training and inference".
- Organizations hold "roughly 20 times as much GPU capacity as their workloads consume". Provider differences were "not statistically significant".
- In one case, before automated sharing, "the number of provisioned GPUs matched the number of requested GPUs one-to-one".
- Best cases: one organization reached 49% on H200 and 30% on H100, with "a single cluster of 136 H200s sustaining 49% utilization". There is no inference/training split.
- CPU utilization was 8% and memory 20% in 2025.
- Sources: [Cast AI report](https://cast.ai/reports/kubernetes-optimization-report/); [press release 2026-04-21](https://cast.ai/press-release/2026-state-of-kubernetes-optimization-report/)
- Caveats: a third-party write-up gives about 23,000 clusters and 2% on AKS ([secondary](https://www.digitaltoday.co.kr/en/view/49810/kubernetes-gpu-average-utilisation-stays-at-about-5-percent-cpu-at-8-percent)), while the report itself says provider differences are not significant. Cast AI sells optimization tooling.

**VentureBeat VB Pulse (survey, published 2026-10-23)**
- Three monthly surveys (July–September 2026) with 385 qualified respondents at organizations of 100+ employees. **79% (172 of 218)** of those reporting utilization said their GPUs are busy half the time or less; the monthly range was 77–81%.
- On-prem, colocated or self-managed stacks reported 56% (18 of 32), against 83% (154 of 186) for others.
- The respondents are self-selected and the question wording is not published. The survey did not ask why GPUs sit idle.
- Source: [VentureBeat: 79% of companies say their GPUs sit idle at least half the time](https://venturebeat.com/infrastructure/ai-bubble-update-79-of-companies-say-their-gpus-sit-idle-at-least-half-the-time-yet-most-plan-new-ai-platforms)

**Hyperscaler and production papers (published or preprint, as marked)**
- **Aegaeon** (Alibaba Cloud Model Studio, SOSP 2025): 94.1% of 779 models got 1.35% of 167.6M requests but held 17.7% of 30,000 GPUs. Pooling cut 1,192 GPUs to 213. — [Aegaeon](https://ennanzhai.github.io/pub/sosp25-aegaeon.pdf) *(published; reused from the earlier report)*
- **Prism:** kvcached is in production across 10K+ GPUs to share memory between "low-volume but essential models". — [arXiv 2505.04021, OSDI'26](https://arxiv.org/abs/2505.04021) *(published)*
- **C2CServe:** an Alibaba trace of 89 models in which 83% of models were active in under 20% of hours. — [arXiv 2605.19481](https://arxiv.org/pdf/2605.19481) *(secondary: search excerpt)*
- **ServeGen** (Alibaba Cloud): characterises billions of production LLM-serving requests over four months. — [arXiv 2505.09999](https://arxiv.org/html/2505.09999v2) *(preprint; not read for utilization figures)*

**Other data points**
- Datadog's State of AI Engineering 2026 (press release 2026-04-21) reports "nearly 1 in 20 AI requests fail in production", mostly from capacity limits. I found **no GPU-utilization figure** in it. Datadog's separate GPU Monitoring launch says GPU instances are 14% of compute costs. — [Datadog press release](https://www.datadoghq.com/newsroom/press-releases/datadog-state-of-ai-engineering-report-2026/); [GPU Monitoring launch](https://www.datadoghq.com/newsroom/press-releases/datadog-gpu-monitoring-launch/) *(secondary: search excerpts)*
- ClearML's State of AI Infrastructure 2025–2026 survey: "44% admit they're still manually assigning workloads to GPUs or have no coherent strategy for managing GPU utilization at all". — [HackerNoon write-up](https://hackernoon.com/nearly-half-of-enterprises-waste-millions-on-underutilized-gpu-capacity) *(secondary)*
- NVIDIA (vendor, qualitative): GPU compute utilization for light inference models "often hovers near 0-10%". — [NVIDIA blog 2026-03-25](https://developer.nvidia.com/blog/maximize-ai-infrastructure-throughput-by-consolidating-underutilized-gpu-workloads/) *(published)*

### Inferences
- **The fleet in question is the typical case.** Low inference utilization on dedicated GPUs is the industry norm the tooling is built to fix, not an exception the owners' argument explains away. The Cast AI one-to-one finding and "GPU sharing … is nearly absent in practice" describe a model holding whole GPUs it cannot use.
- **Read the Cast AI 5% with care.** "Compute cycles that produce useful output" is undefined in DCGM terms (possibly SM activity), and the figure covers all workloads, not only inference. It supports "GPUs are mostly unused", not any per-model threshold.

### Gaps
- No 2025–2026 source splits fleet GPU utilization by inference versus training, or by model size.
- No published per-model "GPUs held versus GPUs needed" statistic was found for enterprise fleets. Aegaeon is the closest, for a public cloud model marketplace.
- Datadog's full report and the ClearML report were not opened.
- No independent (non-vendor, non-self-selected) 2025–2026 utilization dataset for enterprise inference was found.

## Q5 (objective). Does "the model can't use the whole server" justify exempting low-traffic GPUs from "barely used", and what does the industry do instead?

### Takeaway
No. Every source read treats a model that cannot use the GPUs it holds as a **sizing or allocation choice to correct**, by:
- using fewer GPUs (TP1/2/4);
- running replicas only when traffic needs them;
- sharing GPUs (MIG, fractions, sleep or swap, multi-LoRA, multiplexing);
- scaling to zero.

None treats it as a reason not to count the GPUs as unused. The only recognised allowance is SLO headroom for models with real traffic, which FinOps reports as a separate, explicitly chosen cost. It does not apply at the rule's level of fewer than 1 request per GPU-hour.

### Cited Findings
- **Sizing is by memory fit and throughput need, not by server size.**
  - vLLM: "Run inference on that GPU" when the model fits; add GPUs "until there is enough GPU memory for the model" and beyond that only for "throughput needs". — [vLLM docs v0.34.0](https://docs.vllm.ai/en/v0.34.0/serving/parallelism_scaling/)
  - NVIDIA Dynamo runs gpt-oss-120b as "8x TP1 replicas" on 8 GPUs. — [Dynamo recipe](https://docs.nvidia.com/dynamo/v1.7.1/recipes/gpt-oss-120b)
- **"Model too small for the GPU" is listed as a utilization defect with remedies.** Its real-time-inference actions are "share the GPU (MIG, time-slicing); quantize; move to a smaller GPU". — [FinOps Foundation, 2026-11-18](https://www.finops.org/?p=31499)
- **Holding GPUs as a precaution is named as the problem.** "most inference deployments leave significant GPU capacity idle" because each model is given a full GPU as a precaution. — [NVIDIA 2026-02-27](https://developer.nvidia.com/blog/maximizing-gpu-utilization-with-nvidia-runai-and-nvidia-nim)
- **Packing recovers the capacity.** Two models on one GPU "recovers that idle capacity". — [Dynamo many-model serving](https://docs.nvidia.com/dynamo/latest/many-model-serving)
- **Even unavoidable low use is shown, not hidden.** It is recorded as "required availability headroom" next to "avoidable idle capacity", and "only the avoidable idle portion … is an optimization opportunity". — [FinOps Foundation](https://www.finops.org/?p=31499)
- **Rightsizing is continuous.** "Rightsizing that runs once at deployment is not rightsizing." — [Cast AI 2026-04-21](https://cast.ai/reports/kubernetes-optimization-report/)

### Inferences
- **A response the tool owner can give.** "Can't consume the whole server" explains *why* GPUs are idle (oversized allocation). It is not a reason to stop counting them. The industry fix is to shrink the allocation or share it, after which the per-GPU test passes on its own because demand per held GPU rises. The idle GPUs are recoverable through:
  - TP1/2/4 instead of 8;
  - MIG slices on H100, H200, B200 or B300;
  - Run:ai/KAI fractions or memory swap;
  - vLLM sleep mode;
  - multi-LoRA on a shared base;
  - consolidating to one shared endpoint;
  - KServe/llm-d scale-to-zero.
- **Optional refinement, rather than exemption:**
  - Label the flag "over-allocated for its traffic". A suggested next action could be "smallest viable footprint: N GPUs (TP=k) or MIG `xg.yygb`".
  - Allow an owner-declared availability floor, shown as its own line in the FinOps style and never as zero waste.
  - Show the result on the manager dashboard as GPU-hours.
- **One genuine exception to handle explicitly.** A large MoE model (DeepSeek-V3/R1 FP8, Kimi-class) needs a whole 8-GPU server just to load. If it is barely used, the remedy is consolidation, scale-to-zero, a quantised 4-GPU footprint, or retiring it, not a smaller per-model share. It still counts as barely used.

### Gaps
- No published source directly addresses the phrase "the model cannot consume the whole server" as an argument. The conclusion is inferred from sizing docs, FinOps classes and vendor sharing guidance.
- No public per-model, per-GPU benchmark ties a specific model on a MIG slice to an SLO-safe request rate on H200, B200 or B300. One would be needed to state a "smallest viable footprint" per model with evidence rather than arithmetic.
