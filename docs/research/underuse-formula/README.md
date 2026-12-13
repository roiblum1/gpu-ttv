# The under-use formula for served models

Reviewed 2026-12-07: how to measure whether a served model is under-used relative to the GPUs it holds, and which formula to adopt. The [2026-12-13 review](../barely-used-rule/README.md) updates it with newer sources.

## Summary

The current rule finds dead models well and measures under-use badly. It should be presented to managers as a dead-model detector, not as a measure of how well served models use their GPUs. Zero requests over a complete 24-hour count is a fact and should stay. The other two tests miss most of the waste they are meant to find. "Fewer than 1 request per GPU per hour" fires only when a deployment runs at about **0.02% of a published per-GPU serving rate**, which is **720 times below** the line Alibaba already treated as waste. "Under 25% of rated power" **cannot fire on an L40S or A100 PCIe that has a model loaded**. On a B200 it sits only 16 W above loaded idle, and on an H100 it means roughly "busy less than 15–30% of the time", while a replica decoding one stream all day passes. No open-source project or paper publishes a formula for an under-used served model. OpenCost 1.121 and piqc report something close; NVIDIA Dynamo, AIBrix, llm-d and KServe with KEDA detect under-use only in order to scale. The one published building block they all share is **capacity at a latency SLO**, which DistServe calls goodput. The replacement is a set of four measures, each evaluated per hour:

- **Idle hours:** no real requests in the hour. This needs no capacity figure.
- **Load ratio:** U = observed tokens/s ÷ benchmarked tokens/s at the SLO.
- **Over-provisioned GPU-hours:** replicas held minus replicas needed.
- **Saturation guards:** so that a busy hour is never counted as waste.

Wherever no benchmark exists, the result reads "capacity unknown". Change the time grain and demote the power test first: neither needs a benchmark or a new permission. Until those changes land, today's "barely used" number is a floor on serving waste, not its size.

## Pages

1. [One request per GPU-hour sits 720 times below Alibaba's waste line](01-the-request-line.md)
2. [A loaded idle GPU already draws 17–29% of its rating](02-power-at-idle.md)
3. [No project publishes an under-use score](03-open-source-projects.md)
4. [Four hourly measures replace the 24-hour rule](04-four-hourly-measures.md)
5. [Calibrate capacity per model, GPU and request shape](05-calibrate-capacity.md)
6. [Unknown stays unknown at every input](06-unknown-stays-unknown.md)
7. [Change the time grain and the power rule first](07-first-changes.md)

## Conclusion

The published production data says the largest serving waste is structural, not marginal: one dedicated replica for each rarely used model is how Alibaba ended up with 17.7% of its GPUs serving 1.35% of its requests. A per-hour idle count plus a "held for availability" column will make that structure visible in this fleet. Fixing it is a decision for managers, not a tuning knob for the tool. The options are scale to zero (a KEDA minimum of 0, or production-stack's traffic keepalive), pooling several models per GPU, or a MIG slice for small models. A 7B FP16 model needs 14 GB, and an H200 can be cut into seven 1g.18gb slices ([NVIDIA MIG profiles](https://docs.nvidia.com/datacenter/tesla/mig-user-guide/latest/supported-mig-profiles.html)), though no source measured throughput at an SLO on such a slice. The tool's job is to keep those three things apart: certain idle hours, over-provisioning that depends on a capacity figure, and availability choices.

The capacity table is the one expensive piece, and it pays twice. The same rows that score under-use also answer the question managers ask before every GPU purchase: how many GPUs does this model need at this traffic? Power, meanwhile, moves from verdict to witness. It is useful for confirming that a card is idle or working, and for the energy view. It is never the reason a served model is called waste.

## Evidence labels

Each claim carries its source, the source's date and one label:

- ***published***: a peer-reviewed paper, official documentation, project source code, or a vendor's own measured results.
- ***preprint***: an arXiv paper with no stated peer review.
- ***secondary***: a third-party page, or a page seen only as a search excerpt.
- ***inferred***: arithmetic or synthesis that no source states.
- ***tool***: this repository's own files.

Every outside number describes someone else's fleet. Under this project's evidence scheme it is `documented`, never `production-verified`.
