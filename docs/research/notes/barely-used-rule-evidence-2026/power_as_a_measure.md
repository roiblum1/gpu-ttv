# Is GPU power (or "GPU utilization %") a sound measure of whether a served LLM is used?

Research date: 2026-12-13. Scope: H100, H200, B200, B300, L40S running vLLM-style LLM serving, with power read from DCGM / dcgm-exporter. The rule under review flags a served model as "barely used" when its GPUs averaged under 25% of rated power (rated = power limit) over 24 h.

Evidence labels used on every finding:
- **published**: peer-reviewed paper, official vendor documentation, or source code.
- **preprint**: arXiv or similar, no stated peer review.
- **secondary**: third-party blog, vendor marketing, forum, or a search-engine summary of a page I could not open.
- **inferred**: my own arithmetic or reasoning from the cited figures.

This file builds on `docs/research/notes/llm-serving-underuse-formula/gpu_telemetry_and_power.md` (2026-12-07). Facts repeated from there are marked "(also in earlier notes)". New for this round:
- H200 SXM decode power;
- independent L40S execution-idle figures;
- Watt Counts L40S numbers;
- NVIDIA's own idle-waste method;
- B300 power-limit facts;
- the DCGM requested-vs-enforced power-limit fields;
- the MoE dummy-pass mechanism;
- 2025–2026 critiques.

Pre-2025 sources are used only where nothing newer covers the point, and each one is flagged.

## 1. Measured power with nothing running and with a model loaded but no requests (H100, H200, B200, B300, L40S)

### Takeaway
With a model loaded and no requests, a GPU draws roughly **17–31% of its power limit**, because an open CUDA context holds the SM clock at boost:
- H100 SXM: 122–146 W of 700 W.
- B200: ~234 W of 1,000 W.
- L40S: 103–110 W of 350 W.

Bare idle, with no process at all, is much lower: 10–18% of the limit. No public measurement of loaded-idle power was found for **H200 (SXM or NVL)** or **B300**. Every source for loaded idle is a 2026 preprint.

### Cited Findings
**Loaded idle vs bare idle**

"The Model Parking Tax" (single author, v1 15 Apr 2026, v2 30 Nov 2026) — preprint (also in earlier notes), [arXiv 2605.23918](https://arxiv.org/abs/2605.23918v2); per-GPU table in [HTML](https://arxiv.org/html/2605.23918):
- Its main claim: "idle power depends not on the resident model but on whether a CUDA context exists". The context "forces a DVFS transition that holds the SM clock at full speed at 0% utilization, adding 26-67 W per GPU".
- Bare idle → loaded idle, per GPU:
  - H100 SXM: 71.8–73.3 W → **121.7 W** (17.4% of 700 W).
  - B200: 181.7 W → **233.6 W** (23.4% of 1,000 W).
  - L40S: 35.6 W → **102.7 W** (29.3% of 350 W).
  - A100 PCIe: 53.7 W → **80.0 W** (26.7% of 300 W).
- vLLM between requests on H100: 128.6 W.
- Production fleet, 14 H100s over 18 days: loaded idle averaged 145.5 W (20.8%) against 74.7 W bare.
- Setting `CUDA_DISABLE_PERF_BOOST` "recovers roughly 95-100% of this overhead". Allocated VRAM "has no measurable effect".

"The Energy Cost of Execution-Idle in GPU Clusters" (Lei, Fernandez, Strubell, Sherry et al., 6 Apr 2026) — preprint, [arXiv 2604.04745](https://arxiv.org/abs/2604.04745); details from the [HTML](https://arxiv.org/html/2604.04745):
- It independently confirms the L40S floor. "Execution-idle" (a program loaded, activity near zero) draws "around 110 W" on L40S, against a deep-idle baseline of "roughly 35 W". That is 31% vs 10% of 350 W.
- Pinning the SM clock to its minimum cut execution-idle power "from 105 W to 61 W". Lowering both SM and memory clocks brought it to 35 W.
- Data: 756 GPUs (A6000, RTX 6000 Ada, L40(S), A100, H100, B200), sampled at 1 Hz for 31 days (4 Feb – 7 Mar 2026).
- Execution-idle is 19.7% of in-execution time and 10.7% of energy. The B200 per-GPU wattage is in a figure that I could not read.

"Watt Counts" (UPM / ZHAW, 10 Apr 2026, NVML at 10 Hz) — preprint, [arXiv 2604.09048](https://arxiv.org/html/2604.09048v1):
- H100 NVL idle: **59 W**, which is 14.8% of the paper's 400 W TDP. It is not stated whether a CUDA context was open.

Other B200 figure:
- Vultr inference cookbook (11 Mar 2026): "At idle, GPUs draw approximately 140W each" on HGX B200 (14% of 1,000 W). It does not say whether a context was open or how this was measured — secondary, [Vultr docs](https://docs.vultr.com/inference-cookbook/cuda/getting-started/hardware-overview).
- This conflicts with Parking Tax's 181.7 W bare idle for B200. The setups differ (driver, cooling, persistence mode, and whether the figure is bare or loaded idle are unknown).

**Mislabelled "idle" in one paper**
- "The 1/W Law" (vLLM Semantic Router project, U. Chicago, MBZUAI, 18 Mar 2026) — preprint, [arXiv 2603.17280](https://arxiv.org/html/2603.17280v1).
- It says a GPU "serving a single request idles near 43% of its thermal design power". It gives H100-SXM5 "idle" as 300 W, measured, citing ML.ENERGY / Chung et al. 2026.
- That 300 W is **batch-1 decode, not idle**.
- It also *projects*, rather than measures, H200 at 300 W, B200 at 430 W and GB200 at 516 W, labelled "FAIR" with ±20% uncertainty. It states: "For B200-SXM, no published power-vs-concurrency curves existed as of March 2026."
- Do not read these as loaded-idle measurements.

**Power limits ("rated") per GPU**
- **H200** — published, [NVIDIA H200 page](https://www.nvidia.com/en-us/data-center/h200/) (also in earlier notes):
  - SXM: "Up to 700W (configurable)".
  - NVL: "Up to 600W (configurable)".
- **B200** — published, [NVIDIA HGX B200 PCF summary](https://images.nvidia.com/aem-dam/Solutions/documents/HGX-B200-PCF-Summary.pdf) (also in earlier notes; search snippet only):
  - HGX B200: "configurable up to 1000 W" per GPU.
- **B300**:
  - NVIDIA's Blackwell Ultra tech blog (22 Aug 2025, updated 24 Sep 2025) lists TGP "Up to 1,400W" for Blackwell Ultra (GB300 configuration) and "Up to 1,200W" for Blackwell. It gives no separate HGX B300 figure — published, [NVIDIA Developer Blog](https://developer.nvidia.com/blog/inside-nvidia-blackwell-ultra-the-chip-powering-the-ai-factory-era).
  - SemiAnalysis InferenceX (2026): "B300 has a 1,100 W TDP per chip, and about 1.9 kW all-in per chip" — secondary, [InferenceX B300](https://inferencex.semianalysis.com/chips/b300).
  - Supermicro: air-cooled HGX B300 with "1100W TDP" GPUs — secondary, search snippet ([Supermicro datasheet](https://www.supermicro.com/datasheet/Datasheet_Supermicro_NVIDIA_AI_Factories_HGX_B300.pdf)).
  - Glenn Klockwood's B300 page (1 Jul 2026): GB300 "runs at up to 1,400 W". B300 has "similar power consumption to B200" — secondary, [glennklockwood.com](https://glennklockwood.com/garden/processors/B300).
- **L40S**: 350 W in Parking Tax ([arXiv 2605.23918](https://arxiv.org/html/2605.23918)) and in LLM-PowerTrace Table 4 ([arXiv 2610.38315](https://arxiv.org/html/2610.38315v1)). Conflict: Watt Counts uses **300 W** for L40S and reports a maximum observed draw of 357 W, above its own listed TDP — preprint, [arXiv 2604.09048](https://arxiv.org/html/2604.09048v1).
- **H100 NVL**: Watt Counts and WattGPU use 400 W — preprint, [arXiv 2607.02391](https://arxiv.org/html/2607.02391). Watt Counts also lists H200 NVL at 700 W, which conflicts with NVIDIA's 600 W.

**MLPerf Power**
- MLPerf Power (MLCommons; v1 Oct 2024, v2 Feb 2025; presented at HPCA 2025 per MLCommons) reports "1,841 reproducible measurements from 60 systems" — published, [arXiv 2410.12032](https://arxiv.org/abs/2410.12032).
- It measures energy efficiency for benchmark runs at load. I found no idle or loaded-idle figures in it.
- A search for MLPerf Inference v5.1 power results for H200 or B200 returned only throughput results (for example [HPCwire, 10 Sep 2025](https://hpcwire.com/2025/09/10/mlperf-inference-v5-1-results-land-with-new-benchmarks-and-record-participation)).

### Inferences
- Shares of the power limit, from the figures above:

  | GPU | Bare idle | Loaded idle |
  |---|---|---|
  | H100 SXM | 10–11% | 17–21% |
  | B200 | 14–18% | 23% |
  | L40S | ~10% | 29–31% |
  | A100 PCIe | — | 27% |

  Loaded idle, not bare idle, is the state of every deployed vLLM replica that has no traffic.
- **L40S and A100 PCIe**: loaded idle is already above the 25% line. The power test cannot fire on these GPUs while a model is loaded.
- **B200**: the 250 W line is only ~16 W above loaded idle. In production the H100 floor ran ~24 W above the lab figure (145.5 vs 121.7 W). A similar shift on B200 would put loaded idle above the line, and the test would never fire.
- **H100 SXM**: the line (175 W) sits 30–53 W above loaded idle, so the test does fire on a fully idle H100.
- **B300 and H200**: their loaded-idle floors are unmeasured in public, so any statement about them is extrapolation.
- The floor is a **configuration property**, not a usage property. A driver flag (`CUDA_DISABLE_PERF_BOOST`) or SM-clock pinning moves it by 45–67 W without any change in traffic. A power test's verdict can therefore flip after a driver or Operator change.

### Gaps
- **H200 SXM / H200 NVL**: no bare or loaded-idle measurement found, in a paper, vendor doc or forum. The closest are low-load serving means (Section 2).
- **B300 (HGX or GB300)**: no idle, loaded-idle or serving power measurement found. TechInsights' HGX B300 benchmark (27 Jul 2026) measured wall and GPU power, but the numbers are paywalled ([TechInsights](https://www.techinsights.com/blog/nvidia-hgx-b300-ai-infrastructure-benchmarking)).
- **B200 loaded idle** rests on one preprint (Parking Tax, short phases) plus an unsourced vendor-neutral cookbook figure that conflicts with it.
- A claim that "with one GPU busy in an eight-GPU B200/GB200 server, idle GPUs and the platform accounted for 80–86% of server power" appeared in a search summary. I could not find or verify its source, so it is not used.

## 2. How power tracks useful work in LLM inference

### Takeaway
Power rises with batch size, but far less than proportionally to tokens served:
- Energy per output token falls **17–72×** from 1 to 256 requests in flight.
- On H100, power only doubles (≈300 W → ≈600 W) from batch 1 to batch 128.

Decode is memory-bound, so a GPU decoding continuously at small batch can draw **21–31% of its limit** (H200 SXM, 150–215 W at batch 1). Meanwhile an H100 serving a single stream sits near 43% (300 W). So the same light workload lands on opposite sides of a 25% line depending on GPU and setup.

Power can also stay elevated without useful work:
- the loaded-idle boost (Section 1);
- MoE data-parallel "dummy" forward passes;
- execution-idle gaps between requests.

### Cited Findings
**Power vs batch and load**
- ML.ENERGY team, "Where Do the Joules Go?" (U. Michigan, v2 30 Jan 2026; vLLM 0.11.1; H100 and B200; 46 models, 1,858 configurations) — preprint, [arXiv 2601.22076](https://arxiv.org/html/2601.22076v2):
  - "power draw increases with batch size".
  - Energy per token "drops at first, then plateaus as GPU utilization approaches saturation".
  - When a GPU is underused it "will consume static power for the entire execution time, regardless of how well the GPU is utilized". In one case "40% of the time the GPU is consuming static power while making little progress".
  - Its Figure 4 gives power as % of TDP, but the values are not in the text.
- H100-SXM5, from ML.ENERGY measurements as reported by the 1/W Law paper (18 Mar 2026; it says the fit has under 3% error):
  - ~300 W at batch 1 (≈43% of 700 W);
  - ~600 W at batch 128 (≈86%).

  Preprint reporting another preprint's data — [arXiv 2603.17280](https://arxiv.org/html/2603.17280v1). Intermediate points from the vLLM-SR fleet-sim page: ~435 W at batch 16 and ~480–507 W at batch 32 — secondary (also in earlier notes), [vLLM-SR power model](https://vllm-sr.ai/docs/v0.3/fleet-sim/power-model/).
- "LLM-PowerTrace" (NYU / MIT / U. Alberta, 28 Oct 2026; DCGM at a nominal 100 ms) — preprint, [arXiv 2610.38315](https://arxiv.org/html/2610.38315v1):
  - Heavier load "raises power only until the GPU reaches its power limit"; beyond that, extra work shows up as latency.
  - Energy per output token falls "17–72×" when requests in flight rise from 1 to 256.
  - Sparse or bursty arrivals "let the GPU drain to idle between requests".
  - DCGM field 155 (board power) "is a smoothed average that attenuates sub-second peaks"; field 157 is instantaneous.

**Low power while serving real traffic (memory-bound decode)**
- "The Illusion of Power Capping in LLM Decode" (Erlangen NHR / FAU, v2 29 Oct 2026; H200 SXM, 700 W TDP; NVML at 50 ms plus the energy counter) — preprint, [arXiv 2605.11999](https://arxiv.org/html/2605.11999):
  - Decode power "stays at 147–292 W on a 700 W-TDP GPU" (21–42%).
  - At batch 1 with 1K output tokens, power stays "within 150–215 W" (21–31%) for every cap from 280 to 700 W.
  - Throughput "moves <3% across the full 280–700 W cap range". "The SM clock does not respond to the configured limit", because decode waits on HBM.
  - A 5× clock cut gives only ~1.5× less power. Clocks above 1590 MHz add "about 9% power and no throughput".
  - The cap engages only at large batch with long generation, where a 280 W cap can cut attention-model throughput by up to 44%.
  - Its conclusion: "The configured power limit misrepresents what the GPU does."
  - NCU runs used a 600 W limit set by the computing centre.
- Watt Counts (10 Apr 2026; Poisson arrivals at λ = 0.017 low / 0.3 high; NVML 10 Hz) — preprint, [arXiv 2604.09048](https://arxiv.org/html/2604.09048v1). Mean power by model-size class:

  | GPU | Low load | High load |
  |---|---|---|
  | H100 NVL | 90.8–101.7 W | 119.9–275.3 W |
  | H200 NVL | 120.3–131.5 W | 151.7–336.7 W |
  | L40S | 113.6–123.5 W | 166.6–237.6 W |
  | A100 SXM4 40 GB | 67.4–71.1 W | 112.7–179.0 W |

  - "while TDP is a useful proxy for mean power draw comparisons in batch scenarios, it is a poor proxy in server scenarios".
  - Mean power converges toward idle under server load, especially for small models (paraphrase).
- WattGPU (same group, 2 Jul 2026), built on the Watt Counts data — preprint, [arXiv 2607.02391](https://arxiv.org/html/2607.02391):
  - Using plain TDP as the power estimate gives a median absolute percentage error of **190.1%** in server scenarios; load-scaled TDP gives 26.0%.
  - Offline (saturated) power "tends to the GPU's TDP regardless of which LLM is running", except H100/H200 with very small models, where vLLM does not reach full utilization.
- "Architectural Trade-offs … power-capping NVIDIA H100 and H200" (Erlangen NHR, v2 15 Jul 2026; microbenchmarks, not LLM serving) — preprint, [arXiv 2604.11391](https://arxiv.org/html/2604.11391):
  - In memory-bound Triad, memory power saturates at ~125 W (H100) and ~220 W (H200).
  - The H200 needs ≥550 W for peak bandwidth.
  - The H200 "fails to strictly enforce the 200 W limit during memory-bound execution", drawing ~250 W.
  - Random input data raised power by up to 100 W compared with constant data, so power depends on data as well as work.
- Splitwise (Microsoft / UW, ISCA 2024) — published, **pre-2025**; still the clearest peer-reviewed statement of decode power behaviour on H100 (also in earlier notes), [Splitwise PDF](https://www.cs.cmu.edu/~18742/papers/Patel2024.pdf):
  - The token (decode) phase "is memory bound and its power draw does not vary when increasing the number of tokens to process".
  - Decode "incurs almost no latency impact when power capping by over 50% (i.e., 700 to 350W)".
  - Conflict: ML.ENERGY data show decode power rising with batch (300 → 600 W). The curve's shape depends on the setup.

**High power while serving very few tokens**
- Loaded idle: the boost-on-context floor of +26–67 W per GPU at 0 requests — preprint, [arXiv 2605.23918](https://arxiv.org/abs/2605.23918v2).
- In replayed industry serving traces (vLLM, Llama-13B, L40S), online serving spent **61% of in-execution time and 48% of energy in execution-idle**. In one serving experiment, energy "nearly halves, even though utilization stays almost the same". "Overall cluster utilization should not be used as a proxy metric for power draw." — preprint, [arXiv 2604.04745](https://arxiv.org/html/2604.04745).
- Single-stream decode on H100 draws ~300 W (≈43% of TDP), well above a 175 W line, while serving one request — preprint, [arXiv 2603.17280](https://arxiv.org/html/2603.17280v1).
- **MoE with data parallelism (vLLM docs)** — published, [vLLM data-parallel deployment](https://docs.vllm.ai/en/latest/serving/data_parallel_deployment.html):
  - "when any requests are in progress in any rank, we must ensure that empty "dummy" forward passes are performed … in all ranks that don't currently have any requests scheduled".
  - Expert layers "are required to synchronize during every forward pass".
  - Ranks with no work therefore execute kernels, and draw power, while doing nothing. The docs give no power figure.
- **Communication-bound MoE**: extra power "primarily accelerates communication overhead" rather than useful computation (A100 only) — preprint, [PALS, arXiv 2605.21427](https://arxiv.org/html/2605.21427v1), 20 May 2026.
- **The opposite failure for utilization %**: Modal (24 Feb 2025) watches **power and heat** to catch deadlocked communication kernels. These look fully used on kernel-utilization metrics but complete no useful work — secondary, [Modal GPU utilization guide](https://modal.com/blog/gpu-utilization-guide).
- An NVIDIA forum user reports an idle vLLM process pinning a GB10 at max graphics clock. `VLLM_SLEEP_WHEN_IDLE=1` did not help. This is a desktop part, cause unresolved — secondary, [NVIDIA Developer Forums](https://forums.developer.nvidia.com/t/an-idle-vllm-process-consistently-pins-the-nvidia-gb10-gpu-at-max-graphics-clock/365325).

**Measurement accuracy**
- "Part-time Power Measurements: nvidia-smi's Lack of Attention" (Oxford; arXiv Dec 2023, v3 later) — preprint, **pre-2025**; still relevant because it concerns the H100 power sensor in today's fleets. Seen as a search snippet, [arXiv 2312.02741](https://arxiv.org/html/2312.02741v3):
  - nvidia-smi power error is about ±5% rather than NVIDIA's claimed ±5 W.
  - On A100 and H100 "only 25% of the runtime is sampled".
- On A100 and H100, on-board sensors "sample only part of the runtime and may average over a window" — preprint, [arXiv 2610.38315](https://arxiv.org/html/2610.38315v1).

### Inferences
- Watts are a poor gauge of served traffic because tokens per joule varies 17–72× with concurrency. Two GPUs at the same 24 h mean power can be serving traffic that differs by an order of magnitude.
- Power separates "nothing loaded or deep idle" from "something running" reasonably well. It separates "lightly used" from "heavily used" badly during decode, and its floor is set by configuration (clocks, driver flags, data-parallel dummy passes).
- The same light workload falls on opposite sides of a 25% line on different GPUs:
  - H100 SXM batch-1 decode ≈ 43% passes.
  - H200 SXM batch-1 decode 21–31% can fail.
  - L40S low-load serving 32–35% passes.
  - H200 NVL low-load serving 20–22% of 600 W fails.

  A rule that reads one stream as "used" on one GPU and "barely used" on another is not measuring use.
- A 24 h mean multiplies duty cycle by intensity. With 61% of serving time in execution-idle (L40S replay), a mean can sit near the floor for a deployment that has real but bursty traffic. A deployment at constant low concurrency can sit above it.

### Gaps
- No **measured** B200 or B300 power-vs-batch or power-vs-request-rate curve was found. ML.ENERGY v3.0 (released 4 Feb 2026, [newsletter](https://buttondown.com/ml-energy/archive/release-the-mlenergy-leaderboard-v30)) covers B200, but the per-GPU watts are not in the paper text and I did not reach the leaderboard data.
- No 2025–2026 source measured the power cost of vLLM MoE dummy passes or of NCCL/DeepEP waits on idle ranks.
- No source directly confirmed busy-polling GPU kernels in vLLM on NVIDIA datacenter GPUs. The known idle busy-wait reports concern CPU threads (`VLLM_SLEEP_WHEN_IDLE`) or ROCm.

## 3. What NVIDIA documents about utilization metrics, idle detection, DCGM 4.x names, and power limits

### Takeaway
NVIDIA's own idle-waste programme uses **GPU activity** (`DCGM_FI_DEV_GPU_UTIL`, moving to `GR_ENGINE_ACTIVE`) over **one hour of continuous inactivity**. It does not use power. Its 2026 fleet tools alert on low *utilization* and use power only for budgets and anomalies.

DCGM 4.6–4.7 renamed the power and utilization fields, and dcgm-exporter 4.9.0 switched its exported names. "Power limit" is several distinct fields: requested (160), default (163), enforced (164), min and max (161/162). The **enforced** limit is the one that reflects all limiters.

### Cited Findings
**Definitions**
- nvidia-smi GPU utilization is the "Percent of time over the past sample period during which one or more kernels was executing on the GPU". "The sample period may be between 1 second and 1/6 second depending on the product." — published, [nvidia-smi documentation](https://docs.nvidia.com/deploy/nvidia-smi/index.html)
- nvidia-smi power fields — published, same page:
  - Average Power Draw: "for the entire board for the last second".
  - Current Power Limit: "currently enforced by the power management algorithm".
  - Requested Power Limit: "requested by software like nvidia-smi".
  - Default Power Limit.
  - Min / Max Power Limit.
  - Module "Enforced Power Limit" (Hopper and newer).
  - The "GPU Idle" clock-event reason is marked deprecated.
- DCGM field definitions, current names — published, [DCGM field IDs](https://docs.nvidia.com/datacenter/dcgm/latest/dcgm-api/dcgm-api-field-ids.html):

  | ID | Name | Definition |
  |---|---|---|
  | 155 | `DCGM_FI_DEV_BOARD_POWER_WATTS` | "Power usage for the device in Watts" |
  | 157 | `…BOARD_POWER_RAW_WATTS` | instantaneous power |
  | 160 | `…BOARD_POWER_LIMIT_REQUESTED_WATTS` | "Current Power limit for the device" |
  | 163 | `…_DEFAULT_WATTS` | default limit |
  | 164 | `…_ENFORCED_WATTS` | "Effective power limit that the driver enforces after taking into account all limiters" |
  | 1001 | `GR_ENGINE_UTIL_RATIO` | "Ratio of time the graphics engine is active" |
  | 1002 | `SM_UTIL_RATIO` | "ratio of cycles an SM has at least 1 warp assigned" |
  | 1005 | `DRAM_UTIL_RATIO` | "ratio of cycles the device memory interface is active" |

**Renames**
- DCGM changelog — published, [DCGM release notes](https://docs.nvidia.com/datacenter/dcgm/latest/release-notes/changelog.html):
  - 4.6.0 renames: `DCGM_FI_DEV_GPU_UTIL` → `…GPU_UTIL_RATIO`, `DCGM_FI_PROF_SM_ACTIVE` → `…SM_UTIL_RATIO`, `DCGM_FI_DEV_POWER_USAGE` → `…BOARD_POWER_WATTS`, `DCGM_FI_DEV_ENFORCED_POWER_LIMIT` → `…BOARD_POWER_LIMIT_ENFORCED_WATTS`, and `DCGM_FI_DEV_POWER_MGMT_LIMIT` → `…BOARD_POWER_LIMIT_REQUESTED_WATTS`.
  - "Existing names remain available as deprecated aliases".
  - 4.7.0: "Field ID 203 remains the integer percentage `DCGM_FI_DEV_GPU_UTIL`" and a new ratio field ID was added.
  - The field-ID page lists ID 203 under the `_RATIO` name. NVIDIA's docs are inconsistent here.
- dcgm-exporter 4.9.0 (6 Nov 2026 per earlier notes) — published, [release 4.9.0](https://github.com/NVIDIA/dcgm-exporter/releases/tag/4.9.0):
  - It renames "the 23 default and profiling-preset fields that DCGM 4.7 deprecates to their new DCGM 4.7 names".
  - Utilization moves from a percentage to a "0 to 1 ratio".
  - The release page describes no global option to keep the old names; only per-pod metrics are emitted under both names.

**Interpretation guidance**
- NVIDIA's DCGM guide: SM Activity ≥ 0.8 is "necessary, but not sufficient" for effective use, and < 0.5 likely means ineffective use. Profiling metrics are multiplexed and can be blank — published (also in earlier notes), [DCGM Feature Overview](https://docs.nvidia.com/datacenter/dcgm/latest/user-guide/feature-overview.html).

**NVIDIA's own idle-waste method**
- Blog, 25 Nov 2025 — published (official blog), [NVIDIA Developer Blog](https://developer.nvidia.com/blog/making-gpu-clusters-more-efficient-with-nvidia-data-center-monitoring/):
  - "A workload was considered idle when a full hour of continuous GPU inactivity was detected."
  - "the DCGM_FI_DEV_GPU_UTIL field was used as the primary indicator of high-level GPU activity". They plan to move to `DCGM_FI_PROF_GR_ENGINE_ACTIVE`.
  - Waste fell "from roughly 5.5 % to about 1%". Reaper thresholds are user-tunable.
  - Power is not used in the waste metric.
- NVIDIA Fleet Intelligence (11 May 2026): "custom alerts for low utilization thresholds". Power is tracked to "stay within data center budgets", for performance per watt and for anomaly alerts, not as a utilization proxy — published (official blog), [NVIDIA Developer Blog](https://developer.nvidia.com/blog/introducing-nvidia-fleet-intelligence-for-real-time-gpu-fleet-visibility-and-optimization/).
- NVIDIA Kubernetes GPU visibility (21 May 2026): per-GPU utilization against configurable thresholds. It warns of "high nominal demand but low effective utilization". No numeric idle threshold, no power — published (official blog), [NVIDIA Developer Blog](https://developer.nvidia.com/blog/get-real-time-visibility-into-gpu-usage-across-kubernetes-clusters/).

**Power limits are configurable and profile-driven**
- NVIDIA data-center power profiles (blog 4 Dec 2025; paper v1 4 Oct 2025, v2 5 Dec 2025) — published (official blog) and preprint, [NVIDIA blog](https://developer.nvidia.com/blog/optimize-data-center-efficiency-for-ai-and-hpc-workloads-with-power-profiles/); [arXiv 2510.03872](https://arxiv.org/abs/2510.03872):
  - Released with B200, Max-Q and Max-P profiles set power limit, SM and memory clocks.
  - "up to 15% energy savings while maintaining performance levels above 97%".
  - The inference profile saves 8% power for a 3% performance loss.
  - They are set through the scheduler, nvidia-smi, DCGM or Redfish.

### Inferences
- "Rated power = the power limit" is ambiguous in DCGM. Field 160 (requested, formerly `POWER_MGMT_LIMIT`) is what software asked for. Field 164 (enforced) is what the GPU actually obeys after all limiters.
- Earlier notes paired `DCGM_FI_DEV_POWER_MGMT_LIMIT` with the new *enforced* name. Per the 4.6.0 changelog, `POWER_MGMT_LIMIT` maps to **REQUESTED** (160), and `ENFORCED_POWER_LIMIT` maps to ENFORCED (164). This corrects the earlier notes.
- With power profiles and site caps (for example the 600 W H200 limit in the Erlangen study), the 25% line moves with configuration, not with usage. Capping an H200 from 700 to 600 W lowers the line from 175 to 150 W. The loaded-idle floor stays where it was, so fewer idle GPUs are caught.
- NVIDIA, Run:ai and Red Hat (earlier notes) all detect idle with activity metrics held near zero for a window. None uses a share of rated power.

### Gaps
- NVIDIA publishes no guidance, that I found, on detecting under-used *inference* deployments, as opposed to idle batch jobs.
- Release dates of DCGM 4.6.0 and 4.7.0 were not visible on the changelog page.
- The DCGM-docs inconsistency over field 203 is unresolved.

## 4. Published critiques (2025–2026) of power- or utilization-based waste and efficiency metrics

### Takeaway
2025–2026 work converges on three points:
- Kernel-time "GPU utilization" overstates work.
- TDP or power limit is a poor proxy for real draw in serving.
- Power and utilization decouple from useful work in memory-bound decode and in idle-with-context states.

No source validates a fixed share-of-TDP power threshold as a usage or waste measure.

### Cited Findings
- Modal, "I paid for the whole GPU…" (Charles Frye, 24 Feb 2025) — secondary, [Modal blog](https://modal.com/blog/gpu-utilization-guide):
  - nvidia-smi utilization "does not care whether the code we're running on the GPU is exercising the hardware's actual capacity".
  - It recommends allocation utilization, MFU and `DCGM_FI_PROF_DRAM_ACTIVE`.
  - It uses power only to catch deadlocks.
- ETH Zürich / U. Toronto, "Measuring GPU utilization one level deeper" (v2 12 Feb 2025) — preprint, [arXiv 2501.16909](https://arxiv.org/html/2501.16909v2):
  - nvidia-smi utilization "depicts the percentage of time a kernel is active". Schedulers "might falsely consider a GPU fully utilized even if only a single SM is occupied".
  - It cites under 10% compute utilization for Llama3-8B decoding on A100.
- KTH, "Dissecting GPU Utilization for LLM Inference on Nvidia Hopper" (Sept 2026) — preprint (also in earlier notes), [arXiv 2609.12923](https://arxiv.org/abs/2609.12923):
  - A single SM-utilization figure "can make an LLM inference workload look compute-saturated while hiding how much useful work is being done… most severe during decode".
  - Its advice: "operators should report multiple denominators".
- Execution-idle paper (6 Apr 2026): "Overall cluster utilization should not be used as a proxy metric for power draw". GPU power stays elevated when a loaded program is idle — preprint, [arXiv 2604.04745](https://arxiv.org/html/2604.04745).
- Watt Counts (10 Apr 2026): TDP "is a poor proxy in server scenarios" — preprint, [arXiv 2604.09048](https://arxiv.org/html/2604.09048v1). WattGPU (2 Jul 2026): a TDP-based power estimate is off by a median 190% in server scenarios — preprint, [arXiv 2607.02391](https://arxiv.org/html/2607.02391).
- Illusion of Power Capping (v2 29 Oct 2026): "The configured power limit misrepresents what the GPU does". Decode draws "less than half of the GPU's 700 W rating" — preprint, [arXiv 2605.11999](https://arxiv.org/html/2605.11999).
- Model Parking Tax (v2 30 Nov 2026): idle power depends "not on the resident model but on whether a CUDA context exists" — preprint, [arXiv 2605.23918](https://arxiv.org/abs/2605.23918v2).
- "Where Do the Joules Go?" (30 Jan 2026): static power is drawn "regardless of how well the GPU is utilized" — preprint, [arXiv 2601.22076](https://arxiv.org/html/2601.22076v2).
- Enskat & Wiesner, "Evaluating MFU as a Proxy for GPU Power…" (Aug 2026; LLM *training*) appears to question utilization metrics as power-model inputs — preprint, [arXiv 2608.03880](https://arxiv.org/pdf/2608.03880). Its content was seen only via a search summary; the PDF text could not be extracted, so it is not relied on.

### Inferences
- The literature critiques both directions:
  - utilization % overstates work, because a memory-stalled or single-SM kernel counts as busy;
  - power understates light-but-real decode on some GPUs and overstates idle on others, because of context boost and high static floors.
- Neither is a measure of *served demand*. The engine's own counters (requests, tokens, running and waiting sequences) are.

### Gaps
- No 2025–2026 paper was found that tests a share-of-TDP power threshold specifically as an idle or waste classifier against ground-truth traffic.
- No cloud provider (AWS, GCP, Azure) documentation using power for idle detection was found in this pass.

## 5. Bottom line: does "< 25% of rated power over 24 h" flag a barely used model on each GPU type?

### Takeaway
No GPU type gives a consistent answer:
- **L40S** (and A100 PCIe): the rule **can never fire** while a model is loaded.
- **B200**: it fires only if the GPU is idle almost all day, and may never fire in production.
- **H100 SXM**: it fires on idle replicas, but its line means roughly "busy less than 15–30% of the day", not "barely used".
- **H200**: it **can fire on a GPU that decodes continuously** at small batch, and it fires at low-load serving on H200 NVL.
- **B300**: no measured data, so the behaviour is unknown.

The evidence supports dropping power as a *reason* and keeping it as *evidence*, specifically "dynamic power above a learned loaded-idle floor, normalised by the enforced limit".

### Cited Findings
All numbers below are cited in Sections 1–3:
- Loaded idle: H100 121.7–145.5 W, B200 233.6 W, L40S 102.7–110 W — [arXiv 2605.23918](https://arxiv.org/html/2605.23918); [arXiv 2604.04745](https://arxiv.org/html/2604.04745).
- H200 SXM decode 147–292 W, and 150–215 W at batch 1 — [arXiv 2605.11999](https://arxiv.org/html/2605.11999).
- Low and high load serving means for L40S, H100 NVL and H200 NVL — [arXiv 2604.09048](https://arxiv.org/html/2604.09048v1).
- H100 batch-1 decode ~300 W, batch-128 ~600 W — [arXiv 2603.17280](https://arxiv.org/html/2603.17280v1).
- B300 limit 1,100 W (HGX, secondary) or up to 1,400 W (GB300, NVIDIA) — [InferenceX](https://inferencex.semianalysis.com/chips/b300); [NVIDIA blog](https://developer.nvidia.com/blog/inside-nvidia-blackwell-ultra-the-chip-powering-the-ai-factory-era).
- H200 SXM 700 W and NVL 600 W, both configurable — [NVIDIA H200](https://www.nvidia.com/en-us/data-center/h200/).

### Inferences
All entries in this table are inferred: my arithmetic from the cited figures, with the mixing formula P̄ = d·P_active + (1−d)·P_floor.

| GPU (limit) | 25% line | Floor with model loaded, 0 requests | Light real traffic | Verdict of the 25% test |
|---|---|---|---|---|
| **L40S** (350 W) | 87.5 W | 103–110 W (29–31%) | 114–124 W at low load (32–35%) | **Never fires** with a model loaded (false negative for every idle or barely used L40S). With the 300 W limit some sources use, the line is 75 W: even worse. |
| **B200** (1,000 W) | 250 W | 233.6 W (23%), one preprint | No measurement; 430 W at batch 1 is only a projection | Fires only if the GPU is busy less than ~5–8% of the day (d > 16.4 / (P_active − 233.6), for P_active 430–600 W). A production floor ~20 W higher, as seen on H100, would mean **never fires**. |
| **B300** (1,100 W HGX; up to 1,400 W GB300) | 275 W / 350 W | **Unmeasured** | **Unmeasured** | Unknown. If B300's floor resembles B200's (~230 W), the test would fire on idle. Light decode draws a smaller share of a larger limit, so it would also flag GPUs serving real light traffic (likely false positives). Extrapolation only. |
| **H100 SXM** (700 W) | 175 W | 122–146 W (17–21%) | ~300 W for one stream (43%) | Fires on a fully idle replica. Passes any GPU busy more than ~14–29% of the day (d ≈ 50/175 at 300 W active, ≈ 50/355 at 480 W). One stream decoded 24/7 passes easily. |
| **H100 NVL** (400 W per papers; NVIDIA range 350–400 W) | 100 W (87.5 W at 350 W) | Idle 59 W (bare or loaded not stated) | 91–102 W mean at low load | Borderline. Low-load serving sits on the line, so the verdict flips with model size and with the configured limit. |
| **H200 SXM** (700 W) | 175 W (150 W if capped to 600 W) | **Unmeasured** | Continuous batch-1 decode 150–215 W (21–31%) | **Can fire on a GPU decoding continuously all day** (false positive). Whether it fires on true idle depends on an unmeasured floor. |
| **H200 NVL** (600 W) | 150 W | **Unmeasured** | 120–132 W mean at low load (20–22%) | Fires on low but real serving traffic; may also fire on idle. It cannot tell the two apart. |

General points:
- The test's answer depends on **GPU model, power limit setting, driver flags and the model being served** more than on traffic. The same single-stream workload passes on H100 and fails on H200. A `CUDA_DISABLE_PERF_BOOST` or Max-Q profile change shifts results without any change in use.
- The 24 h mean hides shape. A replica saturated for 3 hours and idle for 21 can average the same as one trickling all day. Serving spends ~61% of in-execution time idle even under real traces.
- Defensible roles for power:
  1. **Evidence of presence/idle**: dynamic power (P̄ − P_loaded_idle_floor) / (P_enforced_limit − P_floor), with P̄ from `increase()` of the energy counter and the floor learned per GPU while a model is resident and `GR_ENGINE_UTIL_RATIO` ≈ 0.
  2. **An energy view.**

  Use-or-waste verdicts should come from served-demand counters (requests, tokens, concurrency against measured capacity). Those are covered in the earlier report.
- For the energy view, read the **enforced** limit (field 164), not the requested limit (160). Treat a missing power series, for example after the dcgm-exporter 4.9 rename, as UNKNOWN rather than "in use".

### Gaps
- No public loaded-idle measurement for H200 (SXM or NVL) or B300. No measured power-vs-load curve for B200 or B300. The H200 and B300 rows rest on decode-only data or extrapolation.
- All loaded-idle figures come from 2026 preprints. Only Splitwise (ISCA 2024) and vendor documentation are peer-reviewed or official. A one-day measurement on the tool owner's own fleet would settle the floors per GPU type and driver:
  - per GPU, `DCGM_FI_DEV_BOARD_POWER_WATTS` while `GR_ENGINE_UTIL_RATIO` ≈ 0 with a vLLM pod resident;
  - the enforced limit, field 164.

  This would be lab or production evidence; nothing published substitutes for it.
- Whether the tool's 24 h average uses the requested limit (field 160 / old `POWER_MGMT_LIMIT`) or the enforced one, and whether sites cap H200/B200/B300 below datasheet TDP, is unverified for the tool owner's fleet.
