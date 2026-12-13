# Open questions

Part of [the barely used rule review](README.md), 2026-12-13. Evidence labels are explained there.

Five questions remain open, and each can be settled:

- **H200 and B300 idle floors.** No public measurement exists of loaded-idle power on either GPU, and the B200 floor rests on one preprint. A one-day read on our own fleet would settle it: per GPU, board power while engine activity is near zero with a vLLM pod resident, plus the enforced limit. That would be `production-verified` evidence, which no paper substitutes for.
- **How much the hourly grain adds.** No published source compares 24-hour and one-hour verdicts on the same trace. The tool's own hourly counter history will show how much waste the hourly grain adds.
- **No industry threshold.** No source publishes a standard requests-per-GPU-hour or percent-of-capacity line for inference. Any line above zero is a policy choice and must be labelled as one.
- **Probe traffic.** Synthetic traffic cannot be filtered today, so a model kept "alive" only by probes stays invisible until it can.
- **KServe scale to zero.** Whether true scale to zero through `idleReplicaCount: 0` is generally available in a released KServe version, rather than in "next" docs or Developer Preview, is unconfirmed ([KServe WVA docs, next](https://kserve.github.io/website/docs/next/model-serving/generative-inference/llmisvc/autoscaling/llmisvc-autoscaling), *published*).
