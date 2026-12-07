"""Test helper: write a closed candidate's public-performance records the way the framework does.

The measurement, the gate record computed from it by infra_gate.assess, the stage receipts, the runtime
ledger rows and the archived outcome, so that records.check_gate accepts them. Tests of the index,
promotion and early stopping use it where they used to write bare gate files (V0.4.1 ignores a record
nothing the framework wrote vouches for). `tamper` then edits one record the way MB3 did.
"""
import json
from pathlib import Path
import sqlite3

from oak_forge import infra, infra_gate
from oak_forge.artifacts import ArtifactStore
from oak_forge.runtime.kernel import atomic_json, digest, sha


def _receipt(folder, stage, path):
    atomic_json(folder / "receipts" / (stage + ".json"),
                {"outputs": [{"id": stage, "path": str(Path(path).resolve()), "sha256": digest(path)}]})


def _ledger(folder, paths):
    db = sqlite3.connect(str(folder / "runtime" / "state.sqlite"))
    try:
        db.execute("CREATE TABLE IF NOT EXISTS artifacts(path TEXT, sha256 TEXT)")
        db.executemany("INSERT INTO artifacts VALUES (?, ?)", [(str(Path(p).resolve()), digest(p)) for p in paths])
        db.commit()
    finally:
        db.close()


def seal(campaign, cid, values, *, sequence, accepted=False, category=None, pairs=None, proposal=None):
    """A closed candidate whose public_performance measurement is `values` (plus raw `pairs`)."""
    root, task = campaign.root, campaign.frozen["task"]
    folder = root / "candidates" / cid
    for sub in ("receipts", "runtime"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    atomic_json(folder / "proposal.json", proposal or {"id": cid, "hypothesis": "h-" + cid, "technique": "t",
                                                       "parameters": {}})
    measurement = folder / (infra.OUTPUTS["public_performance"] + ".json")
    atomic_json(measurement, {"measurement_source": task["scope"], "protocol_sha256": sha(task["measurement_protocol"]),
                              **values, **({"pairs": pairs} if pairs else {})})
    verdict = infra_gate.assess(task, "public_performance", json.loads(measurement.read_text()))
    if category is not None:
        verdict.update(passed=False, category=category)
    verdict.update(schema_version=1, phase="public_performance", task_sha256=digest(root / "task.json"),
                   measurements_sha256=digest(measurement), candidate_id=cid)
    gate = folder / "public_performance_gate.json"
    atomic_json(gate, verdict)
    _receipt(folder, "public_performance", measurement)
    written = [measurement]
    if verdict["passed"]:
        _receipt(folder, "public_performance_gate", gate)  # a failed gate publishes no receipt
        written.append(gate)
    _ledger(folder, written)
    outcome = {"candidate_id": cid, "sequence": sequence, "accepted": accepted, "closed_at": 0.0, "rounds": 1,
               "public": {"gates_passed": 1 if verdict["passed"] else 0}}
    if not accepted:
        outcome.update(category=category or verdict.get("category"), automatic_replan=True)
        if not verdict["passed"]:
            outcome["public_feedback"] = {"path": str(gate), "sha256": digest(gate)}
    atomic_json(folder / "outcome.json", outcome)
    ArtifactStore(root / "artifacts").put(folder / "outcome.json", cid, {"campaign_sha256": campaign.identity})
    return folder


def tamper(campaign, cid, metric, value):
    """Rewrite one stored gate value, as the run user can (MB3 in the V0.4 study)."""
    gate = campaign.root / "candidates" / cid / "public_performance_gate.json"
    record = json.loads(gate.read_text())
    record["gates"][metric]["value"] = value
    gate.write_text(json.dumps(record))


def register(campaign, proposals):
    """Put proposals in the campaign registry, as infra propose would, so the digest lists them."""
    atomic_json(campaign.root / "registry.json", {"proposals": proposals})
    atomic_json(campaign.root / "registry-freeze.json", {"sha256": digest(campaign.root / "registry.json")})
