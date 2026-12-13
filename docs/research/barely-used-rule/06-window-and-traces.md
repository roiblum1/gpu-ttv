# The 24-hour window misses the idle hours

Part of [the barely used rule review](README.md), 2026-12-13. Evidence labels are explained there.

The window is as lenient as the rate. Twenty-four hours of silence is **24 times** the one-hour default of Hugging Face, Vertex AI, Fireworks and NVIDIA's own idle definition. It is **288 times** the five minutes of KEDA and Azure Container Apps, and **3 times** the eight-hour maximum Vertex AI allows ([the first page's table](01-traffic-is-the-signal.md)). Every platform default listed would already have released the GPUs of a model that the tool still counts as in use because of one request in the day *(inferred)*. The only longer horizon found is Vertex AI's automatic undeploy after 30 days at zero ([Vertex AI, undated, read 2026-12-13](https://docs.cloud.google.com/vertex-ai/docs/predictions/autoscaling), *published*). That is a dead-model rule, not a usage rule.

Production traces locate the waste where a daily verdict cannot see it. Four studies of real fleets find most deployed models idle most of the time:

| Fleet and study | What it found | Source, date, label |
|---|---|---|
| Alibaba, three-week trace of 87–89 models on more than 300 GPUs | **83% of models are active in fewer than 20% of observed hours**, and "the median active model is idle for 96% of observed hours", which is about one active hour a day | [C2CServe, arXiv 2605.19481v1, 2026-05-19](https://arxiv.org/html/2605.19481v1), *preprint* |
| Novita AI trace | Models are "idle for over 70% of the time on average", counting a model active only if it had a request in the past two minutes | [Prism v3, 2026-06-10](https://arxiv.org/html/2505.04021v3), *preprint*, accepted at OSDI '26 per its arXiv comments |
| Ant Group long-tail services | 47.8% of GPU-time sat idle at a 60-second threshold, and **59% of that idle time lay in gaps longer than an hour**, so about 28% of all GPU-time sat in hour-plus gaps among services that did get traffic | [ModelLess, 2026-11-24](https://arxiv.org/html/2611.32634v1), *preprint*; 28% *inferred* |
| Alibaba Cloud Model Studio | 94.1% of 779 models received 1.35% of 167.6 million requests yet held **17.7% of 30,000 GPUs**, averaging under 0.2 requests/s per GPU, or 720 per GPU-hour | [Aegaeon, SOSP 2025](https://ennanzhai.github.io/pub/sosp25-aegaeon.pdf), *published* |

The traffic is bursty and shifts with the clock. Prism found that day-to-day correlations of each model's request rate "cluster near zero" ([Prism v3](https://arxiv.org/html/2505.04021v3), *preprint*). Microsoft's Office 365 serving shows "clear diurnal periodicity with weekends quiescing" and is planned hour by hour ([SageServe, ACM POMACS, 2025-11-12](https://arxiv.org/html/2502.14617v3), *published*). The research works in short units: two-minute activity in Prism, five-minute rate bins in ServeGen ([ServeGen, NSDI 2026](https://arxiv.org/html/2505.09999v2), *published*), and hourly active hours in C2CServe. **No 2025–2026 study found defines under-use on a 24-hour request average** *(inferred from the studies read)*. The dominant serving waste in these fleets is whole hours of zero traffic on dedicated replicas *(inferred)*. A model like C2CServe's median, busy one hour and empty for 23, passes the tool's rule outright if that hour holds 24 requests per GPU *(inferred)*. Against the published long-tail lines, the tool's rate sits 18–180 times below ModelLess's entry line of 0.05 requests/s for a service of up to ten cards, and 720 times below Aegaeon's waste line *(inferred)*.

The rule is stricter than practice in two places:

- **The rate test scales with GPUs held.** No idle timer does, but scaling is deliberate. Aegaeon and ModelLess express their lines per GPU or per card, and it is what lets right-sizing clear the flag.
- **The power branch flags real traffic** on H200 SXM and H200 NVL, as shown above.

Apart from power, the traffic branches have no published case in which fewer than one request per GPU-hour is meaningful use; their errors are misses. One edge is unverified. An embedding client can pack many inputs into one HTTP request, so a request count understates embedding work. How vLLM counts such batched requests was not checked, and a token-based measure removes the question *(inferred)*.
