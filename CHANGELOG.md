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
