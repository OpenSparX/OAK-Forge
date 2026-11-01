OAK-Forge 0.1.1 is an engineering preview for evidence-driven accelerator tasks.

- Installable Python package and `oak-forge` CLI; Python 3.10+, Linux executor.
- Detached job supervision, pinned workflows, resource leases and durable messages.
- Three reusable NPU Skills, optional bounded model routing and independent acceptance contracts.
- Content-addressed artifacts with producer lineage, CPU demo and real-process fault tests.
- Historical A/B/C/C2 summaries and the model-specific C2 native source reference.

Install the attached wheel with `python -m pip install oak_forge-0.1.1-py3-none-any.whl`,
then run `oak-forge demo --workspace /tmp/forge-demo` on Linux.
The demo is CPU synthetic work, not model inference.

This release excludes model weights/tokenizers, vendor SDKs, credentials and private
experiment files. Historical C2 acceptance is not a new board acceptance of this
packaged release. Single-host cooperative execution only; no remote NPU adoption,
preemption or autonomous source research guarantee. See the repository README.

This patch fixes a bootstrap cancellation race discovered by GitHub CI; the original v0.1.0 tag and failed run remain available.
