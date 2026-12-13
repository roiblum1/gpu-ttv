# One request per GPU-hour sits 720 times below Alibaba's waste line

Part of [the under-use formula review](README.md), 2026-12-07. Evidence labels are explained there.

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
