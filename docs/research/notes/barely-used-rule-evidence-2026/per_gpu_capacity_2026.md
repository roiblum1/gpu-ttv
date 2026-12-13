# Per-GPU LLM serving capacity, 2025–2026, against "1 request per GPU per hour"

Research date: 2026-12-13. Labels: **published** (MLPerf results, official docs, vendor engineering blogs that publish their own measured numbers), **secondary** (press, or a figure seen only in a search-result summary and not opened), **inferred** (my arithmetic or reasoning). Older-than-2025 sources are marked **(pre-2025)**.

Conversion used throughout (inferred): `requests/s per GPU = output tokens/s per GPU ÷ mean output tokens per request`; `requests per GPU-hour = requests/s × 3,600`. Since the rule's line is 1 request per GPU-hour, **the requests-per-GPU-hour figure is also how many times the line sits below that capacity.**

Main caveat on the conversion (inferred): MLPerf and vendor tables report "tokens/s". I treat it as **output (generated) tokens/s**. The TensorRT-LLM table states output tokens explicitly. For MLPerf I could not confirm the counting rule in MLCommons text (see Gaps). If MLPerf counted input + output tokens instead, the MLPerf-derived request rates would fall by (in+out)/out: about 11.7× for the Llama 3.1 8B shape (778/73) and 5× for the gpt-oss-120b shape (5,000/1,250). Even then they stay 4–5 orders of magnitude above 1 request per GPU-hour. SemiAnalysis InferenceX explicitly counts **total** tokens (input + output, including cached input), so its numbers are not output-only.

## Q1. Published 2025–2026 per-GPU serving throughput for popular open models

### Takeaway
At an MLPerf latency SLO, one current NVIDIA GPU generates roughly **3,000 (H200, vLLM, gpt-oss-120b) to 22,000 (B300, Llama 3.1 8B) output tokens/s**. Long-output reasoning models (DeepSeek-R1, about 3,880 output tokens per request) do **5,000–8,000 tokens/s per Blackwell GPU** and about **560 per H200** (unverified Hopper figure). TensorRT-LLM's December 2026 max-throughput tables put H100 at 2,209 (Llama 3.3 70B FP8) to 11,557 (gpt-oss-20b) output tokens/s per GPU at 1k/1k. B200 FP4 is 3–5.5× higher.

### Cited Findings

**A. MLPerf Inference, latency-bounded (Server and Interactive scenarios), published.** Per-GPU = system total ÷ GPU count. NVIDIA notes that per-chip throughput "is not a primary metric of MLPerf Inference v5.1 or v6.0" and is "derived by dividing total throughput by the number of reported chips" ([NVIDIA, 2026-04-01](https://developer.nvidia.com/blog/nvidia-extreme-co-design-delivers-new-mlperf-inference-records/)).

Request shapes and SLOs:
- **Llama 3.1 8B:** CNN-DailyMail, mean **778 input / 73 output** tokens. Server TTFT 2 s / TPOT 100 ms; Interactive 0.5 s / 30 ms ([Red Hat v5.1](https://www.redhat.com/en/blog/efficient-and-reproducible-llm-inference-red-hat-mlperf-inference-v51-results); [NVIDIA v6.1 table](https://developer.nvidia.com/deep-learning-performance-training-inference/ai-inference)) *(published)*.
- **gpt-oss-120b** (new in v6.0): PubMed summarisation performance set, mean **5,000 input / 1,250 output** tokens, max output 10,240. Server p99 TTFT ≤ 3.0 s / TPOT ≤ 80 ms; Interactive ≤ 2.0 s / ≤ 15 ms ([MLCommons, 2026-03-24](http://mlcommons.org/2026/03/mlperf-inference-gpt-oss/)) *(published)*. **Conflict:** NVIDIA's v6.1 table lists the gpt-oss Interactive limit as 2000 ms / **20 ms** ([NVIDIA](https://developer.nvidia.com/deep-learning-performance-training-inference/ai-inference)).
- **DeepSeek-R1** (new in v5.1): mean output **≈3,880 tokens**, max 20K ([HPCwire, 2025-09-10](https://hpcwire.com/2025/09/10/mlperf-inference-v5-1-results-land-with-new-benchmarks-and-record-participation)) *(secondary)*. Server TTFT 2 s / TPOT 80 ms; Interactive 1.5 s / 15 ms ([MLCommons](http://mlcommons.org/2026/03/mlperf-inference-gpt-oss/)) *(published)*. Mean input length not found.
- **Llama 2 70B:** OpenOrca, 24,576 samples, inputs and outputs each capped at 1,024 tokens. Mean output ≈**295 tokens**, from a Red Hat v4.1 write-up ([Red Hat](https://www.redhat.com/en/blog/achieve-better-large-language-model-inference-fewer-gpus)) *(secondary, pre-2025)*. Server 2 s / 200 ms ([NVIDIA](https://developer.nvidia.com/deep-learning-performance-training-inference/ai-inference)).

| Model / scenario (SLO) | GPU (system, submitter) | Round, date | Software | Precision | Total tok/s | **Output tok/s per GPU** | req/s per GPU *(inferred)* | **Requests per GPU-hour** *(inferred)* | Source |
|---|---|---|---|---|---|---|---|---|---|
| Llama 3.1 8B Server (2 s/100 ms) | 1× H100 SXM 80GB (Red Hat) | v5.1, Sep 2025 (blog 2025-10-31) | vLLM 0.10.0, RHEL 9.6 | FP8 | 5,103.99 | 5,104 | 69.9 | **251,700** | [Red Hat](https://www.redhat.com/en/blog/efficient-and-reproducible-llm-inference-red-hat-mlperf-inference-v51-results) |
| Llama 3.1 8B Server | 1× L40S 48GB (Red Hat) | v5.1 | vLLM 0.10.0 | FP8 | 1,207.14 | 1,207 | 16.5 | **59,500** | same |
| Llama 3.1 8B Server | NVIDIA record (Blackwell Ultra; system not named per row) | v5.1, 2025-09-09 | TensorRT-LLM (version not stated) | NVFP4 | n/a | 16,099 | 220.5 | **793,900** | [NVIDIA v5.1](https://developer.nvidia.com/blog/nvidia-blackwell-ultra-sets-new-inference-records-in-mlperf-debut) |
| Llama 3.1 8B Interactive (0.5 s/30 ms) | same | v5.1 | same | NVFP4 | n/a | 15,284 | 209.4 | **753,700** | same |
| Llama 3.1 8B Server | 8× B300-SXM-270GB (Cisco UCS C880A M8) | v6.1, Sep 2026 | TensorRT | not stated | 173,950 | 21,744 | 297.9 | **1,072,000** | [NVIDIA perf page](https://developer.nvidia.com/deep-learning-performance-training-inference/ai-inference) |
| Llama 3.1 8B Interactive | same | v6.1 | TensorRT | not stated | 129,168 | 16,146 | 221.2 | **796,000** | same |
| gpt-oss-120b Server (3 s/80 ms) | 8× H200 (Red Hat) | v6.0, 2026-04-01 | OpenShift + llm-d + vLLM (version not stated) | MXFP4 weights (model-native) | 24,103.19 | 3,013 | 2.41 | **8,700** | [Red Hat v6.0](https://www.redhat.com/en/blog/red-hat-ai-tops-mlperf-inference-v60-vllm-qwen3-vl-whisper-and-gpt-oss-120b) |
| gpt-oss-120b Server | 8× B200 (Red Hat) | v6.0 | OpenShift + llm-d + vLLM | MXFP4 | 71,588.13 | 8,949 | 7.16 | **25,800** | same |
| gpt-oss-120b Server | 8× B200-SXM-180GB (CoreWeave) | v6.1 | not stated | not stated | 90,205 | 11,276 | 9.02 | **32,500** | [NVIDIA perf page](https://developer.nvidia.com/deep-learning-performance-training-inference/ai-inference) |
| gpt-oss-120b Server | 16× B300 (Cisco) | v6.1 | not stated | not stated | 214,774 | 13,423 | 10.74 | **38,700** | same |
| gpt-oss-120b Server | 72× GB200 NVL72 (CoreWeave) | v6.1 | not stated | not stated | 901,058 | 12,515 | 10.01 | **36,000** | same |
| gpt-oss-120b Server | 72× GB300 NVL72 (CoreWeave) | v6.1 | not stated | not stated | 1,160,490 | 16,118 | 12.89 | **46,400** | same |
| gpt-oss-120b Interactive (2 s/15–20 ms) | 72× GB300 NVL72 (NVIDIA) | v6.1 | TensorRT | not stated | 669,305 | 9,296 | 7.44 | **26,800** | same |
| DeepSeek-R1 Server (2 s/80 ms) | DGX H200, 8 GPUs | v5.1, 2025-09-09 | TensorRT-LLM | FP8 | n/a | **556** ("not verified by MLCommons") | 0.143 | **516** | [NVIDIA v5.1](https://developer.nvidia.com/blog/nvidia-blackwell-ultra-sets-new-inference-records-in-mlperf-debut) |
| DeepSeek-R1 Server | GB200 NVL72 | v5.1 | TensorRT-LLM / Dynamo | NVFP4, FP8 KV | n/a | 2,327 | 0.600 | **2,160** | same |
| DeepSeek-R1 Server | GB300 NVL72 | v5.1 | TensorRT-LLM / Dynamo | NVFP4, FP8 KV | n/a | 2,907 | 0.749 | **2,700** | same |
| DeepSeek-R1 Server | GB300 NVL72 | v6.0, 2026-04-01 | TensorRT-LLM, Dynamo | not stated | n/a | 8,064 | 2.08 | **7,480** | [NVIDIA v6.0](https://developer.nvidia.com/blog/nvidia-extreme-co-design-delivers-new-mlperf-inference-records/) |
| DeepSeek-R1 Server | 8× B200-SXM-180GB (CoreWeave) | v6.1 | not stated | not stated | 56,121 | 7,015 | 1.81 | **6,500** | [NVIDIA perf page](https://developer.nvidia.com/deep-learning-performance-training-inference/ai-inference) |
| DeepSeek-R1 Server | 16× B300 (Cisco) | v6.1 | not stated | not stated | 88,916 | 5,557 | 1.43 | **5,160** | same |
| DeepSeek-R1 Server | 288× GB300 (4× NVL72, NVIDIA) | v6.1 | TensorRT | not stated | 2,028,030 | 7,042 | 1.82 | **6,530** | same |
| DeepSeek-R1 Interactive (1.5 s/15 ms) | 72× GB300 NVL72 (Azure) | v6.1 | TensorRT | not stated | 260,098 | 3,612 | 0.93 | **3,350** | same |
| Llama 2 70B Server (2 s/200 ms) | 8× H100 | v4.0, Mar 2024 **(pre-2025)** | TensorRT-LLM | FP8 | 21,806 | 2,726 | 9.24 | **33,300** | [Yahoo/Tom's Hardware](https://www.yahoo.com/tech/nvidia-hopper-h200-breaks-mlperf-180543995.html) *(secondary)* |
| Llama 2 70B Server | 8× H200 | v4.0, Mar 2024 **(pre-2025)** | TensorRT-LLM | FP8 | 31,712 | 3,964 | 13.4 | **48,400** | same *(secondary)* |
| Llama 2 70B Server | NVIDIA record (Blackwell) | v5.0/v5.1, 2025 | TensorRT-LLM | NVFP4 | n/a | 12,701 | 43.1 | **155,000** | [NVIDIA v5.1](https://developer.nvidia.com/blog/nvidia-blackwell-ultra-sets-new-inference-records-in-mlperf-debut) |
| Llama 2 70B Server | 8× B200 (CoreWeave) | v6.1 | not stated | not stated | 102,398 | 12,800 | 43.4 | **156,200** | [NVIDIA perf page](https://developer.nvidia.com/deep-learning-performance-training-inference/ai-inference) |
| Llama 2 70B Server | 16× B300 (Cisco) | v6.1 | not stated | not stated | 179,597 | 11,225 | 38.1 | **137,000** | same |
| Llama 3.1 405B Server | GB300 NVL72 | v6.0 | TensorRT-LLM | not stated | n/a | 259 (v5.1: 170) | n/a (shape not found) | n/a | [NVIDIA v6.0](https://developer.nvidia.com/blog/nvidia-extreme-co-design-delivers-new-mlperf-inference-records/) |

Other MLPerf facts:
- MLPerf v6.1 results were retrieved from mlcommons.org on **2026-09-16**. Vera Rubin NVL72 entries are "preview" submissions ([NVIDIA, 2026-09-16](https://blogs.nvidia.com/blog/vera-rubin-nvl72-mlperf-inference)) *(published)*.
- In v6.0, 20 submitters used vLLM, up from 5 in v5.1 ([Red Hat v6.0](https://www.redhat.com/en/blog/red-hat-ai-tops-mlperf-inference-v60-vllm-qwen3-vl-whisper-and-gpt-oss-120b)). In v6.1, 22 of 32 datacenter submitters did ([Red Hat v6.1, search summary](https://www.redhat.com/en/blog/red-hat-delivers-peak-performance-kubernetes-cpus-mlperf-inference-v61)) *(secondary)*.
- Red Hat's v6.0 H200 entries are labelled "unique and non-comparable": they were the only H200 submissions for those models ([Red Hat v6.0](https://www.redhat.com/en/blog/red-hat-ai-tops-mlperf-inference-v60-vllm-qwen3-vl-whisper-and-gpt-oss-120b)) *(published)*.
- Qwen3-VL-235B-A22B (multimodal) is reported in samples/s, not tokens/s. Examples: 8× B200 Server 67.86 samples/s with vLLM (≈8.5 per GPU ≈ 30,500 per GPU-hour, inferred); 8× H200 Server 11.05 samples/s (≈1.38 per GPU ≈ 5,000 per GPU-hour, inferred). Server latency limit 12 s ([Red Hat v6.0](https://www.redhat.com/en/blog/red-hat-ai-tops-mlperf-inference-v60-vllm-qwen3-vl-whisper-and-gpt-oss-120b); [NVIDIA perf page](https://developer.nvidia.com/deep-learning-performance-training-inference/ai-inference)) *(published)*.

**B. TensorRT-LLM performance overview: max throughput, not latency-bounded, published.** Page "Last updated on December 12, 2026", commit `4b604a2`. Tool: `trtllm-bench throughput`, PyTorch backend, "an offline maximum throughput scenario", synthetic fixed ISL/OSL. Metric: "output tokens per second per GPU". The page warns the numbers are a reference point, not peak ([TensorRT-LLM perf overview](https://nvidia.github.io/TensorRT-LLM/latest/developer-guide/perf-overview.html)). These are **upper bounds**: an SLO-bound capacity is lower.

| Model, ISL/OSL | H100 (FP8) | H200 (FP8) | B200 (FP4) | GB200 (FP4) | Requests per GPU-hour, H100 → B200 *(inferred)* |
|---|---|---|---|---|---|
| Llama 3.3 70B, 1000/1000 | 2,209 (TP2) | 2,587 (TP2) | 6,920 (TP1) | 7,769 | 7,950 → 24,900 |
| Llama 3.3 70B, 8192/1024 | 398 | 537 | 1,362 | 1,491 | 1,400 → 4,790 |
| gpt-oss-120b, 1000/1000 | 4,685 (DEP4) | 6,868 (TP1) | 25,943 (DEP2) | 27,198 | 16,900 → 93,400 |
| gpt-oss-120b, 8192/1024 | 1,169 | 1,828 | 6,111 | 6,835 | 4,110 → 21,500 |
| gpt-oss-120b, 32768/1024 | 333 | 519 | 1,392 | 1,645 | 1,170 → 4,890 |
| gpt-oss-120b, 1024/32768 | 1,177 | — | 6,279 | 5,556 | **129 → 690** |
| gpt-oss-20b, 1000/1000 | 11,557 (TP1) | 13,858 | 53,812 | 55,823 | 41,600 → 193,700 |
| Qwen3-235B-A22B, 1000/1000 | 1,932 (DEP8) | 3,288 (DEP4) | 5,764 (DEP4) | 6,172 | 6,960 → 20,800 |
| Qwen3-30B-A3B, 1000/1000 | — | — | 26,971 | 22,856 | B200: 97,100 |
| Llama 4 Maverick, 1000/1000 | — | 4,146 (DEP8) | 11,337 (DEP4) | 11,828 | H200 14,900 → B200 40,800 |
| DeepSeek-R1-0528, 1000/1000 | — | 1,627 (DEP8) | 6,463 (DEP4) | 6,939 | H200 5,860 → B200 23,300 |
| DeepSeek-R1-0528, 1024/8192 | — | 1,218 | 3,862 | 4,379 | H200 **535** → B200 1,700 |
| DeepSeek-R1-0528, 1024/32768 | — | 438 | 1,451 | 1,465 | H200 **48** → B200 **159** |
| Llama 3.3 70B, 1000/1000, RTX PRO 6000 Blackwell (1 GPU, FP4) | 1,724 | | | | 6,200 |

B300/GB300, Llama 3.1 8B and L40S are not on this page.

**C. SemiAnalysis InferenceMAX / InferenceX: throughput at an interactivity target.**
- InferenceMAX v1 (October 2025) as reported by NVIDIA:
  - **Llama 3.3 70B 1K/1K on B200**, FP8/NVFP4: "10,000 tokens/sec per GPU at 50 TPS/user", "more than 4x" H200.
  - **gpt-oss-120b 1K/1K on B200**, TensorRT-LLM, MXFP4: max 60,000 tok/s/GPU; max interactivity 1,000 tok/s/user.
  - **DeepSeek-R1 8K/1K on GB200 NVL72**, Dynamo + TensorRT-LLM: about 10,000 tok/s/GPU at 50 tok/s/user.
  - No H100 data.
  - ([NVIDIA, 2025-10-13](https://developer.nvidia.com/blog/nvidia-blackwell-leads-on-new-semianalysis-inferencemax-benchmarks)) *(published, vendor)*
- InferenceX v2 (renamed from InferenceMAX), **2026-02-16**:
  - Interactivity = 1/TPOT. Throughput = **total** tokens/s across users. Disaggregated configs are normalised by **decode GPUs**.
  - Random data with prefix caching disabled, so real-world performance is "at least" this good. Continuous benchmark on about 1,000 GPUs.
  - Per-GPU values appear only in charts. The text gives ratios (Q3) ([SemiAnalysis](https://newsletter.semianalysis.com/p/inferencex-v2-nvidia-blackwell-vs)) *(published, analyst)*.
- A search-result summary of the same post: raising interactivity from about 25 to 260 tok/s/user cut per-GPU throughput from about **5,900 to 200** tok/s/GPU in one configuration (shown in that post) *(secondary; chart value, not opened)*.
- InferenceX GLM-5.3 study (2026-09-28): about **13,950 total tok/s per GB300** and **11,873 per GB200** (Dynamo-SGLang) at 150 tok/s/user p90 on agentic traces with contexts up to 1M tokens. "Total" includes cached input ([InferenceX articles](https://inferencex.semianalysis.com/llms-full.txt)) *(published, analyst)*.
- NVIDIA's performance-page FAQ: "Tokens per second per GPU" of **90 (HGX H200)** vs **6,000 (GB300 NVL72)**, citing SemiAnalysis InferenceX "as of April 2026". Model and interactivity are not stated on the page ([NVIDIA](https://developer.nvidia.com/deep-learning-performance-training-inference/ai-inference)) *(published, vendor; conditions missing, so use with care)*.

**D. vLLM / llm-d / SGLang production-style numbers (mostly disaggregated, per decode GPU).**
- vLLM, **2025-12-17**: DeepSeek on **H200**, wide-EP, multi-node CoreWeave cluster: "a sustained throughput of 2.2k tokens/s per H200 GPU", up from "~1.5k tokens/s per GPU". Model variant, ISL/OSL, latency and vLLM version are not stated ([vLLM blog](https://vllm.ai/blog/2025-12-17-large-scale-serving)) *(published)*.
- llm-d wide-EP guide, DeepSeek-R1-0528, P/D + wide-EP on LeaderWorkerSets: about 1,350 output tok/s per decode GPU at concurrency 2048, peaking near 1,600; about 2,000 at about 200 requests per decode rank. llm-d README: "~3.1k tok/s per B200 decode GPU" for v0.5 (February 2026) ([llm-d wide-EP guide](https://llm-d.ai/docs/dev/guides/wide-ep-lws)) *(secondary: search summary, page not opened; GPU type for the guide numbers not confirmed)*.
- SGLang, **2025-05-05**: DeepSeek on 96× H100 (12 nodes), P/D + large-scale EP. Per node: 52.3k input tok/s (prefill) and 22.3k output tok/s (decode) for 2,000-token inputs, i.e. about 2,790 output tok/s per decode H100 (inferred) ([LMSYS](https://lmsys.org/blog/2025-05-05-large-scale-ep/)). SGLang GB200 NVL72 (2025-06-16): 7,583 decode tok/s per GPU, "2.7x" H100 per GPU, 2,000-token inputs ([LMSYS](https://lmsys.org/blog/2025-06-16-gb200-part-1)) *(secondary: search summary)*.
- vLLM + NVIDIA, **2026-02-01**: gpt-oss-120b on B200/GB200 (MXFP4 weights, FP8 KV cache). Since the October 2025 InferenceMAX launch: "+38% at max-throughput, +13% at min-latency"; about 10% from async scheduling on H200/B200/GB200. No absolute numbers in the text ([vLLM blog](https://vllm.ai/blog/2026-02-01-gpt-oss-optimizations)) *(published)*.
- NVIDIA Dynamo gpt-oss-120b recipe (v1.4.x): vLLM aggregated on B200 at concurrency 512 on an agentic trace gives 2,896 tok/s/GPU at 58 tok/s/user, average TTFT 4.4 s. The page says it is "for relative comparison only" ([Dynamo recipe](https://docs.nvidia.com/dynamo/v1.4.2/recipes/gpt-oss-120b.md)) *(secondary: search summary)*.

### Inferences
- Consensus order of magnitude for **one current GPU at a conversational SLO**:
  - Small dense model (8B): about 5,000 output tok/s on H100 with vLLM, up to about 22,000 on B300 with TensorRT-LLM.
  - 70B dense: about 2,700 per H100 (2024 TensorRT-LLM); about 11,000–13,000 per B200/B300.
  - Mid MoE (gpt-oss-120b, Qwen3-235B): about 3,000 per H200 with vLLM; 9,000–16,000 per B200/B300/GB300.
  - Frontier reasoning MoE (DeepSeek-R1): about 560 per H200; 5,000–8,000 per Blackwell.
- Per-GPU MLPerf numbers vary by submitter and system size as much as by GPU: Cisco 16× B300 DeepSeek-R1 Server (5,557) sits below CoreWeave 8× B200 (7,015). Treat cross-submitter per-GPU rows as ±30% noise, not as a GPU ranking.
- Several MLPerf v6.1 rows give no software or precision. Blackwell submissions from NVIDIA use NVFP4 ([NVIDIA v5.1](https://developer.nvidia.com/blog/nvidia-blackwell-ultra-sets-new-inference-records-in-mlperf-debut)). A fleet serving BF16 or FP8 on vLLM should expect lower numbers than the Blackwell MLPerf rows.

### Gaps
- No MLPerf 2025–2026 H100 rows for 70B or MoE models: NVIDIA's results pages list only Blackwell and Rubin. H100 data at an SLO is limited to Red Hat's Llama 3.1 8B v5.1 entry. H100 MoE figures come only from TensorRT-LLM's max-throughput table.
- No 2025–2026 L40S LLM number beyond Red Hat v5.1 (Llama 3.1 8B). Red Hat's v6.0 L40S entry was Whisper only.
- Mean input length of the DeepSeek-R1 MLPerf dataset was not found. Its 3,880-token mean output is from trade press (HPCwire), not MLCommons text. The Llama 2 70B mean output (295) is from a pre-2025 Red Hat post.
- InferenceX per-GPU chart values (H100/H200/B200/B300 curves) were not extractable from the text. The live dashboard was not read.
- llm-d guide numbers (GPU type, ISL/OSL, latency) were seen only in a search summary.

## Q2. Converted to requests per GPU-hour: how far below is "1 request per GPU per hour"?

### Takeaway
On 2025–2026 hardware and software, one GPU at a published latency SLO serves **about 500 to over 1,000,000 requests per hour**, depending almost entirely on output length. "1 request per GPU per hour" is therefore **500× (H200, DeepSeek-R1, MLPerf v5.1) to about 1,000,000× (B300, Llama 3.1 8B)** below capacity. For the mid-size MoE most fleets now serve (gpt-oss-120b, 5,000/1,250 shape), it is **8,700× (H200, vLLM) to 46,000× (GB300)** below. The only regime where the line comes near capacity is very long reasoning output: at 32K output tokens, DeepSeek-R1 max throughput is **48 requests/GPU-hour on H200 and 159 on B200**, so 1 request/hour is then just 1–2% of capacity.

### Cited Findings
Inputs are the sourced token rates and request shapes in Q1. All arithmetic is **inferred**: `req/GPU-h = (tok/s/GPU ÷ mean output tokens) × 3,600`; gap = req/GPU-h ÷ 1.

| Case (hardware, software, shape, SLO) | Output tok/s/GPU | Arithmetic | Requests per GPU-hour = how many × above 1/h |
|---|---|---|---|
| H100, vLLM 0.10.0, Llama 3.1 8B FP8, 778/73, 2 s/100 ms ([Red Hat](https://www.redhat.com/en/blog/efficient-and-reproducible-llm-inference-red-hat-mlperf-inference-v51-results)) | 5,104 | 5,104/73 = 69.9 req/s × 3,600 | **≈251,700×** |
| L40S, same | 1,207 | 1,207/73 = 16.5 × 3,600 | **≈59,500×** |
| B300, TensorRT, Llama 3.1 8B, Server ([NVIDIA](https://developer.nvidia.com/deep-learning-performance-training-inference/ai-inference)) | 21,744 | 21,744/73 = 297.9 × 3,600 | **≈1,072,000×** |
| H200, vLLM + llm-d, gpt-oss-120b, 5,000/1,250, 3 s/80 ms ([Red Hat v6.0](https://www.redhat.com/en/blog/red-hat-ai-tops-mlperf-inference-v60-vllm-qwen3-vl-whisper-and-gpt-oss-120b)) | 3,013 | 3,013/1,250 = 2.41 × 3,600 | **≈8,700×** |
| B200, vLLM + llm-d, gpt-oss-120b, same | 8,949 | 8,949/1,250 = 7.16 × 3,600 | **≈25,800×** |
| B300 (Cisco), gpt-oss-120b, MLPerf v6.1 Server | 13,423 | 10.74 × 3,600 | **≈38,700×** |
| GB300, gpt-oss-120b, Interactive (2 s/15–20 ms) | 9,296 | 7.44 × 3,600 | **≈26,800×** |
| H200 (DGX), DeepSeek-R1, ≈3,880 out, 2 s/80 ms, v5.1, unverified ([NVIDIA](https://developer.nvidia.com/blog/nvidia-blackwell-ultra-sets-new-inference-records-in-mlperf-debut)) | 556 | 556/3,880 = 0.143 × 3,600 | **≈516×** |
| B200 (CoreWeave), DeepSeek-R1, v6.1 Server | 7,015 | 1.81 × 3,600 | **≈6,500×** |
| GB300, DeepSeek-R1, v6.0 Server | 8,064 | 2.08 × 3,600 | **≈7,480×** |
| GB300, DeepSeek-R1, v6.1 Interactive (1.5 s/15 ms) | 3,612 | 0.93 × 3,600 | **≈3,350×** |
| B200 (CoreWeave), Llama 2 70B, ≈295 out, 2 s/200 ms, v6.1 | 12,800 | 43.4 × 3,600 | **≈156,000×** |
| H100, Llama 3.3 70B FP8, TensorRT-LLM, 1000/1000 max-throughput ([TRT-LLM](https://nvidia.github.io/TensorRT-LLM/latest/developer-guide/perf-overview.html)) | 2,209 | 2.21 × 3,600 | **≈7,950×** (upper bound) |
| H100, gpt-oss-120b FP8, 8192/1024 max-throughput | 1,169 | 1.14 × 3,600 | **≈4,110×** (upper bound) |
| H200, DeepSeek-R1 FP8, 1024/32768 max-throughput | 438 | 438/32,768 = 0.0134 × 3,600 | **≈48×** (upper bound) |
| B200, DeepSeek-R1 FP4, 1024/32768 max-throughput | 1,451 | 0.0443 × 3,600 | **≈159×** (upper bound) |
| Earlier report's anchors, for comparison: DistServe colocated A100 (OSDI 2024, **pre-2025**); Aegaeon "waste" line (SOSP 2025) ([earlier report](../../llm-serving-underuse-formula.md); [DistServe](https://arxiv.org/html/2401.09670); [Aegaeon](https://ennanzhai.github.io/pub/sosp25-aegaeon.pdf)) | — | 1.6 req/s × 3,600; 0.2 req/s × 3,600 | 5,760×; 720× |

### Inferences
- Measured in requests, the 2026 scale is not one number; it spans **3.5 orders of magnitude** across models, set mainly by output length. 1 request per GPU-hour is below **every** published SLO-bound capacity found, by at least about 500× (Hopper, reasoning model). For typical chat or summary shapes on Blackwell it is below by 10⁴–10⁶×.
- Against the earlier anchors, the world has moved but not uniformly:
  - For mid-size MoE on B200, current capacity (26,000–33,000 requests/GPU-hour) is about **5×** DistServe's A100 figure and about **40×** Aegaeon's waste line.
  - For an 8B model on B300, capacity is about **190×** DistServe's figure.
  - For DeepSeek-R1-class reasoning on Hopper, capacity (about 500 requests/GPU-hour) is **below** Aegaeon's 720 waste line. Requests are a misleading unit for reasoning models.
- In token terms, the line is tiny everywhere. At 1 request/hour with the gpt-oss-120b shape (1,250 output tokens), a GPU emits 1,250 tokens/hour ≈ **0.35 output tok/s**: about **0.01% of an H200** (3,013 tok/s) and **0.003% of a B300** (13,423 tok/s). With the 8B shape (73 tokens) it is 0.02 tok/s, about **0.0004% of an H100**. A token-based utilisation (generated plus prefill tokens vs a capacity at the SLO) is a more honest scale than requests.
- Reasoning and long-output models are the one case where "1 request/hour" is not absurdly low: with 8K–32K outputs, max throughput is 48–1,700 requests/GPU-hour. A fixed requests line treats a 32K-token reasoning job and a 73-token summary as equal work, which differs by about 450× in decode tokens.

### Gaps
- The MLPerf token-counting rule (output-only vs input + output) was not confirmed in MLCommons or LoadGen text. If it were input + output, MLPerf request rates drop by 5× (gpt-oss) to 11.7× (Llama 3.1 8B); the conclusion (≥ 10³× above 1/h except reasoning on Hopper) holds either way.
- Mean request shapes are dataset means. Real fleet traffic (agentic, RAG with long prompts and prefix caching) can differ several-fold. InferenceX's agentic traces count cached input as throughput, which inflates "total tokens" relative to compute.

## Q3. Growth: H100 → B200/B300, and 2024 → 2026 software

### Takeaway
At equal software (TensorRT-LLM, December 2026 tables), B200 FP4 delivers **3.0–5.5× the output tokens/s per GPU of H100 FP8** at max throughput, and H200 is **1.2–1.5× H100**. At tight interactivity targets the gap widens sharply: InferenceX reports **up to 55× (75 tok/s/user) and 98–100× (116 tok/s/user)** for GB200/GB300 NVL72 vs an H100 disaggregated baseline on DeepSeek-R1. Software alone moved same-hardware results **1.5–2.8× within one MLPerf round (v5.1 → v6.0)** and **up to 5× in two months** for gpt-oss-120b on B200 (including speculative decoding). Mature Hopper paths moved little (H200 Llama 2 70B +4% from v4.0 to v5.0).

### Cited Findings
- **Same-software hardware ratios** (TensorRT-LLM perf overview, Dec 2026, output tok/s/GPU, max throughput), inferred from the published table ([TRT-LLM](https://nvidia.github.io/TensorRT-LLM/latest/developer-guide/perf-overview.html)):

  | Model, shape | B200 vs H100 | H200 vs H100 | B200 vs H200 |
  |---|---|---|---|
  | Llama 3.3 70B 1k/1k | 6,920/2,209 = **3.1×** | 2,587/2,209 = 1.17× | 2.7× |
  | gpt-oss-120b 1k/1k | 25,943/4,685 = **5.5×** | 1.47× | 3.8× |
  | gpt-oss-20b 1k/1k | 53,812/11,557 = **4.7×** | 1.20× | 3.9× |
  | Qwen3-235B 1k/1k | 5,764/1,932 = **3.0×** | 1.70× | 1.75× |
  | DeepSeek-R1 1k/1k | — | — | 6,463/1,627 = **4.0×** |

  Part of each B200 gain is FP4 vs FP8 precision, not the silicon alone.
- **SLO-bound, vLLM, same submitter:** Red Hat MLPerf v6.0 gpt-oss-120b Server: B200 8,949 vs H200 3,013 tok/s/GPU = **3.0×** (inferred from [Red Hat v6.0](https://www.redhat.com/en/blog/red-hat-ai-tops-mlperf-inference-v60-vllm-qwen3-vl-whisper-and-gpt-oss-120b)).
- **DeepSeek-R1 MLPerf Server:**
  - Within v5.1, GB300 NVL72 (2,907) vs DGX H200 (556, unverified) = 5.2×. NVIDIA calls it "about 5x".
  - GB300 v6.0 (8,064) vs H200 v5.1 = **14.5×** (inferred), combining hardware and software.
  - GB300 vs GB200: +45% offline, +25% server.
  - ([NVIDIA v5.1](https://developer.nvidia.com/blog/nvidia-blackwell-ultra-sets-new-inference-records-in-mlperf-debut); [NVIDIA v6.0](https://developer.nvidia.com/blog/nvidia-extreme-co-design-delivers-new-mlperf-inference-records/))
- **InferenceX v2** (2026-02-16), DeepSeek-R1-0528 ([SemiAnalysis](https://newsletter.semianalysis.com/p/inferencex-v2-nvidia-blackwell-vs)) *(published, analyst)*:
  - GB200 NVL72 FP4 and GB300 NVL72 FP4 vs an H100 disaggregated + wide-EP FP8 baseline: "up to 98x" and "up to 100x" at 116 tok/s/user.
  - H100 vs GB200 NVL72: "up to 55x" at 75 tok/s/user.
  - Tokens per dollar vs Hopper: 9.7× at 40 tok/s/user, up to 65× at 116.
  - GB200 vs B200: "slightly less than triple" the tok/s per GPU at 60 tok/s/user.
  - Blackwell Ultra vs Blackwell: up to 1.5× (FP8) and 1.1× (FP4).
- **InferenceMAX v1**, Llama 3.3 70B 1K/1K at 50 tok/s/user: B200 "more than 4x" H200 per GPU. DeepSeek-R1 8K/1K: GB200 NVL72 "up to 15x" H200 ([NVIDIA, 2025-10-13](https://developer.nvidia.com/blog/nvidia-blackwell-leads-on-new-semianalysis-inferencemax-benchmarks)) *(published, vendor)*.
- **Software gains on fixed hardware:**
  - MLPerf v5.1 → v6.0 on GB300 NVL72 (Sep 2025 → Apr 2026): DeepSeek-R1 Server 2,907 → 8,064 (**2.77×**), Offline 1.68×; Llama 3.1 405B Server 1.52×, Offline 1.21× ([NVIDIA v6.0](https://developer.nvidia.com/blog/nvidia-extreme-co-design-delivers-new-mlperf-inference-records/)) *(published)*.
  - MLPerf v6.0 → v6.1: "up to 1.6x" on GB300 NVL72 (Qwen3-VL), credited to lower KV-cache precision, kernel fusion, better kernels and disaggregated serving with vLLM and Dynamo ([NVIDIA, 2026-09-16](https://blogs.nvidia.com/blog/vera-rubin-nvl72-mlperf-inference)) *(published)*.
  - gpt-oss-120b on B200 (TensorRT-LLM): per-GPU throughput at 100 tok/s/user rose "from roughly 6K to 30K" (up to 5×) from Aug 5 to Oct 9, 2025. EAGLE-3 speculation alone took it from 10K to 30K. Cost at 100 tok/s/user fell from $0.11 to $0.02 per million tokens ([NVIDIA](https://developer.nvidia.com/blog/nvidia-blackwell-leads-on-new-semianalysis-inferencemax-benchmarks)) *(published, vendor)*.
  - vLLM gpt-oss on Blackwell: +38% max throughput, +13% min latency from Oct 2025 to Feb 2026 ([vLLM](https://vllm.ai/blog/2026-02-01-gpt-oss-optimizations)). vLLM wide-EP DeepSeek on H200: 1.5k → 2.2k tok/s per GPU (+47%) by Dec 2025 ([vLLM](https://vllm.ai/blog/2025-12-17-large-scale-serving)) *(published)*.
  - InferenceX v2: GB200 Dynamo TRT-LLM about +20% max throughput in a little over a month. B200 SGLang per-GPU throughput doubled at some interactivity levels since October 2025. **H200 TRT single node "essentially unchanged" over about 4 months**, already near peak ([SemiAnalysis](https://newsletter.semianalysis.com/p/inferencex-v2-nvidia-blackwell-vs)) *(published, analyst)*.
  - Mature Hopper path: H200 Llama 2 70B Server 31,712 (v4.0, Mar 2024) → 33,072 (v5.0, 2025) tok/s per 8 GPUs = +4% (inferred). Sources: [secondary press](https://www.yahoo.com/tech/nvidia-hopper-h200-breaks-mlperf-180543995.html) and a search-result summary of NVIDIA's v5.0 post, both via the [earlier notes](../llm-serving-underuse-formula/vllm_metrics_and_calibration.md) *(secondary)*.
- **2024 → 2026, Llama 2 70B MLPerf Server per GPU:** H100 v4.0 (Mar 2024) 2,726 → B200 v6.1 (Sep 2026) 12,800 = **4.7×**, hardware plus software combined (inferred from the sources in Q1).

### Inferences
- For a fleet mixing H100/H200 and B200/B300, one fixed "requests per GPU" line means very different relative usage. At equal traffic, a B200 replica is 3–5× less utilised than an H100 replica (max-throughput tables), and up to tens of times less at high-interactivity SLOs on large MoE models. Any capacity-relative rule needs a per-GPU-type, per-model capacity row.
- Software drift is large on new hardware (Blackwell: +50% to ×2.8 within 6–7 months) and small on mature Hopper paths (+0–5% per round). Capacity rows for Blackwell need re-benchmarking on each engine upgrade. Hopper rows are more stable.

### Gaps
- No same-software, same-SLO H100 vs B300 comparison was found. B300 appears only in MLPerf v6.1 rows (Cisco and other submitters) and InferenceX ratios.
- The InferenceX ratios are "up to" figures at chosen interactivity points, mostly for DeepSeek-R1. The underlying curves were not extracted.

## Q4. Tools to measure your own capacity at a latency SLO (2025–2026), and how goodput is defined now

### Takeaway
The standard practice is to sweep load (concurrency or Poisson request rate) against one replica with the production request shape. Capacity is the highest load at which percentile TTFT and TPOT/ITL still meet the SLO; equivalently, the knee of the throughput-vs-interactivity (Pareto) curve. "Goodput" in current tools is the **rate of requests that meet all specified SLOs**, a lineage from DistServe. MLPerf's stricter variant is the highest Poisson load whose **p99** TTFT and TPOT stay within limits.

### Cited Findings
- **`vllm bench serve`** (docs dated 2026-12-12, "latest developer preview") ([vLLM docs](https://docs.vllm.ai/en/latest/cli/bench/serve.html)) *(published)*:
  - `--goodput` takes SLOs as "KEY:VALUE" pairs in milliseconds; "Allowed request level metric names are "ttft", "tpot", "e2el"", with "For more context on the definition of goodput, refer to DistServe paper".
  - `--request-rate` (Poisson or gamma arrivals; `inf` sends everything at t = 0).
  - `--max-concurrency`.
  - `--burstiness` (1 = Poisson; < 1 burstier).
  - `--ramp-up-strategy linear|exponential` with `--ramp-up-start-rps` and `--ramp-up-end-rps`.
  - `--percentile-metrics` covers ttft, tpot, itl, e2el and client queue time.
  - The earlier notes add `vllm bench sweep serve` / `serve_workload`, whose docs say `--workload-var max_concurrency` "produces more reliable results" ([vLLM sweeps](https://github.com/vllm-project/vllm/blob/main/docs/benchmarking/sweeps.md)) *(published, from earlier notes)*.
- **DistServe goodput** (OSDI 2024, **pre-2025**): the highest request rate a system sustains while 90% of requests meet both the TTFT and TPOT SLOs; goodput per GPU is the cost metric ([DistServe](https://arxiv.org/html/2401.09670)) *(published, from earlier report)*.
- **MLPerf Server / Interactive:**
  - Poisson arrivals, with **p99** TTFT and p99 TPOT limits per model. Examples: DeepSeek-R1 Server "TTFT of 2 seconds; 12.5 TPS/user target (99th percentile)"; Llama 3.1 8B Server 2 s / 10 TPS/user, Interactive 0.5 s / 33 TPS/user ([NVIDIA v5.1](https://developer.nvidia.com/blog/nvidia-blackwell-ultra-sets-new-inference-records-in-mlperf-debut)).
  - The new DeepSeek-R1 Interactive scenario in v6.0 has a "5x faster minimum token rate and 1.3x shorter time to first token than the Server scenario" ([NVIDIA v6.0](https://developer.nvidia.com/blog/nvidia-extreme-co-design-delivers-new-mlperf-inference-records/)) *(published)*.
- **SemiAnalysis InferenceX:**
  - Open source (Apache 2.0), continuous. Reports throughput vs interactivity (1/TPOT) curves rather than a single goodput number.
  - Normalises disaggregated results per decode GPU; uses random data with prefix caching off. Its "AgentX" agentic-trace track reports p90 interactivity and p90 TTFT limits (e.g. "p90 TTFT ≤ 2 s").
  - ([SemiAnalysis v2](https://newsletter.semianalysis.com/p/inferencex-v2-nvidia-blackwell-vs); [InferenceX articles](https://inferencex.semianalysis.com/llms-full.txt)) *(published, analyst)*
- **llm-d-benchmark** (README badge "Version-0.6"; no release date shown) ([GitHub](https://github.com/llm-d/llm-d-benchmark)) *(published)*:
  - One `llmdbenchmark` CLI for "standup, benchmarking, result collection, and teardown".
  - Harnesses: "inference-perf, guidellm, vllm benchmarks, inferencemax, and nop".
  - An `experiment` command runs a full "setup x run treatment matrix" (Design of Experiments).
  - Results come out in each harness's native format plus a "universal Benchmark Report format (v0.1 and v0.2)".
  - It links a "Serving capacity R and pending-aware scaling" doc that I did not open.
- **From the earlier notes** (not re-fetched this round; see [vllm_metrics_and_calibration.md](../llm-serving-underuse-formula/vllm_metrics_and_calibration.md)):
  - **GuideLLM** v0.8.1 (2026-10-08): "SLO-aware Benchmarking and Evaluation Platform", with a `sweep` profile ([GuideLLM](https://github.com/vllm-project/guidellm)).
  - **Kubernetes SIG inference-perf** v0.7.1 (2026-11-28): constant, Poisson and concurrent load, multi-stage runs and goodput constraints ([inference-perf](https://github.com/kubernetes-sigs/inference-perf)).
  - **NVIDIA AIPerf** v0.14.0 (2026-11-20): goodput, DCGM telemetry, and the search recipes `max-concurrency-under-sla` ("largest concurrency at which every configured SLA filter passes", with `--ttft-sla-ms`, `--tpot-sla-ms`, `--e2e-sla-ms`, `--error-rate-sla`), `max-throughput-ttft-sla` and `pareto-sweep` ([AIPerf](https://github.com/ai-dynamo/aiperf/blob/main/docs/sweeping/search-recipes.md)).
  - **GenAI-Perf is deprecated** in favour of AIPerf ([perf_analyzer](https://github.com/triton-inference-server/perf_analyzer)). NIM docs call AIPerf "NVIDIA's recommended benchmarking tool" ([NIM](https://docs.nvidia.com/nim/benchmarking/llm/latest/performance.html)).
- **TensorRT-LLM `trtllm-bench throughput`** measures offline max throughput (all requests queued at once). Its per-GPU tables are not SLO-bound ([TRT-LLM](https://nvidia.github.io/TensorRT-LLM/latest/developer-guide/perf-overview.html)) *(published)*.

### Inferences
- Goodput in current use has three strictness levels:
  1. DistServe and `vllm bench serve --goodput`: a request counts if it meets all SLOs; the system is judged at a stated attainment, DistServe's 90%.
  2. AIPerf and inference-perf: SLA filters on percentiles.
  3. MLPerf: p99 on both TTFT and TPOT, the strictest.
  Capacity numbers from these definitions are not interchangeable. Record the percentile and the attainment target with every capacity row.
- For this fleet, the published rows above are only `documented` priors (MLPerf-tuned, often NVFP4, often TensorRT-LLM). A `lab-tested` row still needs one of the tools above run against the real vLLM/KServe/llm-d deployment, using its own request shape and SLO. That run is a load test, which this project treats as a write.
- Quoting the MLPerf SLO pair, the request shape and the engine version next to any requests/GPU-hour scale prevents a reader from comparing, say, a 73-token-output 8B number with a 3,880-token-output reasoning number.

### Gaps
- GuideLLM, inference-perf and AIPerf docs were not re-opened this round. Version numbers and features are from the earlier notes (Oct–Nov 2026).
- I found no public 2025–2026 source that defines a single industry-standard "goodput" percentile. Each tool picks its own (DistServe 90%, MLPerf p99, InferenceX p90 for AgentX).
- llm-d-benchmark's capacity doc ("Serving capacity R") was not read, so how llm-d defines a replica's capacity is unconfirmed.
