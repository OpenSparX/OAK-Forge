"""Is a stored gate record the one the framework wrote?

Everything that reads a candidate's public gate records after the stage that wrote them (the
project leaderboard, promotion, early stopping, `infra status`) asks here first. A record counts
only when it matches what the framework itself recorded at the time:

- the measurement it was computed from is the one in that phase's stage receipt and in the
  candidate's runtime ledger, and the record names that measurement, the frozen task and the
  candidate;
- the record's own bytes are in the gate stage's receipt and the runtime ledger (a gate that
  passed), or in the candidate's outcome, whose bytes are in the campaign's archived lineage (a
  gate that failed and closed the candidate);
- the gate values it states follow from the measurement: the framework recomputes them,
  paired statistics included.

In the V0.4 study an edited `public_performance_gate.json` moved the slowest candidate to the top
of the leaderboard with `integrity: None`. This makes such an edit visible. It is not a boundary
against someone who rewrites a record, its receipt, the runtime ledger and the archived outcome
together under the same account; a gate service running as another user is that boundary.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import sqlite3
import urllib.parse

from . import infra
from .runtime.kernel import digest

GATE_PHASE = {"public_quality_gate": "public_quality", "public_performance_gate": "public_performance"}


def _read(path):
    return json.loads(Path(path).read_text())


def _bad(reason):
    return {"ok": False, "reason": reason}


def _outputs(receipt_path):
    return {str(Path(item["path"]).resolve()): item["sha256"] for item in _read(receipt_path)["outputs"]}


def ledger(folder):
    """{path: {sha256, ...}} of every output the candidate's runtime registered, or None without one."""
    path = Path(folder) / "runtime" / "state.sqlite"
    if not path.is_file():
        return None
    try:
        db = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(str(path)), uri=True, timeout=10)
        try:
            rows = db.execute("SELECT path, sha256 FROM artifacts").fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return None
    found = {}
    for name, sha in rows:
        found.setdefault(str(Path(name).resolve()), set()).add(sha)
    return found


def job_seconds(folder, phase):
    """Execution seconds of the job that wrote this phase's measurement, as the candidate's runtime recorded
    them (the job named by the phase's stage receipt), or None when there is no such record."""
    try:
        job_id = _read(Path(folder) / "receipts" / (phase + ".json"))["job_id"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    path = Path(folder) / "runtime" / "state.sqlite"
    if not path.is_file():
        return None
    try:
        db = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(str(path)), uri=True, timeout=10)
        try:
            row = db.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
        finally:
            db.close()
        seconds = json.loads(row[0]).get("execution_s")
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return None
    return float(seconds) if type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0 else None


def archived_outcome(campaign_root, candidate_id):
    """The candidate's outcome when its bytes are the archived ones; None if it has none or was never
    archived; False if it differs from its archived copy."""
    path = Path(campaign_root) / "candidates" / candidate_id / "outcome.json"
    if not path.is_file():
        return None
    lineage = (Path(campaign_root) / "artifacts" / "lineage"
               / (hashlib.sha256(candidate_id.encode()).hexdigest() + ".json"))
    try:
        record = _read(lineage)
    except (OSError, ValueError):
        return None
    try:
        actual = digest(path)
        stored = Path(campaign_root) / "artifacts" / "objects" / record["sha256"][:2] / record["sha256"]
        if actual != record["sha256"] or not stored.is_file() or digest(stored) != actual:
            return False
        return _read(path)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def recomputed(task, phase, measurements):
    """The gate values the framework computes from a measurement, and the paired details."""
    from .infra_gate import resolve_pairs  # infra_gate imports this module
    rules = {name: spec["rule"] for name, spec in infra.public_gates(task, phase).items()}
    values, details = resolve_pairs(task, measurements, rules)
    return {name: values[name] for name in rules if name in values}, details


def _same(a, b):
    if type(a) in (int, float) and type(b) in (int, float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    return a == b


def check_gate(campaign_root, candidate_id, gate, *, task=None, task_sha=None):
    """{"ok": True, "anchored": ...} when the record checks out, {"ok": False, "reason"} when something the
    framework recorded contradicts it, {"ok": None, "reason"} when there is no record to check."""
    root = Path(campaign_root)
    folder, phase = root / "candidates" / candidate_id, GATE_PHASE[gate]
    feedback, measurement = folder / (gate + ".json"), folder / (infra.OUTPUTS[phase] + ".json")
    if not feedback.is_file():
        return {"ok": None, "reason": "no gate record"}
    try:
        task = task if task is not None else _read(root / "task.json")
        task_sha = task_sha or digest(root / "task.json")
        value, fsha = _read(feedback), digest(feedback)
        msha = digest(measurement) if measurement.is_file() else None
    except (OSError, ValueError):
        return _bad("the gate record or the task is unreadable")
    if not isinstance(value, dict) or value.get("task_sha256") != task_sha or value.get("candidate_id") != candidate_id:
        return _bad("the gate record names another task or candidate")
    if msha is None or value.get("measurements_sha256") != msha:
        return _bad("the measurement is not the one the gate read")
    known = ledger(folder)
    if known is None:
        # Every candidate workflow keeps one; a record without it cannot be tied to the jobs that wrote it.
        return _bad("the candidate's runtime ledger is missing")
    path_m, path_f = str(measurement.resolve()), str(feedback.resolve())
    try:
        if _outputs(folder / "receipts" / (phase + ".json")).get(path_m) != msha:
            return _bad("the measurement differs from its stage receipt")
    except (OSError, ValueError, KeyError, TypeError):
        return _bad("the measurement has no readable stage receipt")
    if msha not in known.get(path_m, ()):
        return _bad("the measurement is not in the runtime ledger")
    receipt = folder / "receipts" / (gate + ".json")
    if receipt.is_file():
        try:
            if _outputs(receipt).get(path_f) != fsha:
                return _bad("the gate record differs from its stage receipt")
        except (OSError, ValueError, KeyError, TypeError):
            return _bad("the gate receipt is unreadable")
        if fsha not in known.get(path_f, ()):
            return _bad("the gate record is not in the runtime ledger")
        anchored = "receipt"
    else:
        # A gate that failed published no receipt; a candidate it closed recorded the record's hash.
        outcome = archived_outcome(root, candidate_id)
        if outcome is False:
            return _bad("the outcome differs from its archived copy")
        public = (outcome or {}).get("public_feedback") or {}
        if public and (str(Path(public.get("path", "")).resolve()) != path_f or public.get("sha256") != fsha):
            return _bad("the gate record differs from the one the outcome recorded")
        anchored = "outcome" if public else "measurement"
    stored = {name: item.get("value") for name, item in (value.get("gates") or {}).items() if isinstance(item, dict)}
    details = None
    if stored or value.get("paired"):
        try:
            values, details = recomputed(task, phase, _read(measurement))
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return _bad("the gate values do not follow from the measurement")
        for name, number in stored.items():
            if name in values and not _same(number, values[name]):
                return _bad("gate value %s does not follow from the measurement" % name)
        for name, item in (value.get("paired") or {}).items():
            if not isinstance(item, dict) or name not in details or not _same(item.get("value"), details[name].get("value")):
                return _bad("paired value %s does not follow from the measurement" % name)
    if "budget" in value:
        # v0.5.1 records state what the decision spent on measurement; records written before it have no budget.
        reason = _budget_reason(value, folder, phase, measurement, details)
        if reason:
            return _bad(reason)
    return {"ok": True, "anchored": anchored}


def _budget_reason(value, folder, phase, measurement, details):
    """Why a record's measurement budget does not follow from its measurement and runtime record, or None.
    The paired series are the ones the framework recomputed (`details`), else the ones the record names."""
    from .infra_gate import WALL_FIELD, measurement_budget  # infra_gate imports this module
    budget = value["budget"]
    try:
        again = measurement_budget(_read(measurement), details if details is not None else value.get("paired") or {},
                                   value.get("promotion"))
    except (OSError, ValueError, TypeError, AttributeError):
        return "the measurement budget does not follow from the measurement"
    if (not isinstance(budget, dict) or budget.get("pairs") != again["pairs"]
            or budget.get("other_job") != again.get("other_job")
            or not _same(budget.get(WALL_FIELD), again.get(WALL_FIELD))):
        return "the measurement budget does not follow from the measurement"
    if "job_s" in budget and not _same(budget["job_s"], job_seconds(folder, phase)):
        return "the measurement budget's job time differs from the candidate's runtime record"
    return None


def check_candidate(campaign_root, candidate_id, *, task=None, task_sha=None):
    """Every public gate record of one candidate: {"ok": True|False|None, "gates": {...}, "reason"?}."""
    root = Path(campaign_root)
    task = task if task is not None else _read(root / "task.json")
    task_sha = task_sha or digest(root / "task.json")
    gates = {gate: check_gate(root, candidate_id, gate, task=task, task_sha=task_sha) for gate in GATE_PHASE}
    if archived_outcome(root, candidate_id) is False:
        return {"ok": False, "reason": "the outcome differs from its archived copy", "gates": gates}
    bad = [(gate, item) for gate, item in gates.items() if item["ok"] is False]
    if bad:
        return {"ok": False, "reason": "%s: %s" % (bad[0][0], bad[0][1]["reason"]), "gates": gates}
    present = [item for item in gates.values() if item["ok"] is not None]
    return {"ok": True if present else None, "gates": gates}


def contradictions(campaign_root):
    """Candidates of a campaign whose stored records contradict what the framework recorded."""
    root = Path(campaign_root)
    folder = root / "candidates"
    if not folder.is_dir():
        return []
    try:
        task, task_sha = _read(root / "task.json"), digest(root / "task.json")
    except (OSError, ValueError):
        return [{"candidate": None, "reason": "the frozen task is unreadable"}]
    found = []
    for path in sorted(folder.iterdir()):
        if path.is_dir() and (path / "proposal.json").exists():
            result = check_candidate(root, path.name, task=task, task_sha=task_sha)
            if result["ok"] is False:
                found.append({"candidate": path.name, "reason": result["reason"]})
    return found
