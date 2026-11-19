# v0.5.0 — 2026-11-19

- Failures are sorted into candidate, infrastructure, coordinator and final classes. Tool crashes, timeouts and coordinator errors no longer close a candidate or the campaign; an evaluator that never produced a verdict is no longer recorded as `E_FINAL_ACCEPTANCE`.
- Stage retries use fresh kernel attempts: `oak-forge retry`, `oak-forge infra retry-stage`, `oak-forge infra resolve --action abandon-candidate`, tool-declared `retries`, with superseded evidence kept under `attempts/` and an audit log. A rejected evaluation cannot be retried.
- `task.json.shared_phases` runs inventory/reference/profile once per campaign; new projects enable it. `budget.candidate_retries` repeats implement..public gates inside a candidate. Proposals gain `parent`, `priority` and `on_accepted`.
- Proposals can be registered while the coordinator runs. `task.json.objective` keeps the best accepted candidate by validated public measurements instead of stopping at the first.
- `acceptance.public` declares project public gates with their own thresholds and failure categories; final evaluation requires every frozen gate. `task.json.adapters` registers platform backends. Tools may set `timeout_s`.
- Stage processes inherit an environment allowlist plus declared `env_passthrough` names instead of the whole host environment. Tool inputs are pinned and handed only to their own phase. `capture: "stdout"` lets an evaluator running under another identity publish measurements without workspace access.
- `infra status` and `infra context` report drift in an `integrity` field instead of failing, so old campaigns stay readable; the project's own JSON files are provenance, not pins. `context --allow-drift` does the same for a stage handoff.
- Coordinator ticks re-read frozen bytes only when a file's stat signature changed, on the first tick, every 300 seconds and before reporting completion. Kernel status and event reads use a shared-lock read-only view.
- `budget.queue_timeout_s` bounds the wait for resource leases; budget exhaustion cancels jobs that have not started. Resource relations are a `resource_policy`; the default is the former built-in ADB rules, with error codes `resource_requires_lease` and `implied_resource_not_configured`.
- `infra run --model` lets a model pick among eligible hypotheses from public results only. Evidence SHA is computed by the framework and optional in measurements.
- Existing campaigns pin the installed framework sources and cannot be resumed after upgrading. Tools that relied on inherited SDK or device variables must list them in `env_passthrough`. See docs/upgrade-notes.md and docs/configuration.md.

# v0.4.0 — 2026-11-19

- Bind an active goal revision and its requirements to a frozen workflow or campaign. A changed goal stops new dispatch from the old revision.
- Match requirement evidence to evaluator gates. Add a brief handoff with evidence references and a status cursor for external Agent wakeups.
- Skip optional Router calls when all ready stages fit into the available slots.

# v0.3.0

Inference Infra task contracts, Skill applicability and bounded durable optimization campaigns. Default init now creates a QAIRT/V81 domain project. See docs/release-notes-v0.3.0.md.

# Changelog

## 0.2.0 — 2026-11-01

- Productize the model-independent Agent framework on codex/agent-framework-product.
- Add project initialization, five-role CPU fixtures, Worker SDK, durable tool receipts, doctor and structured handoffs.
- Persist coordinator pause/lifecycle state, validate gate bounds early, and protect framework state from Worker output overlap.
- Add detailed colleague/Agent/Worker onboarding and installed-package smoke checks.
- Remove model-specific implementations and metric details from this branch. The old 0.1.x native reference was a pre-repair base file mislabeled as C2; it is not a dependency or verified model implementation of this framework release. Earlier tags remain unchanged.

## 0.1.1 — 2026-11-01

- Fix cancellation arriving during bootstrap: persist and verify a process/spec-bound abort receipt so the job is classified as cancelled.
- Add a deterministic regression for the bootstrap abort and preserve the initial CI failure.

## 0.1.0 — 2026-11-01

- Extract C2's Linux persistent job runtime into the installable `oak-forge` package.
- Add a frozen workflow coordinator, bounded optional model Router, local Skill pins,
  fail-closed acceptance checks and content-addressed artifacts with producer lineage.
- Provide a CPU-only end-to-end demo, NPU integration template, three reusable Skills,
  historical experiment summaries and C2's model-specific native reference source.
- Add product tests, real-process fault tests, release content checks and CI.
- Keep the release an engineering preview with explicit single-host and device limits.
