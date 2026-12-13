# A loaded idle GPU already draws 17–29% of its rating

Part of [the under-use formula review](README.md), 2026-12-07. Evidence labels are explained there.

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
