"""Frozen Infra optimization campaigns; public feedback drives bounded candidates."""
from __future__ import annotations

import fcntl
import json
from contextlib import contextmanager
from pathlib import Path
import sys
import time

from . import catalog, goal, infra
from .artifacts import ArtifactStore
from .infra_gate import assess
from .runtime.kernel import atomic_json, digest, owner, alive
from .workflow import Workflow


def read(path):
    return json.loads(path.read_text())


class Campaign:
    @classmethod
    def create(cls, project, directory):
        value = infra.load_project(project)
        if value["issues"]:
            raise ValueError("; ".join(value["issues"]))
        goal_path = value["project"].get("goal_contract")
        binding = goal.bind(value["root"] / goal_path) if goal_path is not None else None
        for proposal in value["hypotheses"]:
            infra.validate_proposal(proposal)
            if binding:
                goal.validate_advances(binding["contract"], proposal.get("advances"))
        if not value["hypotheses"] or len({p["id"] for p in value["hypotheses"]}) != len(value["hypotheses"]):
            raise ValueError("nonempty unique hypotheses required")
        root = Path(directory).resolve()
        if binding and Path(binding["path"]).resolve().is_relative_to(root):
            raise ValueError("active goal contract must be outside the campaign")
        root.mkdir(parents=True, exist_ok=False)
        pins = value["project_pins"] + catalog.pins(value["selection"]["selected"])
        tools = value["tools"]
        for spec in tools.values():
            for item in spec.get("inputs", []):
                item["path"] = str((value["root"] / item["path"]).resolve())
                actual = digest(item["path"])
                if item.get("sha256") and item["sha256"] != actual:
                    raise ValueError("tool input SHA mismatch")
                item["sha256"] = actual
                pins.append(item)
        for item in value["task"].get("assets", []):
            path = (value["root"] / item["path"]).resolve()
            pins.append({"path": str(path), "sha256": digest(path)})
        # Pin the installed framework implementation as well as project tools.
        for path in Path(__file__).parent.rglob("*.py"):
            pins.append({"path": str(path), "sha256": digest(path)})
        atomic_json(root / "task.json", value["task"])
        pins.append({"path": str(root / "task.json"), "sha256": digest(root / "task.json")})
        frozen = {"schema_version": 1, "created_at": time.time(), "project_root": str(value["root"]),
                  "task": value["task"], "tools": tools, "resources": value["project"].get("resources", {}),
                  "selection": value["selection"], "pins": pins}
        if binding:
            frozen["goal_binding"] = binding
        atomic_json(root / "campaign.json", frozen)
        atomic_json(root / "freeze.json", {"campaign_sha256": digest(root / "campaign.json")})
        atomic_json(root / "registry.json", {"proposals": value["hypotheses"]})
        atomic_json(root / "registry-freeze.json", {"sha256": digest(root / "registry.json")})
        return cls(root)

    def __init__(self, directory):
        self.root = Path(directory).resolve()
        self.frozen = read(self.root / "campaign.json")
        self.identity = read(self.root / "freeze.json")["campaign_sha256"]
        self.goal_binding = self.frozen.get("goal_binding")
        self.verify()

    def verify(self):
        if digest(self.root / "campaign.json") != self.identity:
            raise ValueError("frozen campaign drift")
        for pin in self.frozen["pins"]:
            if digest(pin["path"]) != pin["sha256"]:
                raise ValueError("campaign input drift: " + pin["path"])
        if digest(self.root / "registry.json") != read(self.root / "registry-freeze.json")["sha256"]:
            raise ValueError("proposal registry drift; use infra propose")

    def snapshot(self):
        self.verify()
        result = read(self.root / "result.json") if (self.root / "result.json").exists() else {"status": "not_started"}
        result.update(campaign=str(self.root), campaign_sha256=self.identity,
                      scope=self.frozen["task"]["scope"], budget=self.budget())
        if self.goal_binding:
            result["goal"] = goal.identity(self.goal_binding)
            result.setdefault("open_requirements", list(self.goal_binding["contract"]["requirements"]))
            if not result["goal"]["current"]:
                result.update(goal.STALE)
        coordinator = self.root / "coordinator.json"
        if coordinator.exists():
            record = read(coordinator)
            result["coordinator"] = {"recorded_state": record["state"],
                "alive": (record["state"] == "running" and alive(record["owner"])) if sys.platform == "linux" else None}
        return result

    def budget(self):
        task = self.frozen["task"]
        used = len(list((self.root / "candidates").glob("*/proposal.json")))
        return {"candidates_used": used, "max_candidates": task["budget"]["max_candidates"],
                "wall_seconds_remaining": max(0, self.frozen["created_at"] + task["budget"]["wall_seconds"] - time.time())}

    def propose(self, proposal):
        infra.validate_proposal(proposal)
        with (self.root / "coordinator.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.verify()
            state = self.snapshot()
            if state.get("category") == "E_STALE_GOAL":
                raise ValueError(goal.STALE["reason"])
            if self.goal_binding:
                goal.validate_advances(self.goal_binding["contract"], proposal.get("advances"))
            if state.get("category") == "E_FINAL_ACCEPTANCE" or state.get("status") == "completed":
                raise ValueError("closed campaign: final evaluation cannot become development feedback")
            registry = read(self.root / "registry.json")
            if any(p["id"] == proposal["id"] for p in registry["proposals"]):
                raise ValueError("proposal id already registered; preserve its historical result")
            registry["proposals"].append(proposal)
            atomic_json(self.root / "registry.json", registry)
            atomic_json(self.root / "registry-freeze.json", {"sha256": digest(self.root / "registry.json")})
        return {"registered": proposal["id"], "campaign_sha256": self.identity}

    def context(self, *, brief=None):
        state = self.snapshot()
        brief = bool(self.goal_binding) if brief is None else brief
        rules = ["Create code through a registered coding Worker; the coordinator does not generate source",
                 "Use public feedback only; do not tune on independent final evaluation",
                 "Register a fresh hypothesis id; never mutate frozen target, references or acceptance"]
        contract = self.goal_binding["contract"] if self.goal_binding else None
        if brief:
            result = {"view": "brief", "state": state, "task": str(self.root / "task.json"),
                      "skills": [{"name": item["name"], "path": item["path"], "sha256": item["sha256"]}
                                 for item in self.frozen["selection"]["selected"]],
                      "proposal_registry": str(self.root / "registry.json"), "rules": rules}
            if contract:
                result.update(goal=contract["goal"], constraints=contract["constraints"],
                              open_requirements={key: contract["requirements"][key]
                                                 for key in state["open_requirements"]})
            return result
        # The campaign handoff deliberately excludes held-out final metrics.
        return {"task": self.frozen["task"], "skills": self.frozen["selection"],
                "state": state, "proposals": read(self.root / "registry.json")["proposals"],
                "rules": rules}

    def _feedback(self, workflow, result):
        failed = result.get("failed_stages", [])
        if failed == ["evaluate"]:
            return {"category": "E_FINAL_ACCEPTANCE", "automatic_replan": False}
        mapping = {"inventory_gate": "inventory", "public_quality_gate": "public_quality",
                   "public_performance_gate": "public_performance"}
        if len(failed) == 1 and failed[0] in mapping and result["stages"][failed[0]] == "failed":
            phase = mapping[failed[0]]
            feedback = workflow.workspace / (failed[0] + ".json")
            measurements = workflow.workspace / (infra.OUTPUTS[phase] + ".json")
            if feedback.exists() and measurements.exists():
                value = read(feedback)
                checked = assess(self.frozen["task"], phase, read(measurements))
                if (value.get("task_sha256") == digest(self.root / "task.json")
                        and value.get("measurements_sha256") == digest(measurements)
                        and value.get("candidate_id") == read(workflow.workspace / "proposal.json")["id"]
                        and value.get("category") == checked.get("category") and not checked["passed"]):
                    category = value["category"]
                    return {"category": category, "automatic_replan": category in {"E_NUMERICAL", "E_STATE", "E_PERFORMANCE"},
                            "public_feedback": {"path": str(feedback), "sha256": digest(feedback)}}
        phase = failed[0] if failed else "unknown"
        return {"category": {"compile": "E_COMPILE", "deploy": "E_DEPLOYMENT"}.get(phase, "E_TOOL"),
                "automatic_replan": False, "reason": "inspect original command receipts; no root cause inferred"}

    @contextmanager
    def _coordinate(self):
        if sys.platform != "linux":
            raise ValueError("campaign execution requires Linux")
        with (self.root / "coordinator.lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("campaign coordinator already running") from None
            record = {"state": "running", "owner": owner(), "started_at": time.time()}
            atomic_json(self.root / "coordinator.json", record)
            try:
                yield
            finally:
                atomic_json(self.root / "coordinator.json", {**record, "state": "stopped", "ended_at": time.time()})

    def run(self, timeout_s=86400, interval=.1):
        if timeout_s <= 0:
            raise ValueError("positive controller timeout required")
        with self._coordinate():
            deadline = time.monotonic() + timeout_s
            while True:
                self.verify()
                state = self.snapshot()
                state.pop("coordinator", None)
                if state.get("status") == "completed" or state.get("category") in {"E_FINAL_ACCEPTANCE", "E_STALE_GOAL"}:
                    return state
                budget = state["budget"]
                if budget["wall_seconds_remaining"] <= 0:
                    return self._save({"status": "budget_exhausted", "accepted": False})
                registry = read(self.root / "registry.json")["proposals"]
                for proposal in registry:
                    infra.validate_proposal(proposal)
                active_id = state.get("active_candidate") if state.get("status") in {"paused", "running"} else None
                eligible = [p for p in registry if not (self.root / "candidates" / p["id"] / "outcome.json").exists()
                            and (p["id"] == active_id if active_id else
                                 (state.get("category") in p.get("on_failure", []) if state.get("automatic_replan")
                                  else (not state.get("category") and not p.get("on_failure"))))]
                # A controller may die between publishing an outcome and the
                # campaign result. Re-open that workflow and finish idempotent
                # archival; its successful jobs will not be replayed.
                if active_id and (self.root / "candidates" / active_id / "outcome.json").exists():
                    eligible = [p for p in registry if p["id"] == active_id]
                if not eligible:
                    return self._save({**state, "status": "needs_review", "accepted": False,
                                       "reason": "register a hypothesis for public feedback, or inspect the failed tool"})
                proposal = eligible[0]
                folder = self.root / "candidates" / proposal["id"]
                if not (folder / "workflow.json").exists():
                    if not (folder / "proposal.json").exists() and budget["candidates_used"] >= budget["max_candidates"]:
                        return self._save({"status": "budget_exhausted", "accepted": False})
                    folder.mkdir(parents=True, exist_ok=True)
                    atomic_json(folder / "proposal.json", proposal)
                    plan = infra.candidate_plan(self.frozen, proposal, folder, self.root, state.get("public_feedback"))
                    atomic_json(folder / "source.json", plan)
                    try:
                        workflow = Workflow.create(folder / "source.json", folder,
                                                   expected_goal_sha=self.goal_binding["sha256"] if self.goal_binding else None)
                    except (OSError, ValueError):
                        if not goal.current(self.goal_binding):
                            return dict(goal.STALE)
                        raise
                else:
                    if read(folder / "proposal.json") != proposal:
                        raise ValueError("candidate proposal drift")
                    workflow = Workflow(folder)
                self._save({"status": "running", "active_candidate": proposal["id"], "accepted": None})
                remaining = min(deadline - time.monotonic(), budget["wall_seconds_remaining"])
                if remaining <= 0:
                    return self._save({"status": "paused", "active_candidate": proposal["id"], "accepted": None})
                try:
                    result = workflow.run(timeout_s=remaining, interval=interval)
                    if result.get("category") == "E_STALE_GOAL" or not goal.current(self.goal_binding):
                        return dict(goal.STALE)
                    if result["status"] == "paused":
                        return self._save({"status": "paused", "active_candidate": proposal["id"], "accepted": None})
                    feedback = {} if result.get("accepted") else self._feedback(workflow, result)
                    outcome = {"candidate_id": proposal["id"], "workflow_sha256": workflow.plan_sha,
                               "accepted": result.get("accepted") is True, **feedback}
                    atomic_json(folder / "outcome.json", outcome)
                    archive = ArtifactStore(self.root / "artifacts").put(folder / "outcome.json", proposal["id"],
                                                                 {"campaign_sha256": self.identity})
                    if outcome["accepted"]:
                        experience = {"status": "draft_not_promoted_to_skill", "scope": self.frozen["task"]["scope"],
                                      "target": self.frozen["task"]["target"], "hypothesis": proposal,
                                      "outcome": archive, "evaluation_receipt": {"path": str(folder / "receipts/evaluate.json"),
                                          "sha256": digest(folder / "receipts/evaluate.json")}}
                        atomic_json(self.root / "experience.json", experience)
                        return self._save({"status": "completed", "accepted": True, "accepted_candidate": proposal["id"],
                                           **{key: result[key] for key in ("open_requirements", "requirement_evidence")
                                              if key in result},
                                           "experience": str(self.root / "experience.json")})
                    state = self._save({"status": "needs_review", "accepted": False, "last_candidate": proposal["id"], **feedback})
                    if not state["automatic_replan"]:
                        return state
                finally:
                    if workflow.kernel is not None:
                        workflow.kernel.close()

    def _save(self, result):
        atomic_json(self.root / "result.json", result)
        return result
