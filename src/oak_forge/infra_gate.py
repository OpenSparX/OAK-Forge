"""Framework-owned platform/public-development gates; no private feedback tuning."""
from __future__ import annotations

import argparse
from fractions import Fraction
import json
import math
from pathlib import Path

from . import discipline, records, workflow
from .acceptance import check
from .infra import NOT_PROMOTED, OUTPUTS, PAIRED_REQUIRED, PAIRED_SIDES, adapter, known_terms, public_gates, same_job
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
    return pair if statistic not in BINARY else [int(v) if type(v) is bool else v for v in pair]


def _ratio(rows, spec, rule, name):
    """Geometric-mean candidate/baseline ratio, judged at the pessimistic end of its spread,
    so a margin smaller than the measurement noise does not pass. The spread is the range of
    the pair ratios, which grows with the number of pairs: more pairs make this gate stricter,
    not looser. ratio_bound is the statistic whose bound tightens as pairs accumulate."""
    ratios = _ratios(rows, name)
    value = math.exp(sum(math.log(r) for r in ratios) / len(ratios))
    noise = max((max(ratios) - min(ratios)) / min(ratios), spec.get("noise_floor", 0.015))
    bound = value * (1 + noise) if "max" in rule else value * (1 - noise)
    return bound, {"statistic": "ratio", "value": value, "noise": noise, "bound": bound, "pairs": len(ratios)}


def _ratios(rows, name):
    ratios = []
    for row in rows:
        pair = _pair(row, name, "ratio")
        if any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0 for v in pair):
            raise ValueError("ratio pair needs positive baseline and candidate: " + name)
        ratios.append(pair[1] / pair[0])
    return ratios


def _ratio_bound(rows, spec, rule, name):
    """One-sided Student-t confidence bound on the geometric-mean ratio: the mean log ratio
    plus (for a max gate) or minus (for a min gate) t * s / sqrt(n). Under independent
    log-normal noise a candidate that changes nothing passes a "not slower" gate with
    probability 1 - confidence, whatever the number of pairs, and the bound tightens as
    pairs accumulate."""
    logs = [math.log(r) for r in _ratios(rows, name)]
    n, confidence = len(logs), spec["confidence"]
    mean = sum(logs) / n
    spread = math.sqrt(sum((v - mean) ** 2 for v in logs) / (n - 1))
    half = t_quantile(confidence, n - 1) * spread / math.sqrt(n)
    value, bound = math.exp(mean), math.exp(mean + half if "max" in rule else mean - half)
    return bound, {"statistic": "ratio_bound", "value": value, "bound": bound, "confidence": confidence,
                   "log_spread": spread, "noise": abs(bound / value - 1), "pairs": n}


def _binary(rows, name, statistic):
    wins = losses = 0
    for row in rows:
        pair = _pair(row, name, statistic)
        if any(type(v) is not int or v not in (0, 1) for v in pair):
            raise ValueError("%s pairs need 0/1 baseline and candidate outcomes: %s" % (statistic, name))
        wins += pair[0] == 0 and pair[1] == 1
        losses += pair[0] == 1 and pair[1] == 0
    return wins, losses


def _discordant_sign(rows, spec, rule, name):
    """Exact one-sided sign test on paired 0/1 outcomes that the candidate is better: McNemar
    without the chi-square approximation, with a direction. Only discordant pairs carry
    information and the arithmetic is exact integer arithmetic. The p-value is the chance of
    at least this many candidate wins among the discordant pairs if wins and losses were
    equally likely, so ten losses and no win give p = 1, not the p = 0.002 of ten wins.
    A gate on it passes only for a significant gain; for "not meaningfully worse" use
    paired_difference.
    """
    wins, losses = _binary(rows, name, "discordant_sign")
    discordant = wins + losses
    tail = sum(math.comb(discordant, k) for k in range(wins, discordant + 1))
    value = 1.0 if discordant == 0 else min(1.0, float(Fraction(tail, 2 ** discordant)))
    return value, {"statistic": "discordant_sign", "alternative": "candidate_better", "value": value,
                   "candidate_wins": wins, "candidate_losses": losses, "discordant": discordant, "pairs": len(rows)}


def _paired_difference(rows, spec, rule, name):
    """One-sided lower confidence bound on P(candidate right) - P(baseline right) from paired
    0/1 outcomes, by inverting the score test for a difference of paired proportions
    (Nam 1997; Tango 1998). The gate is "lower bound >= -delta": the frozen contract states
    how much accuracy may be lost (delta), and the candidate passes only if the data rule out
    a loss larger than that. A large p-value never proves equivalence; this bound can.
    """
    wins, losses = _binary(rows, name, "paired_difference")
    n, confidence = len(rows), spec["confidence"]
    z = normal_quantile(confidence)
    estimate = (wins - losses) / n
    lower = -1.0 if losses == n else _invert(lambda delta: paired_score(wins, losses, n, delta) > z, -1.0, estimate)
    return lower, {"statistic": "paired_difference", "value": estimate, "bound": lower, "confidence": confidence,
                   "candidate_wins": wins, "candidate_losses": losses, "pairs": n, "noise": 0.0}


def paired_score(wins, losses, n, delta):
    """Score statistic for H0: P(candidate right) - P(baseline right) = delta on n pairs, with
    the restricted maximum-likelihood estimate of the loss-cell probability (closed form)."""
    a, b = 2 * n, -(wins + losses) + (2 * n - wins + losses) * delta
    c = -losses * delta * (1 - delta)
    q = (-b + math.sqrt(max(b * b - 4 * a * c, 0.0))) / (2 * a)
    variance, excess = n * (2 * q + delta - delta * delta), wins - losses - n * delta
    if variance <= 0:
        return math.inf if excess > 0 else -math.inf if excess < 0 else 0.0
    return excess / math.sqrt(variance)


def _invert(above, low, high):
    """The boundary where a monotone condition stops holding, by bisection: above(low) is
    true and above(high) is false. Returns the side where it still holds (conservative)."""
    for _ in range(200):
        middle = (low + high) / 2
        if middle in (low, high):
            break
        low, high = (middle, high) if above(middle) else (low, middle)
    return low


def normal_quantile(p):
    """Standard normal quantile, to double precision, with no third-party dependency."""
    return _invert(lambda x: 0.5 * math.erfc(-x / math.sqrt(2)) < p, -40.0, 40.0)


def _incomplete_beta(a, b, x):
    """Regularized incomplete beta I_x(a, b) by Lentz's continued fraction."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    if x > (a + 1) / (a + b + 2):
        return 1.0 - _incomplete_beta(b, a, 1.0 - x)
    front = math.exp(a * math.log(x) + b * math.log1p(-x) + math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)) / a
    f, c, d = 1.0, 1.0, 0.0
    for i in range(1000):
        m = i // 2
        if i == 0:
            term = 1.0
        elif i % 2 == 0:
            term = m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m))
        else:
            term = -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1))
        d = 1.0 + term * d
        d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1.0 + term / c
        c = c if abs(c) > 1e-300 else 1e-300
        f *= c * d
        if abs(1.0 - c * d) < 1e-16:
            return front * (f - 1.0)
    raise ArithmeticError("incomplete beta did not converge")


def t_quantile(p, df):
    """Student-t quantile for p > 0.5, to double precision, with no third-party dependency."""
    if not 0.5 < p < 1 or df < 1:
        raise ValueError("t quantile needs 0.5 < p < 1 and at least one degree of freedom")
    tail = lambda t: 0.5 * _incomplete_beta(df / 2, 0.5, df / (df + t * t))
    high = 1.0
    while tail(high) > 1 - p:
        high *= 2
    return _invert(lambda t: tail(t) > 1 - p, 0.0, high)


BINARY = {"discordant_sign", "paired_difference"}
STATISTICS = {"ratio": _ratio, "ratio_bound": _ratio_bound, "discordant_sign": _discordant_sign,
              "paired_difference": _paired_difference}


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
        label = spec.get("statistic") if isinstance(spec, dict) else None
        statistic = STATISTICS.get(label)
        if statistic is None:
            raise ValueError("paired gate needs an explicit statistic (%s): %s"
                             % ("/".join(sorted(STATISTICS)), name))
        if PAIRED_REQUIRED.get(label, set()) - set(spec):
            raise ValueError("paired gate needs a declared confidence: " + name)
        if not set(rules[name]) & PAIRED_SIDES[label]:
            # Checked again here because a p-value judged with "min", or a lower bound judged
            # with "max", would pass exactly the candidates it should refuse.
            raise ValueError("paired gate %s cannot be judged with %s" % (name, "/".join(sorted(rules[name]))))
        rows, need = (metrics.get("pairs") or {}).get(name), spec.get("min_pairs", 3)
        if not isinstance(rows, list) or len(rows) < need:
            raise ValueError("paired gate needs at least %d same-job pairs: %s" % (need, name))
        values[name], details[name] = statistic(rows, spec, rules[name], name)
    return values, details


def _better(candidate_val, ref_val, direction, min_relative_gain=0.0):
    scale = abs(ref_val) if ref_val != 0 else 1.0
    margin = scale * float(min_relative_gain)
    return (candidate_val < ref_val - margin) if direction == "min" else (candidate_val > ref_val + margin)


RATIO_STATISTICS = {"ratio", "ratio_bound"}


def _log_ratios(metrics, name):
    rows = (metrics.get("pairs") or {}).get(name) if isinstance(metrics, dict) else None
    if not isinstance(rows, list):
        raise ValueError("no raw pairs: " + name)
    return [math.log(r) for r in _ratios(rows, name)]


def compare_to(task, spec, metrics, other, confidence):
    """Does the challenger (these metrics) beat another candidate's stored measurement?

    For a metric that is a paired ratio gate both measurements keep their raw pairs, each against
    the same baseline in its own job. The challenger/other ratio is estimated from the two samples of
    log pair ratios, and the challenger is promoted when that estimate shows at least
    `min_relative_gain` AND a one-sided Welch bound at `confidence` shows it is better at all. V0.4
    compared the two candidates' gate values (each already an upper bound) directly: with no margin an
    identical kernel was promoted 45-67% of the time, and a 5% margin both promoted an identical kernel
    up to 17% of the time and refused a real 3% gain 92% of the time.
    Without raw pairs the stored values are compared with the margin, as before, and the record says so.
    """
    metric, direction, gain = spec["metric"], spec["direction"], spec.get("min_relative_gain", 0.0)
    paired = (task["acceptance"].get("paired") or {}).get(metric)
    if isinstance(paired, dict) and paired.get("statistic") in RATIO_STATISTICS:
        try:
            mine, theirs = _log_ratios(metrics, metric), _log_ratios(other["measurement"], metric)
        except (ValueError, TypeError, KeyError):
            mine = theirs = None
        if mine and theirs and len(mine) >= 2 and len(theirs) >= 2:
            n, m = len(mine), len(theirs)
            mean_n, mean_m = sum(mine) / n, sum(theirs) / m
            var_n = sum((v - mean_n) ** 2 for v in mine) / (n - 1) / n
            var_m = sum((v - mean_m) ** 2 for v in theirs) / (m - 1) / m
            se = math.sqrt(var_n + var_m)
            df = ((var_n + var_m) ** 2 / (var_n ** 2 / (n - 1) + var_m ** 2 / (m - 1))
                  if var_n + var_m > 0 else n + m - 2)
            half = t_quantile(confidence, max(1.0, df)) * se
            difference = mean_n - mean_m
            ratio = math.exp(difference)
            bound = math.exp(difference + half) if direction == "min" else math.exp(difference - half)
            estimate = 1 - ratio if direction == "min" else ratio - 1
            better = bound < 1 if direction == "min" else bound > 1
            return better and estimate >= gain, {
                "comparison": "welch_log_ratio", "against": other["candidate"], "ratio": ratio,
                "bound": bound, "confidence": confidence, "df": df, "pairs": [n, m], "estimated_gain": estimate,
                "min_relative_gain": gain}
    current = metrics[metric]
    return _better(current, other["value"], direction, gain), {
        "comparison": "values", "against": other["candidate"], "value": current, "other": other["value"],
        "min_relative_gain": gain,
        "note": "no raw ratio pairs for this metric: the margin is the only protection against measurement noise"}


def _prior(task, phase, metric, campaign_root, candidate_id):
    """Closed candidates' verified records of this phase: (passed or not promoted, accepted, ignored)."""
    gate = phase + "_gate"
    folder = Path(campaign_root) / "candidates"
    passed, accepted, ignored = [], [], []
    if not folder.is_dir():
        return passed, accepted, ignored
    task_sha = digest(Path(campaign_root) / "task.json")
    for path in sorted(folder.iterdir()):
        if not path.is_dir() or path.name == candidate_id or not (path / "outcome.json").is_file():
            continue
        checked = records.check_gate(campaign_root, path.name, gate, task=task, task_sha=task_sha)
        if checked["ok"] is not True:
            if checked["ok"] is False:
                # A record the framework's own receipts contradict never becomes a cutoff or an incumbent.
                ignored.append({"candidate": path.name, "reason": checked["reason"]})
            continue
        try:
            outcome = json.loads((path / "outcome.json").read_text())
            value = json.loads((path / (gate + ".json")).read_text())
            number = ((value.get("gates") or {}).get(metric) or {}).get("value")
            measurement = json.loads((path / (OUTPUTS[phase] + ".json")).read_text())
        except (OSError, ValueError, AttributeError):
            continue
        if type(number) not in (int, float) or not math.isfinite(number):
            continue
        entry = {"candidate": path.name, "value": float(number), "measurement": measurement}
        if value.get("passed") is True or value.get("category") == NOT_PROMOTED:
            passed.append(entry)
        if outcome.get("accepted") is True:
            accepted.append(entry)
    return passed, accepted, ignored


def against_incumbent(task, spec, metrics, incumbent, confidence):
    """Promotion from pairs timed in this job: the challenger against the incumbent, interleaved.

    On a shared GPU the load changes between jobs and moves the challenger/baseline ratio itself (in the
    V0.4.1 measurements by about 35% within half a minute), which no statistic of a single job's pairs can
    see. Timing challenger and incumbent in the same pairs puts both under the same load."""
    metric, gain = spec["metric"], spec.get("min_relative_gain", 0.0)
    name = metric + "@incumbent"
    try:
        logs = _log_ratios(metrics, name)
    except (ValueError, TypeError):
        return None, {"comparison": "same_job", "against": incumbent,
                      "reason": "the tool did not report pairs[%s] (challenger timed against {incumbent})" % name}
    if len(logs) < 3:
        return None, {"comparison": "same_job", "against": incumbent, "reason": "fewer than 3 pairs in pairs[%s]" % name}
    n = len(logs)
    mean = sum(logs) / n
    spread = math.sqrt(sum((v - mean) ** 2 for v in logs) / (n - 1))
    ratio, bound = math.exp(mean), math.exp(mean + t_quantile(confidence, n - 1) * spread / math.sqrt(n))
    return bound < 1 and 1 - ratio >= gain, {
        "comparison": "same_job", "against": incumbent, "ratio": ratio, "bound": bound, "confidence": confidence,
        "pairs": n, "estimated_gain": 1 - ratio, "min_relative_gain": gain}


def check_promotion(task, phase, metrics, campaign_root, candidate_id, incumbent_id=None):
    """Evaluate tiered funnel promotion rules (top_k and/or beats_incumbent) against closed candidates.

    Every promotion record names the rule that decided it (`rule`) and on what (`basis`): `compared` (the
    comparison's evidence is in the record), `no_incumbent` (beats_incumbent with no accepted candidate yet) or
    `fewer_than_top_k` (fewer than top_k candidates passed before this one). With both rules declared, the top_k
    result of a promoted candidate is kept under `top_k_check`. v0.4.0 wrote a promoted candidate as
    {"promoted": true, "value": v}, the same whether it had won a comparison or had nothing to be compared with.
    """
    spec = ((task.get("acceptance") or {}).get("promote") or {}).get(phase)
    if not spec or not campaign_root or not candidate_id:
        return None
    metric, direction = spec["metric"], spec["direction"]
    paired = (task["acceptance"].get("paired") or {}).get(metric)
    confidence = spec.get("confidence", paired.get("confidence", 0.95) if isinstance(paired, dict) else 0.95)
    current = metrics[metric]
    passed, accepted, ignored = _prior(task, phase, metric, campaign_root, candidate_id)
    extra = {"ignored_records": ignored} if ignored else {}
    head = {"metric": metric, "value": current}
    rank = (lambda entry: entry["value"]) if direction == "min" else (lambda entry: -entry["value"])
    top_k = spec.get("top_k")
    top_k_check = None
    if top_k is not None:
        if len(passed) >= top_k:
            cutoff = sorted(passed, key=rank)[top_k - 1]
            promoted, evidence = compare_to(task, spec, metrics, cutoff, confidence)
            if not promoted:
                return {"passed": False, "category": NOT_PROMOTED,
                        "promotion": {**head, "rule": "top_k", "basis": "compared", "top_k": top_k,
                                      "cutoff": cutoff["value"], **evidence, **extra},
                        "reason": "funnel promotion stopped: %s did not beat the top_%d cutoff (%s)"
                                  % (metric, top_k, _said(evidence))}
            top_k_check = {"rule": "top_k", "basis": "compared", "top_k": top_k, "cutoff": cutoff["value"], **evidence}
        else:
            top_k_check = {"rule": "top_k", "basis": "fewer_than_top_k", "top_k": top_k, "passed_before": len(passed)}
    if spec.get("beats_incumbent") is not True:
        return {"passed": True, "promotion": {**head, "promoted": True, **(top_k_check or {}), **extra}}
    also = {"top_k_check": top_k_check} if top_k_check else {}
    same = same_job(task, phase)
    if same and incumbent_id:
        promoted, evidence = against_incumbent(task, spec, metrics, incumbent_id, confidence)
        if promoted is None:
            return {"passed": False, "category": "E_MEASUREMENT", "promotion": {"metric": metric, **evidence, **extra},
                    "reason": evidence["reason"]}
        if not promoted:
            return {"passed": False, "category": NOT_PROMOTED,
                    "promotion": {**head, "rule": "beats_incumbent", "basis": "compared", **evidence, **extra},
                    "reason": "funnel promotion stopped: %s did not beat incumbent %s timed in the same job (%s)"
                              % (metric, incumbent_id, _said(evidence))}
        return {"passed": True, "promotion": {**head, "promoted": True, "rule": "beats_incumbent", "basis": "compared",
                                              **evidence, **also, **extra}}
    if accepted:
        incumbent = sorted(accepted, key=rank)[0]
        promoted, evidence = compare_to(task, spec, metrics, incumbent, confidence)
        # Same-job timing was asked for, but no incumbent was pinned when this candidate's stages were planned
        # (one was accepted after that): the record says it was compared across jobs instead.
        unavailable = ({"same_job_unavailable": "no incumbent was pinned when this candidate's stages were planned, "
                                                "so it was compared with %s across jobs" % incumbent["candidate"]}
                       if same else {})
        if not promoted:
            return {"passed": False, "category": NOT_PROMOTED,
                    "promotion": {**head, "rule": "beats_incumbent", "basis": "compared",
                                  "incumbent": incumbent["value"], **evidence, **unavailable, **extra},
                    "reason": "funnel promotion stopped: %s did not beat incumbent %s (%s)"
                              % (metric, incumbent["candidate"], _said(evidence))}
        return {"passed": True, "promotion": {**head, "promoted": True, "rule": "beats_incumbent", "basis": "compared",
                                              "incumbent": incumbent["value"], **evidence, **unavailable, **also,
                                              **extra}}
    return {"passed": True, "promotion": {**head, "promoted": True, "rule": "beats_incumbent", "basis": "no_incumbent",
                                          "incumbent": None, **also, **extra}}


WALL_FIELD = "measurement_wall_s"


def measurement_budget(metrics, paired=None, promotion=None):
    """What one gate decision spent on measurement, from the measurement it read (v0.5.1).

    pairs               for every pair series the decision used (each paired gate's, and METRIC@incumbent when the
                        challenger was timed against the incumbent in the same job), the rows that carry a value on
                        each side; in an @incumbent series the baseline side is the incumbent
    other_job           a comparison across jobs also read another candidate's stored pairs: whose, and how many
                        (spent by that candidate's job, not by this one)
    measurement_wall_s  the seconds the measuring tool reports it spent measuring, when it reports them
                        (oak_forge.timing writes this field)
    The gate stage adds `job_s`, the execution seconds of the job that wrote the measurement as the candidate's
    runtime recorded them (records.job_seconds). records.check_gate recomputes all of it, so a record that states
    another budget is contradicted like one that states another gate value.
    """
    table = metrics.get("pairs") if isinstance(metrics, dict) else None
    table = table if isinstance(table, dict) else {}
    promotion = promotion if isinstance(promotion, dict) else {}
    names = list(paired or {})
    if promotion.get("comparison") == "same_job" and isinstance(promotion.get("metric"), str):
        names.append(promotion["metric"] + "@incumbent")
    pairs = {}
    for name in names:
        rows = table.get(name)
        rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
        pairs[name] = {"incumbent" if name.endswith("@incumbent") else "baseline":
                       sum(row.get("baseline") is not None for row in rows),
                       "candidate": sum(row.get("candidate") is not None for row in rows)}
    budget = {"pairs": pairs}
    counted = promotion.get("pairs")
    if promotion.get("comparison") == "welch_log_ratio" and isinstance(counted, list) and len(counted) == 2:
        budget["other_job"] = {"candidate": promotion.get("against"), "pairs": counted[1]}
    wall = metrics.get(WALL_FIELD) if isinstance(metrics, dict) else None
    if type(wall) in (int, float) and math.isfinite(wall) and wall >= 0:
        budget[WALL_FIELD] = wall
    return budget


def _said(evidence):
    if evidence["comparison"] in ("welch_log_ratio", "same_job"):
        return ("estimated gain %.4g, needed %.4g; %.0f%% one-sided bound on the challenger/%s ratio %.4g, "
                "which must also show a gain" % (evidence["estimated_gain"], evidence["min_relative_gain"],
                                                 100 * evidence["confidence"], evidence["against"], evidence["bound"]))
    return "%.6g against %.6g with margin %.4g" % (evidence["value"], evidence["other"], evidence["min_relative_gain"])


def assess(task, phase, metrics, reference=None, *, campaign_root=None, candidate_id=None, incumbent_id=None):
    if metrics.get("measurement_source") != task["scope"]:
        return {"passed": False, "category": "E_MEASUREMENT", "reason": "measurement scope mismatch"}
    if metrics.get("protocol_sha256") != sha(task["measurement_protocol"]):
        return {"passed": False, "category": "E_MEASUREMENT", "reason": "measurement protocol identity mismatch"}
    if phase == "inventory":
        platform = adapter(task)
        mismatches = [key for key in platform["identity"] if metrics.get(key) != task["target"].get(key)]
        mismatches += [key for key, field in platform["equal"].items() if metrics.get(key) != task["target"].get(field)]
        # Compared only when the target names them (a task may pin one particular GPU, or a driver).
        mismatches += [key for key in platform.get("optional_identity", [])
                       if task["target"].get(key) not in (None, "") and metrics.get(key) != task["target"][key]]
        # Facts that must be empty: another process on the device shares its memory and its timing.
        unclean = {key: metrics.get(key) for key in platform.get("clean", []) if metrics.get(key) != []}
        mismatches += list(unclean)
        return {"passed": not mismatches, "category": None if not mismatches else "E_PLATFORM",
                "mismatches": mismatches, **({"unclean": unclean} if unclean else {}),
                "reason": "compare actual inventory to frozen target, not connection nickname"}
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
    promotion = None
    if result["accepted"]:
        promo = (check_promotion(task, phase, metrics, campaign_root, candidate_id, incumbent_id)
                 if phase != "evaluate" else None)
        if promo and not promo["passed"]:
            return {"passed": False, "category": promo["category"], "gates": result["gates"], "failed_gates": [],
                    "promotion": promo["promotion"],
                    **({"paired": paired} if paired else {}), **({"calibrated": calibration} if calibration else {}),
                    "budget": measurement_budget(metrics, paired, promo["promotion"]),
                    "reason": promo["reason"]}
        promotion = promo["promotion"] if promo else None
        category = None
    elif phase == "evaluate":
        category = "E_FINAL_ACCEPTANCE"
    else:
        category = public[failed[0]]["category"]  # gates are ordered; the first failure names the class
    return {"passed": result["accepted"], "category": category, "gates": result["gates"], "failed_gates": failed,
            **({"promotion": promotion} if promotion else {}),
            **({"paired": paired} if paired else {}), **({"calibrated": calibration} if calibration else {}),
            "budget": measurement_budget(metrics, paired, promotion),
            "reason": "public development gate; independent final evaluation remains separate"}


def final_verdict(task, reported, workspace=None):
    """The one computation of a final verdict from what the evaluator published.

    The workflow writes it into the evaluation receipt when the evaluator exits cleanly, and
    the campaign calls it again when the evaluator exited non-zero after publishing. Both read
    the same validated, framework-computed gate values (paired statistics included), so a
    crash after an accepting measurement can never be read as a rejection.
    """
    verdict = assess(task, "evaluate", reported)
    platform = adapter(task) or {}
    wrong = [key for key in platform.get("identity", []) if reported.get(key) != task["target"].get(key)]
    # Settings of the measuring process the target fixes (cuda-gpu: allow_tf32), when it names them.
    wrong += [key for key in platform.get("final_identity", [])
              if key in task["target"] and reported.get(key) != task["target"][key]]
    if wrong and verdict.get("category") != "E_MEASUREMENT":
        # A verdict is about one platform. The evaluator states which one it measured on, and a
        # statement that is missing or names another platform is no verdict about the target.
        verdict = {"passed": False, "category": "E_MEASUREMENT",
                   "reason": "final measurement does not identify the frozen target: " + ", ".join(wrong)}
    if workspace is not None and verdict.get("category") != "E_MEASUREMENT":
        try:
            verify_evidence(task, reported, workspace)
        except (ValueError, KeyError, OSError, TypeError) as error:
            verdict = {"passed": False, "category": "E_MEASUREMENT", "reason": str(error)}
    return verdict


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


def frozen_inputs(workspace):
    """SHA256 of the files a candidate workflow pins as inputs (the task's own kit, reference and tools):
    the source review does not follow imports into them."""
    try:
        plan = json.loads((Path(workspace) / "workflow.json").read_text())
        return {item["sha256"] for stage in plan.get("stages", []) for item in stage.get("inputs", [])
                if isinstance(item, dict) and "sha256" in item}
    except (OSError, ValueError, TypeError, AttributeError):
        return set()


def assess_implementation(task, implementation, workspace, sources=(), proposal=None):
    """The implement gate: how the change is written and reported, not whether it is right."""
    return discipline.inspect(task, implementation, workspace, sources, known_terms(task, proposal),
                              skip=frozen_inputs(workspace))


workflow.register_domain_hooks("infra", {
    "outputs": OUTPUTS,
    "verify_evidence": verify_evidence,
    "final_verdict": final_verdict,
    "adapter": adapter,
})


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--phase", choices=["inventory", "implement", "public_quality", "public_performance"], required=True)
    p.add_argument("--source", action="append", default=[], help="implement stage output to review when it is source")
    p.add_argument("--task", type=Path, required=True)
    p.add_argument("--metrics", type=Path, required=True)
    p.add_argument("--feedback", type=Path, required=True)
    p.add_argument("--reference", type=Path, help="reference phase output, for calibrated public gates")
    p.add_argument("--campaign", type=Path, help="campaign root, for tiered funnel promotion gates")
    p.add_argument("--incumbent", help="the accepted candidate this one was timed against in the same job")
    a = p.parse_args()
    task, metrics = json.loads(a.task.read_text()), json.loads(a.metrics.read_text())
    # Campaign-level shared phases run before any candidate and carry no proposal.
    proposal = a.feedback.parent / "proposal.json"
    proposal = json.loads(proposal.read_text()) if proposal.exists() else None
    cand_id = proposal["id"] if proposal else None
    if a.phase == "implement":
        result = assess_implementation(task, metrics, a.feedback.parent, a.source, proposal)
    else:
        try:
            result = assess(task, a.phase, metrics, json.loads(a.reference.read_text()) if a.reference else None,
                            campaign_root=a.campaign, candidate_id=cand_id, incumbent_id=a.incumbent)
        except (OSError, ValueError) as error:
            result = {"passed": False, "category": "E_MEASUREMENT", "reason": "reference output unreadable: " + str(error)}
        try:
            verify_evidence(task, metrics, a.feedback.parent)
        except (ValueError, KeyError, OSError) as error:
            result = {"passed": False, "category": "E_MEASUREMENT", "reason": str(error)}
        seconds = records.job_seconds(a.feedback.parent, a.phase) if "budget" in result else None
        if seconds is not None:
            result["budget"]["job_s"] = seconds
    result.update(schema_version=1, phase=a.phase, task_sha256=digest(a.task),
                  measurements_sha256=digest(a.metrics),
                  candidate_id=proposal["id"] if proposal else None)
    atomic_json(a.feedback.resolve(), result)
    print(json.dumps(result))
    raise SystemExit(0 if result["passed"] else 1)


if __name__ == "__main__":
    main()
