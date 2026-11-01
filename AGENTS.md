# Working on OAK-Forge

This product branch contains the Agent framework only. Keep model-specific
implementations and assets outside this repository. Read docs/agent-guide.md
when taking over a workflow, and docs/worker-guide.md when implementing a Worker.

Keep the runtime dependency-free and executable on Linux Python 3.10+.
Use `python -m unittest discover -s tests -p 'test_*.py' -v` for product changes.
For process/lease/lifecycle changes also run `tests/runtime_fault_suite.py` on
Linux with synthetic locks in a fresh temporary directory. Do not use real
GPU/ADB resources for packaging checks.
Run `python scripts/verify_onboarding.py` after changing installation, project
templates, CLI behavior or Worker integration. Use an isolated Linux CPU workspace.

Preserve frozen historical outcomes, including A/B/C failures. Synthetic tests,
CLI demos and model acceptance are distinct evidence. Do not turn historical C2
metrics into claims that a new release has been benchmarked on the device.

Do not commit credentials, private host paths, model/SDK binaries, full private
Skill libraries or experiment directories. Keep new adapter settings explicit.
Skills supply task knowledge; they do not grant execution permissions.

For domain changes preserve fixed task/reference/acceptance identities across candidates. Only framework-validated public development feedback may drive automatic selection. Never auto-tune on final evaluation. Keep CPU fixtures explicitly labeled and Skill applicability metadata in sync between root skills and packaged data.
