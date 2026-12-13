# Settings move the power line; nobody else judges by power

Part of [the barely used rule review](README.md), 2026-12-13. Evidence labels are explained there.

Configuration moves both the floor and the line without any change in use:

- **Driver flag:** setting `CUDA_DISABLE_PERF_BOOST` removes about 95–100% of the CUDA context's overhead ([Model Parking Tax, 2026-11-30](https://arxiv.org/abs/2605.23918v2), *preprint*).
- **Clock pinning:** pinning the SM clock cut L40S execution-idle draw from 105 W to 61 W ([arXiv 2604.04745](https://arxiv.org/html/2604.04745), *preprint*).
- **Power profiles:** NVIDIA's Max-Q and Max-P profiles, released with B200, save up to 15% of energy while keeping performance above 97% ([NVIDIA blog, 2025-12-04](https://developer.nvidia.com/blog/optimize-data-center-efficiency-for-ai-and-hpc-workloads-with-power-profiles/), *published*).
- **Configurable limits:** NVIDIA sells the H200 at "Up to 700W (configurable)" ([NVIDIA H200 page, undated](https://www.nvidia.com/en-us/data-center/h200/), *published*). A site that caps an H200 at 600 W lowers the line from 175 W to 150 W while the idle floor stays where it was *(inferred)*.

Four details of the tool make this worse:

- **Requested, not enforced, limit.** The tool takes the rating from `DCGM_FI_DEV_POWER_MGMT_LIMIT` when it is exported ([ADR-0009](../../adr/0009-five-teams-and-manager-dashboards.md), *tool*). DCGM 4.6 maps that name to the *requested* limit (field 160). The *enforced* limit is field 164, the "Effective power limit that the driver enforces after taking into account all limiters" ([DCGM changelog](https://docs.nvidia.com/datacenter/dcgm/latest/release-notes/changelog.html) and [field IDs](https://docs.nvidia.com/datacenter/dcgm/latest/dcgm-api/dcgm-api-field-ids.html), undated, read 2026-12-13, *published*).
- **Old metric names.** dcgm-exporter 4.9.0 (2026-11-06) moved its default fields, power among them, to their DCGM 4.7 names ([release 4.9.0](https://github.com/NVIDIA/dcgm-exporter/releases/tag/4.9.0), *published*). [src/ttv/sources/thanos.py](../../../src/ttv/sources/thanos.py) still hard-codes `DCGM_FI_DEV_POWER_USAGE` (*tool*).
- **Missing power passes.** When power is missing, `_serving` in [src/ttv/gpu_rows.py](../../../src/ttv/gpu_rows.py) returns `SERVING_IN_USE` with no power flag (*tool*), so an exporter upgrade would switch the test off silently.
- **The daily mean hides shape.** [ADR-0013](../../adr/0013-work-hours.md) already concedes that a model busy by day and idle at night "can read 'Barely used' and show more than 25%" in work hours (*tool*).

No one else uses power for this judgement:

- **NVIDIA's own fleet:** its idle programme used `DCGM_FI_DEV_GPU_UTIL` "as the primary indicator" with a one-hour window, and cut waste "from roughly 5.5 % to about 1%" without using power ([NVIDIA blog, 2025-11-25](https://developer.nvidia.com/blog/making-gpu-clusters-more-efficient-with-nvidia-data-center-monitoring/), *published*).
- **NVIDIA Fleet Intelligence:** it alerts on low *utilization* and tracks power to "stay within data center budgets" ([NVIDIA blog, 2026-05-11](https://developer.nvidia.com/blog/introducing-nvidia-fleet-intelligence-for-real-time-gpu-fleet-visibility-and-optimization/), *published*).
- **Dynamo:** its only power feature is a "projected ceiling over the requested per-GPU caps" that holds back scale-ups ([Dynamo power-aware budget, v1.7.1, 2026-12-04](https://github.com/ai-dynamo/dynamo/blob/v1.7.1/examples/power-aware-budget/README.md), *published*).
- **Power-based idle rules:** the only one found, a vendor blog's 50 W "idle power floor" for any GPU pod, cannot fire on a GPU with a model loaded ([Cast.ai blog, date unconfirmed, about July 2026](https://cast.ai/blog/gpu-cost-monitoring-kubernetes/), *secondary*; the conclusion is *inferred* from the floors above).
- **Validation:** no paper or tool was found that tests a share-of-rated-power threshold as an idle or under-use test against real traffic.

GPU utilization is no better a replacement. A KTH profiling study of Hopper warns that a single SM-utilization figure "can make an LLM inference workload look compute-saturated while hiding how much useful work is being done… most severe during decode" ([arXiv 2609.12923, September 2026](https://arxiv.org/abs/2609.12923), *preprint*). The engine's own counters are the only direct measure of served demand: requests, tokens, and running and waiting sequences. Power keeps two honest jobs. It can confirm that a card no pod holds is drawing working power (row 22b), and it feeds the energy view.
