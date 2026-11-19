"""User-authored goal revisions and quiet status polling."""
import hashlib
import json
from pathlib import Path

from .acceptance import check
from .runtime.kernel import digest

STALE = {"status": "needs_review", "category": "E_STALE_GOAL", "accepted": False,
         "reason": "active goal changed or is unavailable; review and freeze a new workspace"}


def bind(path):
    path = Path(path).absolute()
    raw = path.read_bytes()
    goal = json.loads(raw)
    if (not isinstance(goal, dict) or type(goal.get("revision")) is not int or goal["revision"] < 1
            or not isinstance(goal.get("goal"), str) or not goal["goal"].strip()
            or not isinstance(goal.get("constraints"), list)
            or any(not isinstance(item, str) or not item.strip() for item in goal["constraints"])):
        raise ValueError("goal contract needs a positive revision, goal and constraints array")
    requirements = goal.get("requirements")
    if not isinstance(requirements, dict) or not requirements:
        raise ValueError("goal contract needs nonempty requirements")
    for key, item in requirements.items():
        if (not key.strip() or not isinstance(item, dict)
                or any(not isinstance(item.get(field), str) or not item[field].strip()
                       for field in ("description", "stage", "gate"))):
            raise ValueError("each requirement needs a description, evaluator stage and gate")
        check({"gates": {item["gate"]: item.get("rule")}}, {})
    return {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "contract": goal}


def current(binding):
    if binding is None:
        return True
    try:
        return digest(binding["path"]) == binding["sha256"]
    except OSError:
        return False


def validate_advances(contract, ids):
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(key, str) or key not in contract["requirements"] for key in ids)
            or len(ids) != len(set(ids))):
        raise ValueError("advances must list unique requirement IDs from the bound goal")


def validate_stages(binding, stages, external=()):
    """`external` names stages run once by a pinned upstream workflow, such as shared Infra phases."""
    contract = binding["contract"]
    requirements = contract["requirements"]
    advances = contract.get("stages")
    by_id = {stage["id"]: stage for stage in stages}
    if not isinstance(advances, dict) or advances.keys() != by_id.keys() | set(external):
        raise ValueError("goal contract stages must match the workflow stages")
    for ids in advances.values():
        validate_advances(contract, ids)
    for key, requirement in requirements.items():
        stage_id, gate = requirement["stage"], requirement["gate"]
        stage = by_id.get(stage_id, {})
        rule = stage.get("acceptance", {}).get("contract", {}).get("gates", {}).get(gate)
        if (stage.get("role") != "evaluator" or key not in advances[stage_id]
                or json.dumps(rule, sort_keys=True) != json.dumps(requirement["rule"], sort_keys=True)):
            raise ValueError("requirement has no matching frozen evaluator gate: " + key)


def identity(binding):
    return {"revision": binding["contract"]["revision"], "sha256": binding["sha256"],
            "path": binding["path"], "current": current(binding)}


def observe(snapshot, since=""):
    """Project only states that call for a decision. The cursor belongs to the caller."""
    status = snapshot["status"]
    coordinator = snapshot.get("coordinator", {})
    if status in {"not_started", "running"}:
        event = ("coordinator_lost" if coordinator.get("recorded_state") == "running"
                 and coordinator.get("alive") is False else None)
    else:
        event = status
    projection = {key: snapshot[key] for key in ("workflow_sha256", "campaign_sha256", "goal")
                  if key in snapshot}
    projection["event"] = event
    if event:
        for key in ("category", "reason", "failed_stages", "active_candidate", "last_candidate",
                    "accepted_candidate", "accepted", "open_requirements", "failure_class", "phase",
                    "closed_by"):
            if key in snapshot:
                projection[key] = snapshot[key]
    cursor = hashlib.sha256(json.dumps(projection, sort_keys=True).encode()).hexdigest()
    return {**projection, "cursor": cursor, "wake": event is not None and cursor != since}
