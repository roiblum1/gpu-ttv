# Calibrate capacity per model, GPU and request shape

Part of [the under-use formula review](README.md), 2026-12-07. Evidence labels are explained there.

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
