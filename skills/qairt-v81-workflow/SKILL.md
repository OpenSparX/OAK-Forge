---
name: qairt-v81-workflow
description: Integrate QAIRT/HTP V81 inference, compilation and deployment after actual platform and SDK identities are confirmed.
---

This Skill routes V81 engineering knowledge. It is not a certified SDK support
matrix and supplies no vendor binaries, undocumented flags or fixed SoC constants.

Confirm actual SoC, HTP architecture, builder, backend and device runtime versions.
A connection label is not silicon identity. Compare installed tools against the
vendor documentation shipped with that SDK. Historical V68 or another V81 SoC
recipes require a fresh contract and compatibility check.

Pin reference/exported IO names, dimensions, precision, mask/position conventions
and state ownership. Establish an equivalent reference/export path before PTQ if
one is absent. Diagnose the first divergent stage: adapted, prepared, quantized,
compiled, then native. Separate calibration source tokens, derived state tokens
and actual quantization query positions.

Compile in isolated directories. Preserve exit code and complete logs; verify
context artifacts, runtime load and required outputs. Completion text is not a
successful build. Hash every deployed file; use a new staging identity and verify
it on the board before running. Do not overwrite an in-use deployment.

Use the registered device lease for transfer, execution and collection. Validate
state reset, segmented execution and boundary transitions on public inputs.
Collect actual placement and timing evidence. Keep independent acceptance inputs
out of tuning. After ADB failure, identify whether native inference completed
before deciding which effect may be retried.
