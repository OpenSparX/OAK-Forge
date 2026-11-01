OAK-Forge 0.2.0 productizes the model-independent Agent engineering framework.

- `oak-forge init`: a runnable five-role project with task brief and local Skills.
- Worker SDK: verified job context, observations/steering, declared outputs and durable foreground-tool receipts.
- Structured handoffs, local prerequisite inspection, coordinator status and persistent pause/resume behavior.
- Early acceptance-contract validation and reserved framework-state protection.
- Detailed README, colleague quickstart, Agent handoff guide, Worker integration guide and operations runbook.
- Installed-package onboarding verification, positive/negative evaluation controls, real-process fault tests and Linux Python matrix CI.

This framework-only branch excludes model-specific implementations, weights,
tokenizers and vendor SDKs. Earlier experimental model references were removed;
the pre-repair reference file in 0.1.x is not a verified C2 implementation.
Historical outcomes and old tags remain unchanged.

Install the wheel in a Linux Python 3.10+ environment, then run:

```bash
oak-forge doctor
oak-forge init /tmp/forge-project
oak-forge plan /tmp/forge-project/workflow.json --workspace /tmp/forge-run
oak-forge run --workspace /tmp/forge-run
```

The shipped team is a deterministic CPU protocol fixture. Connect a configured
engineering Agent through a registered foreground adapter for real coding work.
The optional cloud Router selects approved ready stages; it does not independently
author new source. Single-host cooperative execution only. See the README for
acceptance, lifecycle and resource boundaries.
