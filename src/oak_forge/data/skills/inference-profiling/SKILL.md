---
name: inference-profiling
description: Profile inference or accelerator operators and select optimization hypotheses from measured latency, memory, placement and transfer evidence.
---

Identify the bottleneck with trace or profiler evidence before changing code.
Separate initialization, host dispatch, transfers, graph execution and service
latency. Distinguish prefill, decode, operator microbenchmarks and end-to-end runs.

Freeze measurement workload, shapes, warmup, repetitions, aggregation, timing
boundary, clocks/power mode and concurrency in the project protocol. Check
thermal drift and distribution spread. For memory, name the observer and scope:
process RSS is not total accelerator memory. Record unsupported observations.

Inspect graph partition and actual accelerator placement. Report fallback and
copy overhead rather than inferring full accelerator coverage from a backend name.
Compare candidates under the same protocol and device identity. A speedup must
preserve public numerical/state gates; the final evaluator checks fixed targets.

Return the profile, prioritized hypotheses, expected mechanism and disproof test.
When evidence is incomplete, propose a diagnostic measurement instead of a
hardware-specific flag guessed from an unrelated SDK or platform.
