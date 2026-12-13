# What NVIDIA GPU telemetry (DCGM) and GPU power tell you about LLM inference load

Research date: 2026-12-07. Scope: DCGM / dcgm-exporter metric meaning, power behaviour of served LLMs (vLLM-style), and published "idle GPU" thresholds. Context: OpenShift + NVIDIA GPU Operator + dcgm-exporter scraped by Prometheus/Thanos; H100, H200, B200, B300, L40S.

Note on naming: dcgm-exporter **4.9.0 (6 Nov 2026) renamed the default metrics and changed several units** (details under Key Question 1). Both the old and new names are given below, because which one a cluster exposes depends on the dcgm-exporter version the GPU Operator ships.

## 1. Metric semantics: GPU_UTIL vs GR_ENGINE_ACTIVE vs SM_ACTIVE vs SM_OCCUPANCY vs PIPE_TENSOR_ACTIVE (HMMA/FP16) vs DRAM_ACTIVE

### Takeaway
`DCGM_FI_DEV_GPU_UTIL` and `DCGM_FI_PROF_GR_ENGINE_ACTIVE` answer the same question: is *any* kernel running? They are good busy/idle (duty-cycle) signals but say nothing about how hard the GPU works. Memory-bound decode reads as "busy" on them even when compute use is in single digits. For decode intensity the most faithful DCGM signal is `DCGM_FI_PROF_DRAM_ACTIVE`; for prefill (compute-bound) it is `DCGM_FI_PROF_PIPE_TENSOR_ACTIVE`; `SM_ACTIVE` is in between, and `SM_OCCUPANCY` is a poor load signal.

### Cited Findings
**Definitions (NVIDIA primary sources)**
- `DCGM_FI_DEV_GPU_UTIL` comes from NVML `nvmlUtilization_t.gpu`: "Percent of time over the past sample period during which one or more kernels was executing on the GPU". The memory field is "Percent of time over the past sample period during which global (device) memory was being read or written". The unit is percent, 0–100. — [NVML header nvml.h (go-nvml mirror)](https://github.com/NVIDIA/go-nvml/blob/main/gen/nvml/nvml.h)
- dcgm-exporter's own CSV comments that for the utilization block "the sample period varies depending on the product". — [dcgm-exporter default-counters.csv (main, Nov 2026)](https://github.com/NVIDIA/dcgm-exporter/blob/main/etc/default-counters.csv)
- Profiling ("DCP") fields from the DCGM user guide. Each is a ratio from 0 to 1, averaged over the sample interval:
  - **1001 `DCGM_FI_PROF_GR_ENGINE_ACTIVE`**: fraction of time any graphics or compute engine was active.
  - **1002 `DCGM_FI_PROF_SM_ACTIVE`**: fraction of time at least one warp was active on an SM, averaged across all SMs.
  - **1003 `DCGM_FI_PROF_SM_OCCUPANCY`**: resident warps relative to the maximum concurrent warps per SM.
  - **1004 `DCGM_FI_PROF_PIPE_TENSOR_ACTIVE`**: fraction of cycles the tensor (HMMA/IMMA) pipe was active.
  - **1005 `DCGM_FI_PROF_DRAM_ACTIVE`**: fraction of cycles the device memory interface was sending or receiving data.
  - **1006/1007/1008 `DCGM_FI_PROF_PIPE_FP64_ACTIVE` / `_FP32_ACTIVE` / `_FP16_ACTIVE`**: the non-tensor FP pipes.
  - **1009/1010**: PCIe TX/RX bytes/s, including headers.
  - **1011/1012**: NVLink TX/RX bytes/s, excluding protocol headers.
  — [DCGM User Guide, Feature Overview: Profiling Metrics](https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/feature-overview.html)
- An NVIDIA engineer, on the DCGM GitHub (Jan–Feb 2023):
  - "DCGM_FI_DEV_GPU_UTIL is roughly equal to DCGM_FI_PROF_GR_ENGINE_ACTIVE".
  - "DCGM_FI_PROF_GR_ENGINE_ACTIVE is higher precision and works on MIG".
  - GR_ENGINE_ACTIVE = "Is any kernel running on any SM?"; SM_ACTIVE = "What ratio of SMs are active?"; SM_OCCUPANCY = "How many warps are running vs theoretical max (2048 per SM)".
  - Values run from 0 to 1, and "Waiting on memory transfers = busy".
  — [NVIDIA/DCGM issue #64](https://github.com/NVIDIA/DCGM/issues/64)
- NVIDIA's own interpretation guidance:
  - SM Activity ≥ 0.8 is "necessary, but not sufficient" for effective use; < 0.5 likely means ineffective use.
  - Occupancy is not a reliable efficiency signal for compute-bound work but matters more for memory-bandwidth-bound work.
  - Pipe-activity values can't be read without SM Activity.
  - Memory bandwidth utilization peaks around 0.8 in practice.
  — [DCGM Feature Overview](https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/feature-overview.html)
- An NVIDIA developer forum answer: the compute pipe can read 100% active "if even a single thread is running on 1 SM (out of all SMs)". — [NVIDIA Developer Forums, "GPU utilization"](https://forums.developer.nvidia.com/t/gpu-utilization/368787)
- A Korean DCGM metric reference: memory-bound kernels, for example LLM decode, show as 100% on GPU_UTIL ("memory-bound 커널(예: LLM decode)도 100%로 표시됩니다"). Secondary source. — [WikiDocs DCGM metric reference](https://wikidocs.net/371844)

**HMMA / FP16 / per-type tensor variants**
- dcgm-exporter describes `PIPE_TENSOR_ACTIVE` as "Ratio of cycles the tensor (HMMA) pipe is active". `PIPE_FP16_ACTIVE` is the separate, non-tensor FP16 pipe ("Ratio of cycles the fp16 pipes are active"). — [dcgm-exporter default-counters.csv (pre-rename)](https://github.com/NVIDIA/dcgm-exporter/blob/d5e5f510a1b6b393f39a43293ccd9dc985defc79/etc/default-counters.csv)
- The Nov-2026 exporter CSV also offers optional cumulative cycle counters, all commented out by default:
  - `DCGM_FI_PROF_MMA_CYCLES_ACTIVE_TOTAL`, `_HMMA_`, `_IMMA_`, `_DMMA_`, `_DFMA_`
  - `DCGM_FI_PROF_SM_CYCLES_ELAPSED_TOTAL`, `DCGM_FI_PROF_SM_CYCLES_ACTIVE_TOTAL`
  - `DCGM_FI_PROF_FP16/FP32/FP64/INT_CYCLES_ACTIVE_TOTAL`

  As counters they can be `rate()`d exactly instead of averaging sampled gauges. — [dcgm-exporter default-counters.csv (main)](https://github.com/NVIDIA/dcgm-exporter/blob/main/etc/default-counters.csv)

**Defaults in dcgm-exporter**

Enabled by default:
- GPU_UTIL, POWER, total energy, FB_USED
- `PROF_GR_ENGINE_ACTIVE`, `PROF_PIPE_TENSOR_ACTIVE`, `PROF_DRAM_ACTIVE`, PCIe TX/RX

Commented out (off) by default:
- `PROF_SM_ACTIVE`, `PROF_SM_OCCUPANCY`, `PROF_PIPE_FP64/FP32/FP16_ACTIVE`, NVLink TX/RX

This is the same in the pre-rename and current CSVs. — [old CSV](https://github.com/NVIDIA/dcgm-exporter/blob/d5e5f510a1b6b393f39a43293ccd9dc985defc79/etc/default-counters.csv); [current CSV](https://github.com/NVIDIA/dcgm-exporter/blob/main/etc/default-counters.csv)

**Metric renames and unit changes (breaking, 2026)**
- dcgm-exporter 4.9.0 (6 Nov 2026): "Rename the 23 default and profiling-preset fields that DCGM 4.7 deprecates to their new DCGM 4.7 names. Eleven of them also change unit: clocks from MHz to hertz, energy from millijoules to joules, utilization from a percentage to a 0 to 1 ratio, GPU memory from MiB to bytes…". It also renames the `DCGM_FI_DRIVER_VERSION` label to `DCGM_FI_SYSTEM_DRIVER_VERSION`, and deprecates `dcp-metrics-included.csv` and `1.x-compatibility-metrics.csv`. — [dcgm-exporter release 4.9.0](https://github.com/NVIDIA/dcgm-exporter/releases/tag/4.9.0)
- Name mapping, old → new:

  | Old name (unit) | New name (unit) |
  |---|---|
  | `DCGM_FI_DEV_GPU_UTIL` (%) | `DCGM_FI_DEV_GPU_UTIL_RATIO` (0–1) |
  | `DCGM_FI_DEV_MEM_COPY_UTIL` (%) | `DCGM_FI_DEV_MEMORY_UTIL_RATIO` |
  | `DCGM_FI_DEV_POWER_USAGE` (W) | `DCGM_FI_DEV_BOARD_POWER_WATTS` (W) |
  | `DCGM_FI_DEV_TOTAL_ENERGY_CONSUMPTION` (counter, mJ) | `DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL` (counter, J, "since the driver was reloaded") |
  | `DCGM_FI_DEV_FB_USED` (MiB) | `DCGM_FI_DEV_FB_USED_BYTES` (bytes) |
  | `DCGM_FI_PROF_GR_ENGINE_ACTIVE` | `DCGM_FI_PROF_GR_ENGINE_UTIL_RATIO` |
  | `DCGM_FI_PROF_SM_ACTIVE` | `DCGM_FI_PROF_SM_UTIL_RATIO` |
  | `DCGM_FI_PROF_SM_OCCUPANCY` | `DCGM_FI_PROF_SM_OCCUPANCY_RATIO` |
  | `DCGM_FI_PROF_PIPE_TENSOR_ACTIVE` | `DCGM_FI_PROF_TENSOR_UTIL_RATIO` |
  | `DCGM_FI_PROF_DRAM_ACTIVE` | `DCGM_FI_PROF_DRAM_UTIL_RATIO` |
  | `DCGM_FI_PROF_PIPE_FP16_ACTIVE` | `DCGM_FI_PROF_FP16_UTIL_RATIO` |

  New optional fields include `DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS`. — [current CSV](https://github.com/NVIDIA/dcgm-exporter/blob/main/etc/default-counters.csv) vs [old CSV](https://github.com/NVIDIA/dcgm-exporter/blob/d5e5f510a1b6b393f39a43293ccd9dc985defc79/etc/default-counters.csv)
- 4.10.0 (30 Nov 2026) renames the PCIe/NVLink profiling fields again, to `..._BYTES_PER_SECOND`. — [dcgm-exporter release 4.10.0](https://github.com/NVIDIA/dcgm-exporter/releases/tag/4.10.0)
- 4.9.0 adds per-pod GPU utilization and memory under the new names. "A pod's utilization ratio can be above 1.0". — [release 4.9.0](https://github.com/NVIDIA/dcgm-exporter/releases/tag/4.9.0)

**Behaviour under LLM decode vs prefill**
- KTH paper, "Dissecting GPU Utilization for LLM Inference on Nvidia Hopper" (arXiv 2609.12923, Sept 2026). They profiled vLLM + FlashAttention-3 on an H100 NVL with Nsight Compute counters, not DCGM.
  - A single "SM utilization" figure "can make an LLM inference workload look compute-saturated while hiding how much useful work is being done… This is most severe during decode."
  - Qwen3-14B dense decode at batch 32: GEMMs show ≈72% `sm_busy_pct`, yet only half of each Hopper m64 matrix fragment holds real token rows.
  - On the dense decode GEMM, device-wide compute SOL is ∼7.9% while DRAM-throughput SOL is ∼64%.
  - The same projection kernel reads ∼97% busy in cold prefill and ∼9% in warm prefill.
  - "decode stresses memory and host dispatch, not the tensor pipe"; "operators should report multiple denominators".
  — [arXiv 2609.12923](https://arxiv.org/abs/2609.12923)
- Splitwise (Microsoft/UW, ISCA 2024): the prompt (prefill) phase is compute-bound, while the token (decode) phase "is memory bound" and "limited by memory capacity". — [Splitwise, ISCA 2024 (PDF)](https://www.cs.cmu.edu/~18742/papers/Patel2024.pdf)
- With a CUDA context open and no work, an H100's SM clock stays at full boost "at 0% utilization". So GPU_UTIL reads 0 when vLLM has no requests, even though power is elevated. — [The Model Parking Tax, arXiv 2605.23918v2 (Nov 2026)](https://arxiv.org/html/2605.23918)

**MIG**
- With MIG, GRACT (1001) and tensor activity (1004) are reported per GPU instance. Instance values are relative to that instance's SMs; for the whole-GPU figure, multiply by the instance's SM share. In the docs' example, 0.8571 × 0.986 ≈ 0.845 matches the device reading. Profiling metrics are "supported on datacenter products starting with the Volta architecture". — [DCGM Feature Overview](https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/feature-overview.html)
- dcgm-exporter 4.9.0 sets `NVIDIA_MIG_MONITOR_DEVICES=all` so profiling fields are collected on MIG GPUs. This "fills in the default PCIe TX/RX and DRAM utilization metrics, which the 4.8.4 image left blank on MIG-enabled GPUs". — [release 4.9.0](https://github.com/NVIDIA/dcgm-exporter/releases/tag/4.9.0)

### Inferences
- For an LLM server, `GR_ENGINE_ACTIVE` (or `GPU_UTIL`) works as a **duty-cycle** signal: the share of time the engine had any kernel in flight. Near 0 means no requests. Under steady traffic it saturates near 1 regardless of batch size or efficiency, so it cannot separate "1 request/s" from "200 concurrent streams".
- `DRAM_ACTIVE` is the best single DCGM gauge of decode intensity. Decode is HBM-bandwidth-bound per both papers, and NVIDIA says ~0.8 is a practical ceiling, so a decode-heavy server near 0.6–0.8 is close to saturated.
- `PIPE_TENSOR_ACTIVE` mainly tracks prefill and large-batch work. A decode-dominated server can look idle on it while being bandwidth-saturated. Never use it alone as an idle test.
- `SM_ACTIVE` counts memory-stalled warps as active, so it overstates decode work. `SM_OCCUPANCY` is a kernel-design property more than a load signal.
- Because `SM_ACTIVE` and `SM_OCCUPANCY` are off by default, they need a custom metrics ConfigMap in the GPU Operator.
- A PromQL rule written against `DCGM_FI_DEV_POWER_USAGE`, `DCGM_FI_DEV_GPU_UTIL` (0–100) or `DCGM_FI_DEV_FB_USED` (MiB) will lose its series after an upgrade to dcgm-exporter ≥ 4.9. A query on the new GPU_UTIL name that keeps a percent threshold will be off by 100×. The rule should treat a vanished series as UNKNOWN, not zero.

### Gaps
- Whether `PIPE_TENSOR_ACTIVE` (1004) counts FP8 (Hopper/Blackwell QGMMA/FP8 MMA) and FP4 tensor work. NVIDIA describes it only as "HMMA/IMMA"; this matters because many served models run FP8 on H100/H200/B200/B300. Not found in the sources.
- No published DCGM-level (not Nsight) measurements of GR_ENGINE / SM_ACTIVE / TENSOR / DRAM values for vLLM prefill vs decode at different batch sizes on H100/H200/B200.
  - A blog (itnext.io, "100% GPU Utilization, 39% of Rated FP16") reportedly shows an H100 inference pod with GPU_UTIL 100, SM_ACTIVE 0.18, SM_OCCUPANCY 0.11, TENSOR 0.04, DRAM 0.71.
  - The page returned 403 and the figures came only through a search summary, so they are unverified.
- Exact NVML GPU_UTIL sample period per product: the header says only "past sample period".
- Which dcgm-exporter version each NVIDIA GPU Operator release on OpenShift bundles. This decides whether the cluster sees the old or new metric names. Not checked.

## 2. Power: idle vs serving, the "< 25% of rated power over 24 h" rule, and idle floors

### Takeaway
A GPU with a model loaded but no requests draws roughly **17–29% of TDP**, depending on model:
- ~120–146 W on H100 (700 W)
- ~234 W on B200 (1000 W)
- ~103 W on L40S (350 W)
- ~80 W on A100 PCIe (300 W)

The reason is that an open CUDA context keeps clocks at full boost. Light decode on H100 is ~300 W (≈43%), rising to ~600 W (≈86%) at large batch.

A fixed "< 25% of rated power" rule therefore cannot fire on an idle L40S or A100 PCIe with a model loaded. It has only ~16 W of margin on B200, and on H100 it flags GPUs actively serving less than roughly 15–30% of the time. Subtracting a per-GPU **idle floor** (measured with the model loaded) and using the enforced power limit as the ceiling fixes most of this.

### Cited Findings
**Rated power (TDP)**
- H100 SXM 700 W and A100 SXM 400 W (Splitwise Table I: "Power 400W 700W 1.75×"). — [Splitwise PDF](https://www.cs.cmu.edu/~18742/papers/Patel2024.pdf)
- H200 SXM "Up to 700W (configurable)"; H200 NVL "Up to 600W (configurable)"; both 141 GB at 4.8 TB/s. — [NVIDIA H200 product page](https://www.nvidia.com/en-us/data-center/h200/)
- HGX B200: maximum TDP per GPU "configurable up to 1000 W". — [NVIDIA HGX B200 PCF summary](https://images.nvidia.com/aem-dam/Solutions/documents/HGX-B200-PCF-Summary.pdf) (seen via search snippet)
- B300 per-GPU TDP: sources conflict.
  - Supermicro's air-cooled HGX B300 system lists "1100W TDP" GPUs — [Supermicro HGX B300 datasheet](https://www.supermicro.com/datasheet/Datasheet_Supermicro_NVIDIA_AI_Factories_HGX_B300.pdf) (search snippet).
  - A press report says 1,400 W — [Tom's Hardware](https://www.tomshardware.com/tech-industry/artificial-intelligence/nvidias-next-gen-b300-gpus-have-1-400w-tdp-deliver-50-percent-more-ai-horsepower-report).
  - SemiAnalysis lists 1,200 W — [InferenceX B300](https://inferencex.semianalysis.com/chips/b300).
- The Parking Tax paper uses L40S 350 W, B200 1000 W, A100 (PCIe) 300 W and H100 700 W as TDPs. — [arXiv 2605.23918](https://arxiv.org/html/2605.23918)

**Idle power with and without a loaded model** (The Model Parking Tax, single-author preprint, 8bit.ai, v2 30 Nov 2026; nvidia-smi at 30 s, plus a DCGM-exporter production phase) — [arXiv 2605.23918](https://arxiv.org/html/2605.23918)

| GPU (TDP) | Bare idle, no CUDA context | Idle with CUDA context, no requests | Context overhead | SM clock with context |
|---|---|---|---|---|
| H100 SXM (700 W) | 71.8–73.3 W | 121.7 W | +49.9 W | 345 → 1980 MHz |
| A100 PCIe (300 W) | 53.7 W | 80.0 W | +26.3 W | 210 → 1410 MHz |
| L40S (350 W) | 35.6 W | 102.7 W | +67.2 W | 210 → 2520 MHz |
| B200 (1000 W) | 181.7 W | 233.6 W | +51.9 W | 120 → 1965 MHz |

- vLLM serving Qwen2.5-7B fp16 (~72 GB VRAM), between requests:
  - H100: **128.6 W**; 73.1 W with `CUDA_DISABLE_PERF_BOOST` (−55.5 W).
  - A100 SXM4: 73.9 W; 64.3 W with the flag.
- Idle power does not depend on memory size: VRAM slopes are < 0.02 W/GB, and the real model idles within 0.03 W of an empty 16 GB allocation. The per-GPU tax is ~52 W under TP=2, TP=4 and DP=2 on 4×H100.
- Production telemetry, 14 H100s over 18 days (DCGM Exporter → Prometheus, 30 s): bare idle averages **74.7 W**; idle with a CUDA context averages **145.5 W**.
- The cause is "boost-on-context": a CUDA context forces a DVFS boost.
- `CUDA_DISABLE_PERF_BOOST` (580-series driver, set at process start) recovers ~95–100% of the overhead. Steady-state latency is unaffected; the first request ramps for ~147 ms (H100) or ~220 ms (A100).
- Separate study (Watt Counts, arXiv 2604.09048, Apr 2026; NVML at 10 Hz):
  - H100 idle: 59 W.
  - Mean power under low server load: H100 NVL 90.8–101.7 W; H200 NVL 120.3–131.5 W, across model-size classes.
  - Under high load: H100 NVL up to 275.3 W; H200 NVL up to 336.7 W, for the XL class.
  - TDP is "a poor proxy for power draw in server scenarios".
  - The paper's Table 2 TDP for H200 NVL (700 W per the fetch summary) conflicts with NVIDIA's 600 W.
  — [Watt Counts](https://arxiv.org/html/2604.09048v1)

**Serving power vs batch / phase**
- Splitwise (H100, ISCA 2024):
  - "Since the prompt phase is compute intensive, its power draw increases with batch size. On the other hand, the token phase is memory bound and its power draw does not vary when increasing the number of tokens to process."
  - "the token generation phase incurs almost no latency impact when power capping by over 50% (i.e., 700 to 350W)", while prompt latency "increases substantially".
  - "Insight VI: While the prompt phase utilizes the power budget of the GPU efficiently, the token phase does not."
  — [Splitwise PDF](https://www.cs.cmu.edu/~18742/papers/Patel2024.pdf)
- H100-SXM5 decode power, per the vLLM Semantic Router fleet-sim power model, which cites ML.ENERGY Leaderboard v3.0 and a G2G-paper fit (secondary source, "as of March 2026"):
  - ~300 W at batch 1 (≈43% TDP)
  - ~435 W at batch 16
  - ~480–507 W at batch 32 (≈69–72%)
  - ~583–600 W at batch 128 (≈83–86%)

  The same page models A100-SXM4 at 373 W per GPU at batch 32 (TP=8, Nemotron-70B, measured with nvidia-smi). — [vLLM-SR Power Model Reference v0.3](https://vllm-sr.ai/docs/v0.3/fleet-sim/power-model/)
  - Conflict: Splitwise says decode power is flat with batch, while ML.ENERGY-derived data show it rising with batch. The setups differ (Splitwise reports normalized max/mean power at fixed lengths), so the shape is setup-dependent.
- Parking Tax: TP=2 vLLM on H100 runs "∼400 W under load" (≈57% of 700 W). — [arXiv 2605.23918](https://arxiv.org/html/2605.23918)
- POLCA (Microsoft, arXiv 2308.12908, Aug 2023): average and peak power use of LLM *inference* clusters leaves "substantial headroom", enough to fit 30% more inference servers in the same power envelope "with minimal performance loss". — [POLCA abstract](https://arxiv.org/abs/2308.12908)

**Power readings**
- NVML: `NVML_FI_DEV_POWER_AVERAGE` is "GPU power averaged over 1 sec interval, supported on Ampere (except GA100) or newer"; `NVML_FI_DEV_POWER_INSTANT` is "Current GPU power". Total energy is "in millijoules (mJ) since the driver was last reloaded". — [nvml.h](https://github.com/NVIDIA/go-nvml/blob/main/gen/nvml/nvml.h)

### Inferences
**The 25% rule against loaded-idle power** (my arithmetic, using the figures above):
- L40S: 25% of 350 W is 87.5 W, but loaded-idle is 102.7 W (29%). The rule never fires once a model is loaded.
- A100 PCIe: 25% of 300 W is 75 W, but loaded-idle is 80 W (27%). Also never fires.
- B200: the 250 W line sits only ~16 W above 233.6 W (23%). A few percent of activity crosses it, so the rule is noise-sensitive and calls nearly idle B200s "used".
- H100 SXM: the 175 W line is above loaded-idle of 122–146 W (17–21%).
  - With loaded-idle P_idle≈125 W, average power P = d·P_active + (1−d)·P_idle crosses 175 W at a duty cycle of d≈29% if P_active≈300 W (light decode), or d≈14% if P_active≈480 W.
  - So on H100 the rule means roughly "actively serving less than ~15–30% of the time".
- H200 NVL: 25% of 600 W is 150 W; low-load serving means are 120–131 W, so it is marginal. No pure-idle figure for H200 SXM, and none at all for B300.

**Why an idle floor helps:**
- The floor is a large and model-dependent share of TDP (5–30%).
- It shifts with driver and environment settings: `CUDA_DISABLE_PERF_BOOST` moves H100 from ~125 W to ~73 W.
- Lab and production differ: 121.7 W in the lab vs 145.5 W in production on H100.
- A better power signal is the dynamic fraction (P − P_floor) / (P_limit − P_floor), where:
  - P_floor is learned per GPU from samples with GR_ENGINE_ACTIVE≈0 *while a model is loaded* (not bare idle);
  - P_limit is the enforced limit (`DCGM_FI_DEV_POWER_MGMT_LIMIT`, new name `DCGM_FI_DEV_BOARD_POWER_LIMIT_ENFORCED_WATTS`) rather than datasheet TDP, because H200, B200 and B300 TDPs are configurable.

**Power remains a poor proxy for usefulness in decode.** Splitwise shows decode power barely moves with batch, so a GPU serving 2 streams and one serving 64 can draw similar watts. Power can confirm "idle vs active", but it is weak at telling "lightly vs heavily used" during decode. Pair it with DRAM_ACTIVE and with serving-side metrics (tokens/s, running requests).

### Gaps
- No measured idle-with-model power found for **H200 SXM, B300, or GB200/GB300**. B200 is covered only by the Parking Tax preprint (short 3-minute phases, n=18). B300 idle is unknown.
- No primary measurements of B200/B300 decode or prefill power as a share of TDP at different batch sizes. ML.ENERGY v3.0 reportedly covers B200, but I did not reach it directly.
- MLPerf Inference power results, "From Words to Watts" (Samsi et al. 2023) and DynamoLLM were not retrieved in this pass. Their specific numbers are not included.
- Splitwise Fig. 8's exact normalized decode power values (as a fraction of TDP) could not be read from the PDF text; only the qualitative statements are cited.
- The Parking Tax and Watt Counts papers are recent preprints without stated peer review. Treat their numbers as setup-dependent.

## 3. vLLM pre-allocates GPU memory, so framebuffer-used is always high

### Takeaway
Confirmed. vLLM sizes and reserves its KV cache up front, from a fraction of total GPU memory:
- `gpu_memory_utilization` defaulted to **0.9** through at least v0.11;
- current main uses **0.92**, or **1.0** with the new "extensible KV cache" that is the default on CUDA (merged 2 Nov 2026).

`DCGM_FI_DEV_FB_USED` (MiB), or `DCGM_FI_DEV_FB_USED_BYTES` in dcgm-exporter ≥ 4.9, therefore sits near 90–100% from startup to shutdown whether or not requests arrive. It says "a model is loaded", not "the GPU is busy".

### Cited Findings
- vLLM v0.10.0 / v0.11.0 `CacheConfig.gpu_memory_utilization: float = 0.9`: "The fraction of GPU memory to be used for the model executor… If unspecified, will use the default value of 0.9. This is a per-instance limit…". — [vLLM v0.11.0 vllm/config/cache.py](https://github.com/vllm-project/vllm/blob/v0.11.0/vllm/config/cache.py)
- vLLM main (Dec 2026): `DEFAULT_GPU_MEMORY_UTILIZATION = 0.92`. "If unspecified, 1.0 with the extensible KV cache (sized from measured memory) and 0.92 otherwise". With the extensible KV cache, "the default on CUDA and ROCm", users should leave it unset unless something needs memory vLLM does not measure. — [vLLM main vllm/config/cache.py](https://github.com/vllm-project/vllm/blob/main/vllm/config/cache.py); [vLLM engine args docs](https://docs.vllm.ai/en/latest/configuration/engine_args.html)
- The extensible KV cache "Reserve[s] the KV cache address range with device virtual memory and commit[s] physical pages after warmup, so the cache is sized from the memory actually free after CUDA graph capture rather than from a profiling estimate". It was introduced in PR "[Core] Extensible KV cache (#56492)", committed 2 Nov 2026. — [vLLM main cache.py](https://github.com/vllm-project/vllm/blob/main/vllm/config/cache.py); [commit history for cache.py](https://github.com/vllm-project/vllm/commits/main/vllm/config/cache.py)
- `--kv-cache-memory-bytes` (default None) overrides automatic sizing and "ignores gpu_memory_utilization". — [vLLM engine args docs](https://docs.vllm.ai/en/latest/configuration/engine_args.html)
- CUDA graphs "take up extra memory in the GPU" by default; `enforce_eager` disables them. — [vLLM docs: conserving memory](https://docs.vllm.ai/en/latest/configuration/conserving_memory.html)
- Idle power is independent of how much VRAM is allocated (< 0.02 W/GB). A loaded model idles within 0.03 W of an empty allocation of the same kind. Memory allocation carries no power signal either. — [arXiv 2605.23918](https://arxiv.org/html/2605.23918)
- dcgm-exporter units: `DCGM_FI_DEV_FB_USED` "Framebuffer memory used (in MiB)" (pre-4.9) → `DCGM_FI_DEV_FB_USED_BYTES` (bytes, 4.9+). It also exports `DCGM_FI_DEV_FB_FREE_BYTES`, `DCGM_FI_DEV_FB_CAPACITY_BYTES` and `DCGM_FI_DEV_FB_RESERVED_BYTES`. — [old CSV](https://github.com/NVIDIA/dcgm-exporter/blob/d5e5f510a1b6b393f39a43293ccd9dc985defc79/etc/default-counters.csv); [current CSV](https://github.com/NVIDIA/dcgm-exporter/blob/main/etc/default-counters.csv)

### Inferences
- `FB_USED / FB_CAPACITY` near 0.9 (or ~1.0 on vLLM releases with the extensible KV cache) is the normal state for any running vLLM pod. A high value proves a model is resident, never that it is being used.
- It is still useful as a **presence** signal. FB_USED near 0 on an allocated GPU means nothing is loaded: a crashed pod, a pod stuck in init, or a GPU allocated but unused. That is a stronger "wasted" signal than low power.
- KV-cache *usage* (how full the cache actually is) is only visible from vLLM's own `/metrics`, not from DCGM.

### Gaps
- Which vLLM release first shipped the extensible KV cache, and which Red Hat AI Inference Server / OpenShift AI vLLM builds include it. The 2 Nov 2026 merge falls just before v0.34.0 (16 Nov 2026), which likely contains it, but this is unverified.
- Other serving engines on the platform (SGLang, TGI, TensorRT-LLM/NIM) have their own pre-allocation defaults (for example SGLang `mem_fraction_static`). Not researched here.

## 4. Sampling and aggregation pitfalls

### Takeaway
dcgm-exporter samples every **30 s by default**, and profiling fields are multiplexed, can be blank, and can lag at startup. A 24 h `avg_over_time` of a sampled power gauge mixes duty cycle with intensity and hides diurnal peaks. Integrating energy counters (`increase()` of the energy counter) and computing duty-cycle fractions with percentiles is more robust.

### Cited Findings
- dcgm-exporter default `CollectInterval: 30000` (ms). — [dcgm-exporter appconfig/defaults.go](https://github.com/NVIDIA/dcgm-exporter/blob/main/internal/pkg/appconfig/defaults.go)
- DCGM profiling: default sampling 1 Hz, minimum query interval 100 ms, and metrics are averages over the interval.
  - Some metrics cannot be collected together, so DCGM multiplexes them by statistical sampling, and "higher collection frequencies can return zeroes" while metrics are grouped.
  - Use `dcgmi profile -l -i <gpu>` to list which can be collected concurrently.
  - Profiling conflicts with Nsight Systems/Compute. While paused (`dcgmi profile --pause`), values are BLANK.
  - It needs admin privileges.
  - Overhead is described only as "low performance overhead".
  — [DCGM Feature Overview](https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/feature-overview.html)
- dcgm-exporter 4.9.0 reports profiling, NVSwitch and CPU fields "once DCGM has sampled them; the first scrape after startup or a reload may not include them". — [release 4.9.0](https://github.com/NVIDIA/dcgm-exporter/releases/tag/4.9.0)
- 4.10.0: on mixed-model nodes the exporter starts "by collecting profiling fields common to all selected GPUs", and it recovers profiling watches after MIG changes. — [release 4.10.0](https://github.com/NVIDIA/dcgm-exporter/releases/tag/4.10.0)
- Profiling metrics exist only on datacenter GPUs from Volta onward. — [DCGM Feature Overview](https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/feature-overview.html)
- On MIG, the 4.8.4 image left DRAM and PCIe profiling metrics blank until 4.9.0. — [release 4.9.0](https://github.com/NVIDIA/dcgm-exporter/releases/tag/4.9.0)
- The energy counter is cumulative since driver reload: mJ in `DCGM_FI_DEV_TOTAL_ENERGY_CONSUMPTION`, J in `DCGM_FI_DEV_GPU_ENERGY_JOULES_TOTAL`. — [nvml.h](https://github.com/NVIDIA/go-nvml/blob/main/gen/nvml/nvml.h); [current CSV](https://github.com/NVIDIA/dcgm-exporter/blob/main/etc/default-counters.csv)
- NVML power: on Ampere (except GA100) and newer, the power field is a 1 s average; the instantaneous field is separate. — [nvml.h](https://github.com/NVIDIA/go-nvml/blob/main/gen/nvml/nvml.h)
- Production DCGM-exporter → Prometheus telemetry at 30 s was enough to see the ~71 W bare-vs-context idle gap on H100s over 18 days. — [arXiv 2605.23918](https://arxiv.org/html/2605.23918)

### Inferences
- **30 s snapshots of a 1 s average:** each power sample covers only ~1/30 of its interval. Over 24 h (~2,880 samples) the mean is unbiased for steady patterns, but sub-30 s bursts are sampled randomly. `increase(energy_counter[24h]) / 86400` gives the exact mean watts (handle counter resets on driver reload).
- **A 24 h average hides shape.** A GPU saturated for 4 business hours and idle for 20 averages about the same as one at 20% load all day. Report these alongside or instead of the mean:
  - duty cycle: the fraction of samples with `GR_ENGINE_ACTIVE` > ~0.05;
  - peak: `max_over_time` and `quantile_over_time(0.95, …)` of `DRAM_ACTIVE` or dynamic power.
- **Missing samples bias averages.** `avg_over_time` averages only the samples that exist, so exporter restarts, blank profiling windows (Nsight, MIG reconfiguration, first scrape) and renamed series all distort it silently. Count samples (`count_over_time`) against the expected 2,880 per 24 h, and mark the window UNKNOWN below a coverage threshold.
- **Utilization gauges are interval averages.** Averaging 30 s snapshots of them over 24 h is fine for a duty-cycle estimate. Do not average per-GPU ratios across GPUs with different SM counts or MIG slices without weighting.

### Gaps
- Whether dcgm-exporter's profiling gauges report the last 1 s DCGM sample or an average over the whole 30 s collect interval. Not documented in the sources read.
- Thanos downsampling (5 m / 1 h) effects on long-range `avg_over_time` and `max_over_time` were not researched with sources.
- No quantitative overhead figures for DCGM profiling collection (beyond "low") were found.

## 5. Published thresholds for "idle GPU"

### Takeaway
Every published idle detector found uses **near-zero activity over a time window**, never a share of rated power:
- Run:ai: zero utilization in each 30 s window;
- Red Hat gpu-pruner: peak GR_ENGINE_ACTIVE below ~1% over 35 min;
- AMD Resource Manager: < 10% activity;
- HPE Ezmeral: any usage > 0 in the last 300 s.

None targets latency-sensitive LLM serving specifically, and Run:ai's idle rule excludes inference workloads.

### Cited Findings
- Run:ai "Idle GPU Time Limit" / "Idle GPU timeout":
  - Idle time is measured with `runai_gpu_idle_seconds_per_workload`, which "determines the total duration of zero GPU utilization within each 30-second interval". A fully idle 30 s window adds 30 s; otherwise the count resets.
  - It applies to Preemptible Workspaces, Non-preemptible Workspaces and Training. Inference is not listed.
  - "To make Idle GPU timeout effective, it must be set to a shorter duration than the workload duration of the same workload type."
  — [Run:ai docs, Scheduling Rules](https://run-ai-docs.nvidia.com/saas/platform-management/policies/scheduling-rules)
- Red Hat gpu-pruner (Red Hat Developer, Fahim Uddin, 31 Aug 2026):
  - It uses `DCGM_FI_PROF_GR_ENGINE_ACTIVE` / `DCGM_FI_DEV_GPU_UTIL` from Prometheus.
  - A workload is idle if its **peak** engine activity stays under `--idle-threshold` (the article says "1%"/"0.01") for the whole window. The default lookback is **35 min** (`-t`), and only pods older than the window are evaluated.
  - The action is to scale the root owner to zero; for KServe InferenceServices that means `minReplicas` → 0.
  - It targets Deployments, ReplicaSets, StatefulSets, InferenceServices, Notebooks and LeaderWorkerSets.
  - It runs dry-run by default and can send Slack notices with a grace period.
  - Caveat: long GPU-silent startup phases can trigger false scale-downs.
  — [Red Hat Developer: gpu-pruner](https://developers.redhat.com/articles/2026/08/31/stop-wasting-gpu-allocation-in-kubernetes-with-gpu-pruner)
- AMD Resource Manager: a workload is idle if it uses "less than 10% of the GPU compute it has been allocated", plus an idle timer (search snippet). — [AMD ROCm blog: RM pre-emption](https://rocm.blogs.amd.com/software-tools-optimization/rm-pre-empt/README.html)
- HPE Ezmeral Unified Analytics: default usage threshold 0.0; "if any pod has a GPU usage of greater than 0 in the last 300 seconds, it cannot be preempted" (search snippet). — [HPE Ezmeral GPU resource management](https://docs.ezmeral.hpe.com/unified-analytics/15/ManageClusters/gpu-resource-management.html)
- NVIDIA's efficiency (not idle) guidance: SM Activity ≥ 0.8 is necessary for effective use; < 0.5 is likely ineffective. — [DCGM Feature Overview](https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/feature-overview.html)

### Inferences
- The industry pattern is "activity ≈ 0 for N minutes" (zero, < 1% or < 10% of engine activity) with windows from 30 s granularity to 35 min. That is a clean "idle" definition that power alone cannot give, because of the 17–29% TDP context floor.
- For a *barely used* serving GPU (not fully idle), no published threshold was found. A defensible GPU-side composite would be:
  - duty cycle from GR_ENGINE_ACTIVE (share of time > ~0.05);
  - intensity from DRAM_ACTIVE (decode) and TENSOR_ACTIVE (prefill) while active;
  - dynamic power above a learned loaded-idle floor.

  Each would be reported as a time fraction, not a 24 h mean.
- Run:ai's exclusion of inference, and gpu-pruner's startup caveat, both reflect that serving endpoints are often idle by design (waiting for traffic). Charging them as waste is a policy choice separate from what telemetry detects.

### Gaps
- Run:ai's default timeout values, and whether Run:ai exposes an "allocated but idle" metric for inference, were not found.
- No cloud provider (AWS/GCP/Azure) documented idle-GPU threshold was found in this pass. GKE and Azure ML idle-shutdown thresholds were not checked.
- No source was found that validates a power-based idle threshold (such as "< 25% of TDP") against ground truth.
