"""Framework-owned platform/public-development gates; no private feedback tuning."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from .acceptance import check
from .infra import adapter, public_gates
from .runtime.kernel import atomic_json, digest, sha


def assess(task, phase, metrics):
    if metrics.get("measurement_source") != task["scope"]:
        return {"passed": False, "category": "E_MEASUREMENT", "reason": "measurement scope mismatch"}
    if metrics.get("protocol_sha256") != sha(task["measurement_protocol"]):
        return {"passed": False, "category": "E_MEASUREMENT", "reason": "measurement protocol identity mismatch"}
    if phase == "inventory":
        platform = adapter(task)
        mismatches = [key for key in platform["identity"] if metrics.get(key) != task["target"].get(key)]
        mismatches += [key for key, field in platform["equal"].items() if metrics.get(key) != task["target"].get(field)]
        return {"passed": not mismatches, "category": None if not mismatches else "E_PLATFORM",
                "mismatches": mismatches, "reason": "compare actual inventory to frozen target, not connection nickname"}
    # Final evaluation checks every frozen gate; a public phase checks the gates declared for it.
    public = {} if phase == "evaluate" else public_gates(task, phase)
    rules = task["acceptance"]["gates"] if phase == "evaluate" else {key: spec["rule"] for key, spec in public.items()}
    if any(key not in metrics for key in rules):
        return {"passed": False, "category": "E_MEASUREMENT", "reason": "required measurements missing"}
    for key, rule in rules.items():
        value = metrics[key]
        if "equals" in rule:
            valid = type(value) is type(rule["equals"])
        else:
            valid = (type(value) in {int, float} and math.isfinite(value)
                     and (value >= 0 or key not in {"latency_ms", "memory_bytes"}))
        if not valid:
            return {"passed": False, "category": "E_MEASUREMENT", "reason": "invalid measurement: " + key}
    result = check({"gates": rules}, metrics)
    failed = [key for key in rules if not result["gates"][key]["pass"]]
    if result["accepted"]:
        category = None
    elif phase == "evaluate":
        category = "E_FINAL_ACCEPTANCE"
    else:
        category = public[failed[0]]["category"]  # gates are ordered; the first failure names the class
    return {"passed": result["accepted"], "category": category, "gates": result["gates"], "failed_gates": failed,
            "reason": "public development gate; independent final evaluation remains separate"}


def verify_evidence(task, metrics, workspace):
    if task["scope"] == "cpu_protocol_fixture":
        return
    evidence = metrics.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        raise ValueError("target measurements require actual evidence files")
    for item in evidence:
        path = Path(item["path"]).resolve()
        # The stage receipt records the bytes the framework hashed itself. A Worker-supplied
        # SHA is optional and only cross-checked; it is never the identity of record.
        if (not path.is_relative_to(workspace.resolve()) or not path.is_file()
                or ("sha256" in item and digest(path) != item["sha256"])):
            raise ValueError("measurement evidence missing, escaped or changed")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phase", choices=["inventory", "public_quality", "public_performance"], required=True)
    p.add_argument("--task", type=Path, required=True)
    p.add_argument("--metrics", type=Path, required=True)
    p.add_argument("--feedback", type=Path, required=True)
    a = p.parse_args()
    task, metrics = json.loads(a.task.read_text()), json.loads(a.metrics.read_text())
    result = assess(task, a.phase, metrics)
    try:
        verify_evidence(task, metrics, a.feedback.parent)
    except (ValueError, KeyError, OSError) as error:
        result = {"passed": False, "category": "E_MEASUREMENT", "reason": str(error)}
    # Campaign-level shared phases run before any candidate and carry no proposal.
    proposal = a.feedback.parent / "proposal.json"
    result.update(schema_version=1, phase=a.phase, task_sha256=digest(a.task),
                  measurements_sha256=digest(a.metrics),
                  candidate_id=json.loads(proposal.read_text())["id"] if proposal.exists() else None)
    atomic_json(a.feedback.resolve(), result)
    print(json.dumps(result))
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
