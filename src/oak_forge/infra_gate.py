"""Framework-owned platform/public-development gates; no private feedback tuning."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from .acceptance import check
from .infra import METRICS
from .runtime.kernel import atomic_json, digest, sha


def assess(task, phase, metrics):
    if metrics.get("measurement_source") != task["scope"]:
        return {"passed": False, "category": "E_MEASUREMENT", "reason": "measurement scope mismatch"}
    if metrics.get("protocol_sha256") != sha(task["measurement_protocol"]):
        return {"passed": False, "category": "E_MEASUREMENT", "reason": "measurement protocol identity mismatch"}
    if phase == "inventory":
        fields = ["backend", "soc_model", "sdk_version"]
        if task["target"]["backend"] == "qairt-htp":
            fields += ["htp_arch"]
        mismatches = [key for key in fields if metrics.get(key) != task["target"].get(key)]
        if task["target"]["backend"] == "qairt-htp" and metrics.get("backend_version") != task["target"]["sdk_version"]:
            mismatches.append("backend_version")
        return {"passed": not mismatches, "category": None if not mismatches else "E_PLATFORM",
                "mismatches": mismatches, "reason": "compare actual inventory to frozen target, not connection nickname"}
    fields = METRICS[phase]
    if any(key not in metrics for key in fields):
        return {"passed": False, "category": "E_MEASUREMENT", "reason": "required public measurements missing"}
    for key in fields:
        value = metrics[key]
        if key in {"numeric_pass", "state_exact", "accelerator_coverage"}:
            valid = type(value) is bool
        else:
            valid = type(value) in {int, float} and math.isfinite(value) and value >= 0
        if not valid:
            return {"passed": False, "category": "E_MEASUREMENT", "reason": "invalid measurement: " + key}
    result = check({"gates": {key: task["acceptance"]["gates"][key] for key in fields}}, metrics)
    if result["accepted"]:
        category = None
    elif phase == "evaluate":
        category = "E_FINAL_ACCEPTANCE"
    elif phase == "public_quality":
        category = "E_NUMERICAL" if not metrics["numeric_pass"] else "E_STATE"
    else:
        category = "E_PERFORMANCE"
    return {"passed": result["accepted"], "category": category, "gates": result["gates"],
            "reason": "public development gate; independent final evaluation remains separate"}


def verify_evidence(task, metrics, workspace):
    if task["scope"] == "cpu_protocol_fixture":
        return
    evidence = metrics.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        raise ValueError("target measurements require actual evidence files")
    for item in evidence:
        path = Path(item["path"]).resolve()
        if not path.is_relative_to(workspace.resolve()) or not path.is_file() or digest(path) != item["sha256"]:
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
    result.update(schema_version=1, phase=a.phase, task_sha256=digest(a.task),
                  measurements_sha256=digest(a.metrics), candidate_id=json.loads((a.feedback.parent / "proposal.json").read_text())["id"])
    atomic_json(a.feedback.resolve(), result)
    print(json.dumps(result))
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
