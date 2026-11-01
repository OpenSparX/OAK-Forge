---
name: numerical-validation
description: Diagnose numerical and state mismatches between reference and accelerator inference under fixed token, position, shape and cache contracts.
---

Compare identical token IDs and teacher-forced positions first. Freeze the
reference, dataset, metrics and thresholds before a candidate is submitted.
Track source calibration tokens, derived KV/range tokens and actual PTQ query
positions separately; they are different coverage measures.

For a mismatch, locate the earliest divergent boundary among adapted model,
exported graph, quantized graph, compiled context and native state updates.
Inspect the entire required vocabulary for distribution metrics. Do not select
the closest row or replace full-logit scoring with top-k matching.

Use public diagnostic inputs to test reset, split prefill, block edges, window
crossing and maximum capacity. Preserve intermediate state evidence when useful.
Distinguish output equality, a fast state digest, and a full state-byte hash.

Do not tune a frozen candidate on independent acceptance data. A new repair is a
new iteration with its own source and outcome; retain the rejected outcome.
Return measurements and uncertainties, including any lost observer/command logs.
