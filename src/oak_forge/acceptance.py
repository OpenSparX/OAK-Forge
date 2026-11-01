"""Fail-closed comparison of measured values against a frozen contract.

This evaluates receipts, not the truth of a measurement. A separately configured
evaluator must produce those measurements and bind them to the candidate.
"""
import math
from numbers import Real


def check(contract: dict, measurements: dict) -> dict:
    gates = contract.get("gates")
    if not isinstance(gates, dict) or not gates:
        raise ValueError("nonempty acceptance gates required")
    results = {}
    for name, rule in gates.items():
        if not isinstance(rule, dict) or set(rule) - {"min", "max", "equals"} or not rule:
            raise ValueError("invalid gate: " + name)
        for op, threshold in rule.items():
            if op in {"min", "max"} and (isinstance(threshold, bool) or not isinstance(threshold, Real)
                                          or not math.isfinite(threshold)):
                raise ValueError("invalid threshold: " + name)
        if "min" in rule and "max" in rule and rule["min"] > rule["max"]:
            raise ValueError("inverted gate bounds: " + name)
        if name not in measurements:
            results[name] = {"pass": False, "reason": "missing_measurement"}
            continue
        value = measurements[name]
        passed = True
        if isinstance(value, float) and not math.isfinite(value):
            passed = False
        for op, threshold in rule.items():
            if op == "equals":
                passed = passed and type(value) is type(threshold) and value == threshold
            else:
                if isinstance(threshold, bool) or not isinstance(threshold, Real) or not math.isfinite(threshold):
                    raise ValueError("invalid threshold: " + name)
                numeric = isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)
                passed = passed and numeric and (value >= threshold if op == "min" else value <= threshold)
        results[name] = {"pass": bool(passed), "value": value, "rule": rule}
    return {"accepted": all(item["pass"] for item in results.values()), "gates": results}
