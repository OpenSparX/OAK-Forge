---
name: operator-engineering
description: Develop and optimize accelerator operators under explicit shape, layout, precision, error and dispatch contracts.
---

Define shapes, dynamic ranges, strides, layouts, dtypes, accumulation precision,
aliasing and boundary behavior before selecting an implementation. Cover zero,
small, non-aligned and maximum supported dimensions in public correctness tests.

Use a trusted reference and explicit absolute/relative error criteria. Separate
operator error from graph integration, quantization and cache/state errors.
Generate competing tiling, fusion, vectorization and memory-movement hypotheses
from measured profiles. Explain expected benefit and a falsifiable public test.

A coding Worker may explore code freely within its registered output directory.
Declare generated source and binary outputs with hashes. Build each hypothesis
in a fresh directory; inspect compiler exit status and actual artifact structure.
Do not import GPU warp/shared-memory assumptions into an NPU implementation.

Measure isolated operator latency and graph-level benefit separately. Retain
regressions, fallback placement and interface limitations. A microbenchmark win
does not establish end-to-end inference improvement. Submit an immutable candidate
to the independent evaluator; its held-out result is not development feedback.
