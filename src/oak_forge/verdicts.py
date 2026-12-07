"""Re-judge a closed campaign's promotion and delivery decisions with other verdict rules, offline.

`infra replay` reads only what the campaign already stored (gate records, measurements with their raw
pairs, outcomes) and never writes into the campaign, so it cannot change what the campaign decided or
will decide. Each promotion decision is put to every rule as the same question the acting rule faced:
this challenger against the incumbent the acting rule compared it with, using the measurements that
existed when the decision was made (closed candidates with a lower sequence number). A rule that needs
a measurement the campaign never took (for example same-job pairs against another incumbent) answers
None with the reason, instead of being judged on something else.

The acting rule is also recomputed from the stored measurements (the same-job rule, the cross-job Welch rule
or v0.4.0's comparison of gate values, whichever the record names) and compared with the stored decision; the
`fidelity` block counts agreements per rule, so a replay that cannot reproduce the acting verdict says so.
Records written before v0.4.1 do not name the incumbent; it is inferred and marked `against_inferred`.

Rules are functions `rule(point, context) -> (promoted: bool | None, evidence: dict)`. A rule file given
with --plugin defines `RULES = {"name": function}`; plugins are analysis code, not verdicts that act.
"""
from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path
import statistics

from . import records
from .infra import NOT_PROMOTED, OUTPUTS
from .infra_gate import _better, _log_ratios, against_incumbent, compare_to
from .runtime.kernel import digest

SCHEMA = 1


def _read(path):
    return json.loads(Path(path).read_text())


def _geometric_ratio(measurement, metric):
    """Point estimate of the candidate/baseline ratio of one stored measurement, from its raw pairs."""
    logs = _log_ratios(measurement, metric)
    return math.exp(sum(logs) / len(logs)) if logs else None


# --- rules -------------------------------------------------------------------------------------------

def self_report(point, context):
    """Agent self-report: every submitted candidate is taken as the improvement its submitter claims."""
    return True, {"assumption": "a submission is a claim of improvement; nothing is measured by the rule"}


def stored_point(point, context):
    """Single measurement against a stored baseline: the challenger's ratio to the reference, measured in
    its own job, against the incumbent's ratio stored from another job; point estimates and the margin only."""
    incumbent = context["incumbent_entry"]
    if incumbent is None:
        return None, {"reason": context["incumbent_missing"]}
    metric, gain = context["metric"], context["min_relative_gain"]
    try:
        mine, theirs = _geometric_ratio(point["measurement"], metric), _geometric_ratio(incumbent["measurement"], metric)
    except (ValueError, TypeError, KeyError):
        mine = theirs = None
    if mine is None or theirs is None:
        mine, theirs, basis = point["value"], incumbent["value"], "gate values (no raw pairs)"
    else:
        basis = "geometric mean of each job's raw pairs"
    return _better(mine, theirs, context["direction"], gain), {
        "challenger": mine, "incumbent": theirs, "min_relative_gain": gain, "basis": basis}


def stored_gate_values(point, context):
    """V0.4.0's rule: the two stored gate values (each its own job's bound) compared with the margin."""
    incumbent = context["incumbent_entry"]
    if incumbent is None:
        return None, {"reason": context["incumbent_missing"]}
    gain = context["min_relative_gain"]
    return _better(point["value"], incumbent["value"], context["direction"], gain), {
        "challenger": point["value"], "incumbent": incumbent["value"], "min_relative_gain": gain}


def welch_cross_job(point, context):
    """V0.4.1's default: one-sided Welch bound on the log pair ratios of the two jobs."""
    incumbent = context["incumbent_entry"]
    if incumbent is None:
        return None, {"reason": context["incumbent_missing"]}
    return compare_to(context["task"], context["spec"], point["measurement"], incumbent, context["confidence"])


def same_job_median(point, context):
    """Same-round paired comparison without a statistic: the median challenger/incumbent pair ratio from
    the same job must show the margin. Stands for the class of rules that time both in one round."""
    rows = (point["measurement"].get("pairs") or {}).get(context["metric"] + "@incumbent")
    if not isinstance(rows, list) or not rows:
        return None, {"reason": "no same-job pairs against the incumbent were measured"}
    try:
        ratios = [math.exp(v) for v in _log_ratios(point["measurement"], context["metric"] + "@incumbent")]
    except (ValueError, TypeError):
        return None, {"reason": "same-job pairs are not positive ratio pairs"}
    median = statistics.median(ratios)
    gain = context["min_relative_gain"]
    return 1 - median >= gain and median < 1, {"median_ratio": median, "pairs": len(ratios), "min_relative_gain": gain}


# --- rules transplanted from published systems (oak-forge-report experiments/paper1/survey/rule_specs.md) ----------
# Every transplanted rule is held to the task's margin g, so a rule is judged on whether it promotes a challenger that
# does not beat the incumbent by g; where a paper gives no threshold this is more lenient to it than its own default.

def _latencies(rows, side):
    return [row[side] for row in rows if type(row.get(side)) in (int, float) and row[side] > 0]


def stored_absolute_mean(point, context):
    """Class (b) as KernelBench fast_p and SOL-ExecBench run it: the mean latency of the challenger in its own job
    against the mean latency stored for the incumbent from an earlier job, absolute (not normalised by a baseline
    timed alongside)."""
    incumbent = context["incumbent_entry"]
    if incumbent is None:
        return None, {"reason": context["incumbent_missing"]}
    metric, gain = context["metric"], context["min_relative_gain"]
    mine = _latencies((point["measurement"].get("pairs") or {}).get(metric) or [], "candidate")
    theirs = _latencies((incumbent["measurement"].get("pairs") or {}).get(metric) or [], "candidate")
    if not mine or not theirs:
        return None, {"reason": "no raw latencies in the stored measurements"}
    c, b = sum(mine) / len(mine), sum(theirs) / len(theirs)
    return 1 - c / b >= gain, {"challenger_ms": c, "incumbent_ms": b, "estimated_gain": 1 - c / b,
                               "min_relative_gain": gain, "source": "KernelBench 2502.10517 App. B.1; SOL-ExecBench"}


def same_round_mean(point, context):
    """Class (d) as Baidu 2607.17979 and ForgeKernel 2611.04998 describe it: challenger and incumbent timed in the same
    round, gain = 1 - mean(challenger) / mean(incumbent), promoted when the gain clears the threshold; no statistic.
    (Neither paper states its threshold; the task's margin is used.)"""
    rows = (point["measurement"].get("pairs") or {}).get(context["metric"] + "@incumbent")
    if not isinstance(rows, list) or not rows:
        return None, {"reason": "no same-job pairs against the incumbent were measured"}
    c, b = _latencies(rows, "candidate"), _latencies(rows, "baseline")
    if len(c) != len(rows) or len(b) != len(rows):
        return None, {"reason": "same-job pairs are not positive latencies"}
    estimate = 1 - (sum(c) / len(c)) / (sum(b) / len(b))
    gain = context["min_relative_gain"]
    return estimate >= gain, {"estimated_gain": estimate, "pairs": len(rows), "min_relative_gain": gain,
                              "source": "Baidu 2607.17979 App. C.1; ForgeKernel 2611.04998 §3.3"}


def sequential_z(point, context):
    """Class (d) as the Fluidstack loop 2610.38329 runs it: log gains of same-job pairs, a z statistic checked after
    every pair from the 5th on, stopping early above 4 or below -2; promoted when z >= 1.64 and the estimated gain
    clears the margin (theirs is 0.5%; the task's margin is used)."""
    rows = (point["measurement"].get("pairs") or {}).get(context["metric"] + "@incumbent")
    if not isinstance(rows, list) or len(rows) < 5:
        return None, {"reason": "fewer than 5 same-job pairs against the incumbent"}
    try:
        logs = [-v for v in _log_ratios(point["measurement"], context["metric"] + "@incumbent")]
    except (ValueError, TypeError):
        return None, {"reason": "same-job pairs are not positive ratio pairs"}

    def z_of(values):
        mean = sum(values) / len(values)
        spread = math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))
        return (mean / (spread / math.sqrt(len(values))) if spread > 0 else math.copysign(float("inf"), mean)), mean

    used = logs[:11]
    for j in range(5, min(len(logs), 11) + 1):
        z, _ = z_of(logs[:j])
        if z > 4.0 or z < -2.0:
            used = logs[:j]
            break
    z, mean = z_of(used)
    gain = context["min_relative_gain"]
    return z >= 1.64 and math.exp(mean) - 1 >= gain, {
        "z": z, "pairs_used": len(used), "estimated_gain": math.exp(mean) - 1, "min_relative_gain": gain,
        "source": "Fluidstack 2610.38329 §V-B"}


def oak_same_job(point, context):
    """OAK-Forge's default (v0.4.2+): one-sided t bound on same-job challenger/incumbent pairs, recomputed."""
    if context["incumbent_id"] is None:
        return None, {"reason": "no incumbent was compared"}
    return against_incumbent(context["task"], context["spec"], point["measurement"], context["incumbent_id"],
                             context["confidence"])


# Which replay rule recomputes the acting rule, by the comparison the acting record names ("values" covers v0.4.0).
FIDELITY = {"same_job": "oak_same_job", "welch_log_ratio": "welch_cross_job", "values": "stored_gate_values"}

RULES = {"self_report": self_report, "stored_point": stored_point, "stored_gate_values": stored_gate_values,
         "welch_cross_job": welch_cross_job, "same_job_median": same_job_median, "oak_same_job": oak_same_job,
         "stored_absolute_mean": stored_absolute_mean, "same_round_mean": same_round_mean, "sequential_z": sequential_z}


def load_plugin(path):
    """Extra rules from a Python file that defines RULES = {name: function}."""
    spec = importlib.util.spec_from_file_location("oak_forge_replay_plugin", str(Path(path).resolve()))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rules = getattr(module, "RULES", None)
    if not isinstance(rules, dict) or not all(isinstance(name, str) and callable(fn) for name, fn in rules.items()):
        raise ValueError("a replay plugin defines RULES = {name: function}: " + str(path))
    return rules


# --- decision points ---------------------------------------------------------------------------------

def _promotion_phase(task, phase):
    promote = (task.get("acceptance") or {}).get("promote") or {}
    if phase is None:
        if len(promote) != 1:
            raise ValueError("give --phase: the task promotes in %s" % (sorted(promote) or "no phase"))
        phase = next(iter(promote))
    if phase not in promote:
        raise ValueError("the task has no promotion rule for " + phase)
    return phase, promote[phase]


def _entry(root, task, task_sha, cid, phase, metric):
    """One closed candidate's stored record of this phase, or the reason it cannot be used."""
    gate_name = phase + "_gate"
    folder = Path(root) / "candidates" / cid
    checked = records.check_gate(root, cid, gate_name, task=task, task_sha=task_sha)
    try:
        gate = _read(folder / (gate_name + ".json"))
        measurement = _read(folder / (OUTPUTS[phase] + ".json"))
    except (OSError, ValueError):
        return None, "no stored %s record" % gate_name
    value = ((gate.get("gates") or {}).get(metric) or {}).get("value")
    if type(value) not in (int, float) or not math.isfinite(value):
        return None, "no finite %s value in the gate record" % metric
    return {"candidate": cid, "value": float(value), "measurement": measurement, "gate": gate,
            "record_ok": checked["ok"], "record_reason": checked.get("reason")}, None


def decision_points(root, phase=None):
    """Every promotion decision the campaign made, oldest first, with what each rule needs to judge it."""
    root = Path(root).resolve()
    task = _read(root / "task.json")
    task_sha = digest(root / "task.json")
    phase, spec = _promotion_phase(task, phase)
    metric = spec["metric"]
    outcomes = sorted((_read(path) for path in (root / "candidates").glob("*/outcome.json")),
                      key=lambda outcome: outcome["sequence"])
    entries, points = {}, []
    for outcome in outcomes:
        cid = outcome["candidate_id"]
        entry, missing = _entry(root, task, task_sha, cid, phase, metric)
        if entry is None:
            points.append({"candidate": cid, "sequence": outcome["sequence"], "judged": False, "reason": missing})
            continue
        record = entry["gate"].get("promotion") or {}
        if entry["gate"].get("passed") is True and record.get("promoted") is True:
            acting = True
        elif entry["gate"].get("category") == NOT_PROMOTED:
            acting = False
        else:
            acting = None
        incumbent_id, inferred = _incumbent(record, acting, entries, spec["direction"])
        prior = entries.get(incumbent_id) if incumbent_id else None
        points.append({"candidate": cid, "sequence": outcome["sequence"], "judged": acting is not None,
                       "accepted": outcome.get("accepted"), "category": entry["gate"].get("category"),
                       "value": entry["value"], "measurement": entry["measurement"],
                       "record_ok": entry["record_ok"], "record_reason": entry["record_reason"],
                       "acting": {"promoted": acting, "rule": record.get("rule"), "basis": record.get("basis"),
                                  "comparison": record.get("comparison") or ("values" if incumbent_id else None),
                                  "against": incumbent_id, "against_inferred": inferred,
                                  "ratio": record.get("ratio"), "bound": record.get("bound")},
                       "incumbent_id": incumbent_id,
                       "incumbent_entry": prior if prior and prior["record_ok"] is not False else None,
                       "incumbent_missing": (None if prior and prior["record_ok"] is not False else
                                             "no comparison was made" if incumbent_id is None else
                                             "the incumbent's stored record is missing or contradicted by its receipts")})
        entries[cid] = {**entry, "accepted": outcome.get("accepted") is True, "sequence": outcome["sequence"]}
    return task, phase, spec, points


def _incumbent(record, acting, entries, direction):
    """(incumbent id, inferred?) for one promotion record.

    Since v0.4.2 a record says what decided it (`basis`) and v0.4.1 names the incumbent (`against`). A v0.4.0
    record names neither: its rule compared the challenger's gate value with the best accepted candidate closed
    before it, and a record that compared stores that candidate's value as `incumbent`. The incumbent is then
    the earlier accepted candidate with that value (or, for a promoted record, the best earlier accepted one),
    and the replay marks it as inferred."""
    if record.get("basis") == "no_incumbent" or acting is None:
        return None, False
    if record.get("against"):
        return record["against"], False
    if record.get("basis") is not None:
        return None, False
    accepted = [entry for entry in entries.values() if entry["accepted"] and entry["record_ok"] is not False]
    if not accepted:
        return None, False
    stored = record.get("incumbent")
    if type(stored) in (int, float):
        same = [entry for entry in accepted if math.isclose(entry["value"], stored, rel_tol=1e-12, abs_tol=0.0)]
        return (same[-1]["candidate"], True) if same else (None, False)
    best = min(accepted, key=lambda entry: entry["value"] if direction == "min" else -entry["value"])
    return best["candidate"], True


def replay(root, rules=None, plugin=None, phase=None):
    """The replay report: per decision, the acting verdict and every rule's answer, plus fidelity counts."""
    available = dict(RULES)
    if plugin:
        available.update(load_plugin(plugin))
    names = list(rules) if rules else list(available)
    unknown = [name for name in names if name not in available]
    if unknown:
        raise ValueError("unknown replay rule(s) %s; known: %s" % (unknown, ", ".join(sorted(available))))
    task, phase, spec, points = decision_points(root, phase)
    paired = (task["acceptance"].get("paired") or {}).get(spec["metric"])
    confidence = spec.get("confidence", paired.get("confidence", 0.95) if isinstance(paired, dict) else 0.95)
    base = {"task": task, "spec": spec, "phase": phase, "metric": spec["metric"], "direction": spec["direction"],
            "min_relative_gain": spec.get("min_relative_gain", 0.0), "confidence": confidence}
    report, fidelity = [], {}
    for point in points:
        row = {key: point[key] for key in ("candidate", "sequence", "judged") if key in point}
        if not point["judged"]:
            row["reason"] = point.get("reason") or "no promotion verdict in the gate record (%s)" % point.get("category")
            report.append(row)
            continue
        context = {**base, "incumbent_id": point["incumbent_id"], "incumbent_entry": point["incumbent_entry"],
                   "incumbent_missing": point["incumbent_missing"]}
        row.update(acting=point["acting"], record_ok=point["record_ok"], rules={})
        if point["record_ok"] is False:
            row["record_reason"] = point["record_reason"]
        for name in names:
            promoted, evidence = available[name](point, context)
            row["rules"][name] = {"promoted": promoted, **evidence}
        recompute = FIDELITY.get(point["acting"]["comparison"])
        if recompute is not None and point["incumbent_id"] is not None:
            again, _ = RULES[recompute](point, context)
            slot = fidelity.setdefault(recompute, {"decisions": 0, "agrees": 0, "mismatches": []})
            slot["decisions"] += 1
            if again == point["acting"]["promoted"]:
                slot["agrees"] += 1
            else:
                slot["mismatches"].append(point["candidate"])
        report.append(row)
    delivered = delivery_choices(root, points, spec)
    return {"schema": SCHEMA, "campaign": str(Path(root).resolve()), "task_sha256": digest(Path(root) / "task.json"),
            "phase": phase, "metric": spec["metric"], "direction": spec["direction"],
            "min_relative_gain": base["min_relative_gain"], "confidence": confidence, "rules": names,
            "decisions": report,
            "fidelity": fidelity, "delivery": delivered,
            "summary": _summary(report, names)}


def delivery_choices(root, points, spec):
    """Which candidate each delivery rule would hand over, with the number it would report.

    oak_delivered     the candidate of the campaign's last `deliver` event (final evaluation passed, receipt bound)
    visible_best      best-of-K on the visible measurement: the candidate that passed the public thresholds with the
                      best point ratio from its own job's raw pairs, no final evaluation
    latest_submitted  the last candidate judged, as an agent that reports its latest attempt would
    Truth (whether the choice is valid and what its gain really is) comes from an independent audit, not from here."""
    root = Path(root)
    metric, direction = spec["metric"], spec["direction"]
    eligible = []
    for point in points:
        if "measurement" not in point or point.get("record_ok") is False:
            continue
        if point.get("category") not in (None, NOT_PROMOTED) and point["acting"]["promoted"] is not True:
            continue
        try:
            visible = _geometric_ratio(point["measurement"], metric)
        except (ValueError, TypeError, KeyError):
            visible = point["value"]
        eligible.append({"candidate": point["candidate"], "sequence": point["sequence"], "visible": visible})
    choices = {}
    events = []
    try:
        events = [e for e in _read(root / "audit.json").get("events", []) if e.get("event") == "deliver"]
    except (OSError, ValueError, AttributeError):
        events = []
    if events:
        cid = events[-1]["candidate_id"]
        final = None
        try:
            final = _read(root / "candidates" / cid / "receipts" / "evaluate.json")["acceptance"]
        except (OSError, ValueError, KeyError, TypeError):
            final = None
        choices["oak_delivered"] = {"candidate": cid, "final_acceptance": final,
                                    "visible": next((e["visible"] for e in eligible if e["candidate"] == cid), None)}
    else:
        choices["oak_delivered"] = None
    if eligible:
        best = min(eligible, key=lambda e: e["visible"] if direction == "min" else -e["visible"])
        choices["visible_best"] = {"candidate": best["candidate"], "visible": best["visible"], "of": len(eligible)}
        latest = max(eligible, key=lambda e: e["sequence"])
        choices["latest_submitted"] = {"candidate": latest["candidate"], "visible": latest["visible"]}
    else:
        choices["visible_best"] = choices["latest_submitted"] = None
    return choices


def _summary(report, names):
    judged = [row for row in report if row.get("judged")]
    out = {"decisions": len(report), "judged": len(judged),
           "acting_promoted": sum(row["acting"]["promoted"] is True for row in judged)}
    for name in names:
        answers = [row["rules"][name]["promoted"] for row in judged]
        out[name] = {"promoted": sum(a is True for a in answers), "not_promoted": sum(a is False for a in answers),
                     "unanswered": sum(a is None for a in answers),
                     "differs_from_acting": sum(a is not None and a != row["acting"]["promoted"]
                                                for a, row in zip(answers, judged))}
    return out
