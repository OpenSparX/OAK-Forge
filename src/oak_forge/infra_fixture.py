"""CPU-only Infra protocol fixture. It is neither QNN nor an autonomous LLM."""
import argparse
import json
from pathlib import Path
import time
import tracemalloc

from .infra import OUTPUTS, SHAREABLE
from .runtime.kernel import sha
from .worker import WorkerContext


def compute(method, sizes):
    values = [n * (n - 1) * (2 * n - 1) // 6 for n in sizes]
    return [value + 1 for value in values] if method == "bad" else values


def main():
    p = argparse.ArgumentParser()
    p.add_argument("phase", choices=list(OUTPUTS))
    p.add_argument("--workspace", type=Path, required=True)
    a = p.parse_args()
    ctx = WorkerContext.from_environment()
    if a.workspace.resolve() != ctx.workspace.resolve():
        raise ValueError("fixture workspace mismatch")
    handoff = ctx.handoff()
    task = handoff["infra"]["task"]
    if task["scope"] != "cpu_protocol_fixture" or task["target"]["backend"] != "cpu-fixture":
        raise ValueError("fixture cannot run as target-device validation")
    # Campaign-level shared phases run before any candidate and have no proposal.
    path = a.workspace / "proposal.json"
    proposal = json.loads(path.read_text()) if path.exists() else None
    if proposal is None and a.phase not in SHAREABLE:
        raise ValueError("candidate phase needs a proposal")
    declared = proposal["parameters"].get("method", "correct") if proposal else "correct"
    if declared not in {"bad", "correct", "repairable"}:
        raise ValueError("unknown fixture strategy")
    produced = next((json.loads(file.read_text()).get("method") for file in
                     (a.workspace / "implementation.json", a.workspace / "build.json") if file.exists()), None)
    if a.phase == "implement" or (a.phase == "compile" and not (a.workspace / "implementation.json").exists()):
        # Stand-in for a coding Worker: "repairable" stays wrong until an in-candidate
        # retry hands it validated public correctness feedback.
        repaired = any(entry.get("evidence", {}).get("category") in {"E_NUMERICAL", "E_STATE"}
                       for entry in handoff.get("retries", []))
        method = declared if declared != "repairable" else "correct" if repaired else "bad"
    else:
        method = produced or declared  # later phases measure what this candidate built
    sizes = [0, 1, 2, 3, 7, 16, 31, 32, 33, 64, 127]
    reference = [sum(k * k for k in range(n)) for n in sizes]
    base = {"measurement_source": "cpu_protocol_fixture", "protocol_sha256": sha(task["measurement_protocol"])}
    if a.phase == "inventory":
        value = {**base, **task["target"], "backend_version": "fixture-v1"}
    elif a.phase == "reference":
        value = {"values": reference, "sizes": sizes, "reference_kind": "CPU exact integer oracle"}
    elif a.phase == "profile":
        value = {"bottleneck": "numerical_equivalence", "evidence_scope": "fixture_control", "hypothesis_not_hardware_claim": True}
    elif a.phase == "hypothesis":
        value = proposal
    elif a.phase == "implement":
        value = {"method": method, "values": compute(method, sizes), "scope": "CPU fixture"}
    elif a.phase in {"compile", "deploy"}:
        value = {"phase": a.phase, "method": method, "fixture_only": True, "real_compiler_or_device_used": False}
    elif a.phase == "public_quality":
        value = {**base, "numeric_pass": compute(method, sizes) == reference,
                 "state_exact": compute(method, sizes[:5]) + compute(method, sizes[5:]) == compute(method, sizes)}
    elif a.phase == "public_performance":
        tracemalloc.start()
        began = time.perf_counter_ns()
        compute(method, sizes)
        elapsed = (time.perf_counter_ns() - began) / 1e6
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        value = {**base, "latency_ms": elapsed, "memory_bytes": peak,
                 "timing_scope": "CPU Python fixture only; not accelerator throughput/latency"}
    else:
        # Separate final fixture inputs; final outcomes are not replanning input.
        final_sizes = [4, 9, 21, 55, 101]
        final_reference = [sum(k * k for k in range(n)) for n in final_sizes]
        performance = json.loads((a.workspace / "performance.json").read_text())
        value = {**base, **task["target"], "numeric_pass": compute(method, final_sizes) == final_reference,
                 "state_exact": True, "accelerator_coverage": False,
                 "latency_ms": performance["latency_ms"], "memory_bytes": performance["memory_bytes"]}
    ctx.output(OUTPUTS[a.phase], value)
    ctx.observe({"infra_phase": a.phase, "measurement_scope": "cpu_protocol_fixture"})


if __name__ == "__main__":
    main()
