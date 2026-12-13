# The "barely used" rule: 2026 evidence

Reviewed 2026-12-13 from 2025–2026 public sources. Question: is the rule sound? Today a served model is barely used when, over 24 hours, it got no requests, fewer than 1 request per GPU per hour, or its GPUs averaged under 25% of rated power ([ADR-0009](../../adr/0009-five-teams-and-manager-dashboards.md)).

## Verdict

- **Traffic is the right signal.** Every serving stack and platform checked decides "idle" from requests, concurrency or a queue, never from power.
- **"The model cannot consume the whole server" is a sizing problem, not an exemption.** A model that fits on one GPU should run on one GPU, or share it. Keeping a model warm for fast answers is a fair choice, shown as its own "held for availability" line.
- **Power is the wrong measure.** A GPU with a model loaded and no requests already draws 17–31% of its rating, so the 25% line reads the GPU type, not the traffic.
- **The rule is lenient, not strict.** 1 request per GPU-hour sits about 500 to 1,000,000 times below what one current GPU serves, and 24 hours is 24 times the common one-hour idle timer.
- **Change, cheapest first:** count zero traffic per hour, drop power as a reason, count only completed requests, judge use above zero against measured capacity in tokens, and show GPUs held for availability.

## Re-checked

On 2026-12-13 an independent review opened the seven key sources behind the power pages. All exist; five say exactly what is cited, and two figures were corrected on [page 3](03-power-floors-by-gpu.md). The conclusion held, with one refinement: what fails is a fixed share of the power limit, not power itself. A power test could be sound only if it learns each GPU type's loaded-idle floor on our own fleet, judges the energy above that floor, reads the enforced limit, and is used together with near-zero request counts.

## Pages

1. [Every scale-to-zero system judges idleness by traffic](01-traffic-is-the-signal.md)
2. ["Cannot consume the whole server" is a sizing problem](02-cannot-consume-the-whole-server.md)
3. [A loaded GPU draws 17–31% of its rating](03-power-floors-by-gpu.md): the 25% test, GPU by GPU
4. [Settings move the power line; nobody else judges by power](04-power-settings-and-the-tool.md)
5. [One request per GPU-hour sits 500 to a million times below capacity](05-capacity-vs-the-line.md)
6. [The 24-hour window misses the idle hours](06-window-and-traces.md): production traces
7. [Five changes, cheapest first](07-what-to-change.md)
8. [Open questions](08-open-questions.md)

The earlier review it builds on: [the under-use formula, 2026-12-07](../underuse-formula/README.md).

## Conclusion

The AI team and the tool are describing the same fact: the model cannot use the GPUs its deployment holds. The evidence settles who carries that cost. In every sizing guide, sharing product and FinOps framework read, a model that cannot use its GPUs is the textbook case for a smaller footprint or a shared GPU, not a reason to stop counting. So the useful conversation with the AI team is two questions rather than an exemption: what is each model's smallest viable footprint, and how much warm capacity do they want to hold on purpose? The tool can turn the second answer into a line the owners choose and managers can see. On power, the AI team's complaint is correct, and dropping the power verdict removes the one branch that can call a busy model barely used.

For managers, the larger finding is that the rule's weakness is its clock, not its threshold. Counting zero traffic per hour has the broadest support of any change here: every platform default, NVIDIA's own idle definition and every trace study. It is also the least contestable, because it rests on a count of zero rather than on a capacity estimate. In fleets like Alibaba's, it would turn the median model from "in use" into about 23 idle GPU-hours per GPU per day *(inferred)*, more than any plausible change to the request line. Power, meanwhile, moves from verdict to witness. Until these changes land, today's "barely used" number should be presented as what it is: a floor on serving waste that catches dead models and misses most of the rest.

## Evidence labels

Each claim carries its source, the source's date ("undated, read 2026-12-13" where the page shows none) and one label:

- ***published***: a peer-reviewed paper, official documentation, project source code, or a vendor's own measured results.
- ***preprint***: an arXiv paper with no stated peer review.
- ***secondary***: a third-party page, or a page seen only as a search excerpt.
- ***inferred***: arithmetic or synthesis that no source states.
- ***tool***: this repository's own files.

Every outside number describes someone else's fleet. Under this project's evidence scheme it is `documented`, never `production-verified`.
