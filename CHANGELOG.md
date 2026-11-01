# Changelog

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
