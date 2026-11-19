# v0.6.0 — 2026-11-19

- `acceptance.paired` judgesa gate on same-job baseline/candidate pairs; the framework computes the statistic and the deliverable only changes for a gain beyond the noise. A public gate may `calibrate` its tolerance from the reference's own error. `infra digest` gives a mechanical summary of every round's public results, dead ends and hypotheses not yet run.
- A paired gate must name its `statistic`, which has no default: `ratio` (geometric-mean ratio judged at the pessimistic end of its spread) or `discordant_sign` (exact two-sided sign test on paired 0/1 outcomes, i.e. McNemar without the chi-square approximation). An unlabelled pairing rule used to be judged as a ratio silently, so a p-value or a count could be declared as a paired gate and then computed as something it is not.
- The built-in `cpu-measured` adapter separates "no accelerator" from "evidence unchecked": scope `cpu_measured` verifies evidence files and requires the workload/reference/IO manifests, like a device. Only the synthetic `cpu-fixture` protocol scope skips evidence verification.
- Freezing a campaign records how its pinned framework sources compare with `evidence/release-validation.json` under `campaign.json.framework`, and `infra status` reports a mismatch separately from input drift: a pin gives continuity within one campaign, not the identity of the deciding arithmetic. `scripts/release_check.py` now reads that manifest and reports changed, absent and matched files instead of passing without consulting it.
- `doctor` reports `missing` and states that it tests this interpreter as the coordinator host; a stage may name any interpreter by absolute path in its tool argv. A missing `skill_roots` entry or an unreadable Skill catalog is a configuration issue rather than a traceback out of `infra plan`. `infra digest` marks the candidate that is still active.
- `task.json.discipline` turns on mechanical checks for three coding-Agent habits. Swallowed errors: a syntax-tree review of Python and text rules for shell and C/C++ flag broad handlers that do not re-raise, discarded exceptions, ignored exit statuses, `|| true`, `set +e` and `catch (...)` without a rethrow, in the project's own tools before a campaign is created and in each candidate's change through a new `implement_gate` stage. Fallbacks: one that must exist carries `oak-fallback: <id>` with an id declared in `discipline.fallbacks`; every use is listed with its location in `infra plan` and `infra digest`. Terms: coined-looking words in a hypothesis or in the fixed-field change report (`changed`, `expected`, `unverified`) must be in `discipline.glossary` or defined in place. A failed implement gate is `E_DISCIPLINE`: the implementation is redone from the gate's feedback, no other hypothesis is selected and the candidate is never closed as a dead end.
- A tool may declare `canary`, a command that feeds it a deliberately broken input. It runs as its own stage before the phase and the tool must exit non-zero (and print the declared words, if any); a tool that accepts the input stops the campaign with `E_CANARY` before it measures anything. New real projects start with an empty `discipline` section; the synthetic fixture does not.
- `oak-forge infra resume` gives an Agent whose earlier conversation is gone a fixed-shape brief of bounded size (6000 characters by default): goal and rules, state, the next step derived from that state with runnable commands, what was tried, open notes and where the full material is. Lists that grow with the campaign show their newest entries and report how many they leave out under `omitted`; state, the next step and the rules never give way. `status --since` names this command when it wakes its caller.
- `oak-forge infra note` appends a decision, assumption, finding or question (400 characters) to `CAMPAIGN/notes.json`, also while the coordinator runs; the framework stores notes and hands the open ones back verbatim in the resume brief and in stage handoffs, and never rewrites them. Workers have `ctx.notes()` and `ctx.note()`. A proposal may carry a `rationale`.
- The brief stage handoff no longer grows with the campaign: it carries the hypothesis, the public feedback reference and pointers to the frozen task and notes instead of their contents, the latest three retries and at most twelve notes, each with a count of what was left out.
- Tasks that depend on each other. `task.json.interfaces` names versioned interface contracts a task provides or requires; every condition of a contract must be a final gate with the same rule that is also measured on public data, and the contract file is pinned. With `discipline`, a gate value written as a literal constant in a tool is flagged as `constant_gate_value`. `task.json.upstream` builds on the accepted candidate of another campaign: its outcome and receipts are pinned, `{upstream:NAME}` points at its workspace, both sides must hold byte-identical copies of a shared interface, and the upstream records its dependents. When the upstream later delivers a newer candidate, `infra status` shows `stale` on both sides and `infra resume` says what the results still hold for; this is not input drift and does not stop a run. `task.json.predecessor` carries an earlier campaign's candidates, dead ends and open notes into a new one as context, never as evidence.
- Existing campaigns pin the installed framework sources and cannot be resumed after upgrading. Tools that relied on inherited SDK or device variables must list them in `env_passthrough`. Existing `acceptance.paired` declarations must add `"statistic": "ratio"`. See docs/upgrade-notes.md and docs/configuration.md.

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
