"""Framework-owned platform/public-development gates; no private feedback tuning."""
from __future__ import annotations

import argparse
from fractions import Fraction
import json
import math
from pathlib import Path

from . import discipline
from .acceptance import check
from .infra import adapter, known_terms, public_gates
from .runtime.kernel import atomic_json, digest, sha


def public_rules(task, phase, reference=None):
    """The rules a public phase is judged by. A calibrated gate takes its threshold from
    the reference phase: factor x the largest error of the reference against itself."""
    rules, details = {}, {}
    declared = (task["acceptance"].get("public") or {}).get(phase, {})
    for name, spec in public_gates(task, phase).items():
        calibrate = declared.get(name, {}).get("calibrate")
        if calibrate is None:
            rules[name] = spec["rule"]
            continue
        samples = ((reference or {}).get("self_error") or {}).get(name)
        need = calibrate.get("min_samples", 3)
        if (not isinstance(samples, list) or len(samples) < need
                or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in samples)):
            raise ValueError("reference self_error needs at least %d non-negative samples: %s" % (need, name))
        threshold = max(calibrate.get("factor", 2.0) * max(samples), calibrate.get("floor", 0.0))
        if threshold > task["acceptance"]["gates"][name]["max"]:
            # Without this cap a reference that disagrees with itself would be absorbed into the tolerance.
            raise ValueError("calibrated tolerance exceeds the final gate; the reference disagrees with itself: " + name)
        rules[name] = {"max": threshold}
        details[name] = {"threshold": threshold, "reference_max": max(samples), "samples": len(samples),
                         "factor": calibrate.get("factor", 2.0), "floor": calibrate.get("floor", 0.0)}
    return rules, details


def _pair(row, name, statistic):
    pair = [row.get("baseline"), row.get("candidate")] if isinstance(row, dict) else [None, None]
    return pair if statistic != "discordant_sign" else [int(v) if type(v) is bool else v for v in pair]


def _ratio(rows, spec, rule, name):
    """Geometric-mean candidate/baseline ratio, judged at the pessimistic end of its spread,
    so a margin smaller than the measurement noise does not pass."""
    ratios = []
    for row in rows:
        pair = _pair(row, name, "ratio")
        if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in pair):
            raise ValueError("ratio pair needs positive baseline and candidate: " + name)
        ratios.append(pair[1] / pair[0])
    value = math.exp(sum(math.log(r) for r in ratios) / len(ratios))
    noise = max((max(ratios) - min(ratios)) / min(ratios), spec.get("noise_floor", 0.015))
    bound = value * (1 + noise) if "max" in rule else value * (1 - noise)
    return bound, {"statistic": "ratio", "value": value, "noise": noise, "bound": bound, "pairs": len(ratios)}


def _discordant_sign(rows, spec, rule, name):
    """Exact two-sided sign test on paired 0/1 outcomes: McNemar without the chi-square
    approximation. Only discordant pairs carry information, the arithmetic is exact integer
    arithmetic, and a tie reports p = 1.0 instead of a ratio that happens to sit near 1.
    """
    wins = losses = 0
    for row in rows:
        pair = _pair(row, name, "discordant_sign")
        if any(type(v) is not int or v not in (0, 1) for v in pair):
            raise ValueError("discordant_sign pairs need 0/1 baseline and candidate outcomes: " + name)
        wins += pair[0] == 0 and pair[1] == 1
        losses += pair[0] == 1 and pair[1] == 0
    discordant, fewer = wins + losses, min(wins, losses)
    # Two-sided exact binomial tail at p = 1/2; no discordant pair is a tie, not a win.
    tail = sum(math.comb(discordant, k) for k in range(fewer + 1))
    value = 1.0 if discordant == 0 else min(1.0, float(Fraction(2 * tail, 2 ** discordant)))
    return value, {"statistic": "discordant_sign", "value": value, "candidate_wins": wins,
                   "candidate_losses": losses, "discordant": discordant, "pairs": len(rows)}


STATISTICS = {"ratio": _ratio, "discordant_sign": _discordant_sign}


def resolve_pairs(task, metrics, rules):
    """Turn same-job baseline/candidate pairs into the value each paired gate is judged on.

    The Worker reports raw pairs and the framework computes the statistic the task declared.
    The statistic is never inferred: an unlabelled pairing rule is refused here rather than
    being judged as a ratio, because the wrong statistic fails silently in both directions.
    """
    paired = {name: spec for name, spec in task["acceptance"].get("paired", {}).items() if name in rules}
    values, details = dict(metrics), {}
    for name, spec in paired.items():
        if name in metrics:
            raise ValueError("paired gate is computed from pairs, not reported: " + name)
        statistic = STATISTICS.get(spec.get("statistic") if isinstance(spec, dict) else None)
        if statistic is None:
            raise ValueError("paired gate needs an explicit statistic (%s): %s"
                             % ("/".join(sorted(STATISTICS)), name))
        rows, need = (metrics.get("pairs") or {}).get(name), spec.get("min_pairs", 3)
        if not isinstance(rows, list) or len(rows) < need:
            raise ValueError("paired gate needs at least %d same-job pairs: %s" % (need, name))
        values[name], details[name] = statistic(rows, spec, rules[name], name)
    return values, details


def assess(task, phase, metrics, reference=None):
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
    try:
        rules, calibration = (task["acceptance"]["gates"], {}) if phase == "evaluate" else public_rules(task, phase, reference)
        metrics, paired = resolve_pairs(task, metrics, rules)
    except (ValueError, TypeError, AttributeError) as error:
        return {"passed": False, "category": "E_MEASUREMENT", "reason": str(error)}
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
            **({"paired": paired} if paired else {}), **({"calibrated": calibration} if calibration else {}),
            "reason": "public development gate; independent final evaluation remains separate"}


def verify_evidence(task, metrics, workspace):
    # Only the synthetic protocol fixture skips this. A real measurement taken on a CPU host
    # (scope cpu_measured) is verified like any other: declaring "no accelerator" must not
    # also turn evidence verification off.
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


def assess_implementation(task, implementation, workspace, sources=(), proposal=None):
    """The implement gate: how the change is written and reported, not whether it is right."""
    return discipline.inspect(task, implementation, workspace, sources, known_terms(task, proposal))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phase", choices=["inventory", "implement", "public_quality", "public_performance"], required=True)
    p.add_argument("--source", action="append", default=[], help="implement stage output to review when it is source")
    p.add_argument("--task", type=Path, required=True)
    p.add_argument("--metrics", type=Path, required=True)
    p.add_argument("--feedback", type=Path, required=True)
    p.add_argument("--reference", type=Path, help="reference phase output, for calibrated public gates")
    a = p.parse_args()
    task, metrics = json.loads(a.task.read_text()), json.loads(a.metrics.read_text())
    # Campaign-level shared phases run before any candidate and carry no proposal.
    proposal = a.feedback.parent / "proposal.json"
    proposal = json.loads(proposal.read_text()) if proposal.exists() else None
    if a.phase == "implement":
        result = assess_implementation(task, metrics, a.feedback.parent, a.source, proposal)
    else:
        try:
            result = assess(task, a.phase, metrics, json.loads(a.reference.read_text()) if a.reference else None)
        except (OSError, ValueError) as error:
            result = {"passed": False, "category": "E_MEASUREMENT", "reason": "reference output unreadable: " + str(error)}
        try:
            verify_evidence(task, metrics, a.feedback.parent)
        except (ValueError, KeyError, OSError) as error:
            result = {"passed": False, "category": "E_MEASUREMENT", "reason": str(error)}
    result.update(schema_version=1, phase=a.phase, task_sha256=digest(a.task),
                  measurements_sha256=digest(a.metrics),
                  candidate_id=proposal["id"] if proposal else None)
    atomic_json(a.feedback.resolve(), result)
    print(json.dumps(result))
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
