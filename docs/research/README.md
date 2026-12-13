# Research

Outside evidence behind the classification rules, gathered from public sources with their dates. Each fact carries one label: *published* (peer-reviewed paper, official documentation, source code or a vendor's own measured results), *preprint*, *secondary* or *inferred*; *tool* marks this repository's own files. Every outside number describes someone else's fleet, so under this project's scheme it is `documented`, never `production-verified`.

| Report | Question | Date |
|---|---|---|
| [Barely used rule evidence, 2026](barely-used-rule-evidence-2026.md) | Is the "barely used" rule for served models sound: is a traffic rule solid when owners say a model "cannot consume the whole server", is GPU power the wrong measure, and how lenient is the rule? | 2026-12-13 |
| [LLM serving underuse formula](llm-serving-underuse-formula.md) | How to measure whether a served model is under-used relative to its GPUs, and which formula to adopt | 2026-12-07 |

The notes each report was written from are in [`notes/`](notes/), one folder per report. The reports recommend changes; none is adopted until an ADR says so (ADR-0009, "Evidence review 2026-12-13").
