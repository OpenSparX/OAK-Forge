# Working on OAK-Forge

Keep the runtime dependency-free and executable on Linux Python 3.10+.
Use `python -m unittest discover -s tests -p 'test_*.py' -v` for product changes.
For process/lease/lifecycle changes also run `tests/runtime_fault_suite.py` on
Linux with synthetic locks in a fresh temporary directory. Do not use real
GPU/ADB resources for packaging checks.

Preserve frozen historical outcomes, including A/B/C failures. Synthetic tests,
CLI demos and model acceptance are distinct evidence. Do not turn historical C2
metrics into claims that a new release has been benchmarked on the device.

Do not commit credentials, private host paths, model/SDK binaries, full private
Skill libraries or experiment directories. Keep new adapter settings explicit.
Skills supply task knowledge; they do not grant execution permissions.
