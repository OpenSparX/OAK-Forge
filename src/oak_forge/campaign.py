"""Frozen Infra optimization campaigns; public feedback drives bounded candidates."""
from __future__ import annotations

import fcntl
import getpass
import json
from contextlib import contextmanager
from pathlib import Path
import sys
import time

from . import catalog, goal, infra
from .acceptance import check
from .artifacts import ArtifactStore
from .infra_gate import assess
from .runtime.kernel import atomic_json, digest, owner, alive
from .workflow import Workflow

SHARED = "shared"
GATES = {"inventory_gate": "inventory", "public_quality_gate": "public_quality",
         "public_performance_gate": "public_performance"}


def read(path):
    return json.loads(path.read_text())


def operator():
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "unknown"


class Campaign:
    @classmethod
    def create(cls, project, directory):
        value = infra.load_project(project)
        if value["issues"]:
            raise ValueError("; ".join(value["issues"]))
        goal_path = value["project"].get("goal_contract")
        binding = goal.bind(value["root"] / goal_path) if goal_path is not None else None
        if not value["hypotheses"] or len({p["id"] for p in value["hypotheses"]}) != len(value["hypotheses"]):
            raise ValueError("nonempty unique hypotheses required")
        known = []
        for proposal in value["hypotheses"]:
            infra.validate_proposal(proposal)
            cls._admit(proposal, known, value["task"])
            if binding:
                goal.validate_advances(binding["contract"], proposal.get("advances"))
            known.append(proposal["id"])
        root = Path(directory).resolve()
        if binding and Path(binding["path"]).resolve().is_relative_to(root):
            raise ValueError("active goal contract must be outside the campaign")
        root.mkdir(parents=True, exist_ok=False)
        # task, tools, resources and the registry are copied into the campaign, so the project's
        # own JSON files are provenance only: editing them later must not break this campaign.
        pins = catalog.pins(value["selection"]["selected"])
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
                  "env_passthrough": value["project"].get("env_passthrough", []),
                  "resource_policy": value["project"].get("resource_policy"),
                  "project_files": value["project_pins"],
                  "selection": value["selection"], "pins": pins}
        if binding:
            frozen["goal_binding"] = binding
        atomic_json(root / "campaign.json", frozen)
        atomic_json(root / "freeze.json", {"campaign_sha256": digest(root / "campaign.json")})
        atomic_json(root / "registry.json", {"proposals": value["hypotheses"]})
        atomic_json(root / "registry-freeze.json", {"sha256": digest(root / "registry.json")})
        return cls(root)

    @staticmethod
    def _admit(proposal, known, task):
        if proposal["id"] in known:
            raise ValueError("proposal id already registered; preserve its historical result")
        if "parent" in proposal and proposal["parent"] not in known:
            raise ValueError("parent must be an already registered proposal")
        if proposal.get("on_accepted") and not task.get("objective"):
            raise ValueError("on_accepted proposals need a task objective")

    def __init__(self, directory):
        self.root = Path(directory).resolve()
        self.frozen = read(self.root / "campaign.json")
        self.identity = read(self.root / "freeze.json")["campaign_sha256"]
        self.goal_binding = self.frozen.get("goal_binding")

    # --- frozen identity and the proposal registry -------------------------------

    @contextmanager
    def _registry(self, exclusive=False):
        # The registry has its own lock so hypotheses can be registered while the
        # coordinator is running a candidate.
        with (self.root / "registry.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield

    def _proposals(self):
        if digest(self.root / "registry.json") != read(self.root / "registry-freeze.json")["sha256"]:
            raise ValueError("proposal registry drift; use infra propose")
        return read(self.root / "registry.json")["proposals"]

    def proposals(self):
        with self._registry():
            return self._proposals()

    def drift(self, first=False):
        """Frozen facts that no longer hold. Reading a campaign reports them; running it refuses."""
        found = []
        if digest(self.root / "campaign.json") != self.identity:
            found.append("frozen campaign drift")
        for pin in self.frozen["pins"]:
            if first and found:
                return found
            try:
                same = digest(pin["path"]) == pin["sha256"]
            except OSError:
                same = False
            if not same:
                found.append("campaign input drift: " + pin["path"])
        try:
            self.proposals()
        except (OSError, ValueError, KeyError):
            found.append("proposal registry drift; use infra propose")
        return found

    def verify(self):
        found = self.drift(first=True)
        if found:
            raise ValueError(found[0])

    def propose(self, proposal):
        infra.validate_proposal(proposal)
        self.verify()
        state = self.snapshot()
        if state.get("category") == "E_STALE_GOAL":
            raise ValueError(goal.STALE["reason"])
        if self.goal_binding:
            goal.validate_advances(self.goal_binding["contract"], proposal.get("advances"))
        if self._closed(state):
            raise ValueError("closed campaign: final evaluation cannot become development feedback")
        with self._registry(exclusive=True):
            registry = {"proposals": self._proposals()}
            self._admit(proposal, [p["id"] for p in registry["proposals"]], self.frozen["task"])
            registry["proposals"].append(proposal)
            atomic_json(self.root / "registry.json", registry)
            atomic_json(self.root / "registry-freeze.json", {"sha256": digest(self.root / "registry.json")})
        return {"registered": proposal["id"], "campaign_sha256": self.identity}

    # --- durable history ----------------------------------------------------------

    def outcomes(self):
        """Closed candidates in closing order. Outcome files are the campaign's history."""
        return sorted((read(path) for path in (self.root / "candidates").glob("*/outcome.json")),
                      key=lambda outcome: outcome["sequence"])

    def _rank(self, outcome):
        # Ranking uses framework-validated public measurements only, never final evaluation.
        public = outcome.get("public", {})
        objective, value = self.frozen["task"].get("objective"), (public.get("objective") or {}).get("value")
        score = float("-inf") if not objective or value is None else -value if objective["direction"] == "min" else value
        return (outcome["accepted"], public.get("gates_passed", 0), score, -outcome["sequence"])

    def best(self, accepted_only=False):
        values = [outcome for outcome in self.outcomes() if outcome["accepted"] or not accepted_only]
        return max(values, key=self._rank) if values else None

    def _carry(self):
        """Facts every saved state repeats: the best candidate so far and any accepted one."""
        values, best, accepted = {}, self.best(), self.best(accepted_only=True)
        if best:
            values["best_candidate"] = {key: best[key] for key in ("candidate_id", "accepted", "category", "public")
                                        if key in best}
        if accepted:
            values.update(accepted=True, accepted_candidate=accepted["candidate_id"],
                          experience=str(self.root / "experience.json"), **accepted.get("requirements", {}))
        return values

    def _save(self, result):
        result = {**result, **self._carry()}
        atomic_json(self.root / "result.json", result)
        return result

    def _audit(self, event):
        path = self.root / "audit.json"
        log = read(path) if path.exists() else {"events": []}
        log["events"].append({"at": time.time(), **event})
        atomic_json(path, log)

    def snapshot(self):
        """Current state. Never fails on drift, so the history of an old campaign stays readable."""
        result = read(self.root / "result.json") if (self.root / "result.json").exists() else {"status": "not_started"}
        result.update(campaign=str(self.root), campaign_sha256=self.identity,
                      scope=self.frozen["task"]["scope"], budget=self.budget())
        found = self.drift()
        if found:
            result["integrity"] = {"ok": False, "drift": found,
                                   "note": "history is readable; run, propose and retry need intact inputs"}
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

    def context(self, *, brief=None):
        state = self.snapshot()
        brief = bool(self.goal_binding) if brief is None else brief
        rules = ["Create code through a registered coding Worker; the coordinator does not generate source",
                 "Use public feedback only; do not tune on independent final evaluation",
                 "Register a fresh hypothesis id; never mutate frozen target, references or acceptance",
                 "Retry a stopped stage with infra retry-stage; a rejected final evaluation is never retried"]
        contract = self.goal_binding["contract"] if self.goal_binding else None
        shared = self._shared_link()
        if brief:
            result = {"view": "brief", "state": state, "task": str(self.root / "task.json"),
                      "skills": [{"name": item["name"], "path": item["path"], "sha256": item["sha256"]}
                                 for item in self.frozen["selection"]["selected"]],
                      "proposal_registry": str(self.root / "registry.json"), "rules": rules}
            if shared:
                result["shared"] = shared["workspace"]
            if contract:
                result.update(goal=contract["goal"], constraints=contract["constraints"],
                              open_requirements={key: contract["requirements"][key]
                                                 for key in state["open_requirements"]})
            return result
        # The campaign handoff deliberately excludes held-out final metrics.
        return {"task": self.frozen["task"], "skills": self.frozen["selection"],
                "state": state, "proposals": read(self.root / "registry.json").get("proposals", []), "shared": shared,
                "candidates": [{key: outcome[key] for key in ("candidate_id", "accepted", "category", "parent",
                                                                 "rounds", "public", "resolution") if key in outcome}
                               for outcome in self.outcomes()],
                "rules": rules}

    # --- campaign-level shared phases and candidate lineage -----------------------

    def _shared_link(self):
        """Receipts and outputs of completed shared phases, as pinned by every candidate."""
        folder = self.root / SHARED
        if not infra.shared_phases(self.frozen["task"]) or not (folder / "result.json").exists() \
                or read(folder / "result.json").get("status") != "completed":
            return None
        receipts, outputs = {}, {}
        for stage in read(folder / "workflow.json")["stages"]:
            path = folder / "receipts" / (stage["id"] + ".json")
            receipts[stage["id"]] = {"path": str(path), "sha256": digest(path)}
            outputs[stage["id"]] = [{"path": item["path"], "sha256": item["sha256"]} for item in read(path)["outputs"]]
        return {"workspace": str(folder), "workflow_sha256": digest(folder / "workflow.json"),
                "receipts": receipts, "outputs": outputs}

    def _parent_link(self, candidate_id):
        folder = self.root / "candidates" / candidate_id
        receipts = {path.stem: {"path": str(path), "sha256": digest(path)}
                    for path in sorted((folder / "receipts").glob("*.json"))}
        return {"candidate_id": candidate_id, "workspace": str(folder), "receipts": receipts,
                "outcome": {"path": str(folder / "outcome.json"), "sha256": digest(folder / "outcome.json")}}

    # --- failure classification ---------------------------------------------------

    def _final_verdict(self, workflow):
        """Did a failed evaluator job still publish a well-formed measurement the contract rejects?"""
        task = self.frozen["task"]
        try:
            measurements = read(workflow.workspace / (infra.OUTPUTS["evaluate"] + ".json"))
            shape = assess(task, "evaluate", measurements)
            if shape.get("category") == "E_MEASUREMENT":
                return False
            return not (shape["passed"] and check(task["acceptance"], measurements)["accepted"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False

    def _classify(self, workflow, result, candidate_id):
        """Sort a stopped workflow into a coordinator, infrastructure, candidate or final failure."""
        failed, states = result.get("failed_stages", []), result.get("stages", {})
        if not failed:
            # The coordinator could not look, or stopped without any stage failing.
            return {"failure_class": "coordinator", "category": "E_COORDINATOR", "automatic_replan": False,
                    "reason": result.get("reason") or result.get("category") or "no stage failed"}
        stage = failed[0]
        if len(failed) == 1 and stage in GATES and states.get(stage) == "failed":
            phase = GATES[stage]
            feedback = workflow.workspace / (stage + ".json")
            measurements = workflow.workspace / (infra.OUTPUTS[phase] + ".json")
            if feedback.exists() and measurements.exists():
                value = read(feedback)
                checked = assess(self.frozen["task"], phase, read(measurements))
                if (value.get("task_sha256") == digest(self.root / "task.json")
                        and value.get("measurements_sha256") == digest(measurements)
                        and value.get("candidate_id") == candidate_id
                        and value.get("category") == checked.get("category") and not checked["passed"]):
                    category = value["category"]
                    public = category in infra.PUBLIC_FAILURES
                    return {"failure_class": "candidate" if public else "infrastructure", "category": category,
                            "automatic_replan": public,
                            "public_feedback": {"path": str(feedback), "sha256": digest(feedback)}}
        if failed == ["evaluate"] and (states.get("evaluate") == "rejected" or self._final_verdict(workflow)):
            return {"failure_class": "final", "category": "E_FINAL_ACCEPTANCE", "automatic_replan": False}
        # A tool that crashed, timed out or lost its runner. This includes an evaluator
        # that never produced a verdict: nothing was learned, so nothing is closed.
        return {"failure_class": "infrastructure",
                "category": {"compile": "E_COMPILE", "deploy": "E_DEPLOYMENT"}.get(stage, "E_TOOL"),
                "automatic_replan": False, "stage_state": states.get(stage),
                "reason": "inspect original command receipts; no root cause inferred"}

    def _public(self, workflow, candidate_id):
        """Summarize what the validated public gates say about a candidate."""
        task, passed, objective = self.frozen["task"], 0, None
        for gate in ("public_quality_gate", "public_performance_gate"):
            feedback = workflow.workspace / (gate + ".json")
            measurements = workflow.workspace / (infra.OUTPUTS[GATES[gate]] + ".json")
            if not feedback.exists() or not measurements.exists():
                break
            value = read(feedback)
            if (value.get("task_sha256") != digest(self.root / "task.json") or value.get("candidate_id") != candidate_id
                    or value.get("measurements_sha256") != digest(measurements) or value.get("category") == "E_MEASUREMENT"):
                break
            if gate == "public_performance_gate" and task.get("objective"):
                metric = task["objective"]["metric"]
                objective = {"metric": metric, "value": read(measurements)[metric]}
            if value.get("passed") is not True:
                break
            passed += 1
        return {"gates_passed": passed, "objective": objective}

    def _close(self, proposal, workflow, verdict):
        """Publish a candidate's final outcome. Idempotent after a controller crash."""
        path = workflow.workspace / "outcome.json"
        if path.exists():
            outcome = read(path)
        else:
            rounds = 1 + sum(entry["actor"] == "campaign" for entry in workflow.retries())
            outcome = {"candidate_id": proposal["id"], "workflow_sha256": workflow.plan_sha,
                       "sequence": len(self.outcomes()) + 1, "closed_at": time.time(), "rounds": rounds,
                       "public": self._public(workflow, proposal["id"]), **verdict}
            if "parent" in proposal:
                outcome["parent"] = proposal["parent"]
            atomic_json(path, outcome)
        archive = ArtifactStore(self.root / "artifacts").put(path, proposal["id"], {"campaign_sha256": self.identity})
        return outcome, archive

    # --- candidate selection ------------------------------------------------------

    def _closed(self, state):
        """Final evaluation has spoken: a rejection, or the first acceptance when no objective is set."""
        if state.get("category") == "E_FINAL_ACCEPTANCE" or state.get("closed"):
            return True
        return state.get("status") == "completed" and not self.frozen["task"].get("objective")

    def _triggered(self, proposal, outcomes):
        by_id = {outcome["candidate_id"]: outcome for outcome in outcomes}
        parent = proposal.get("parent")
        if parent is not None and parent not in by_id:
            return False
        accepted = any(outcome["accepted"] for outcome in outcomes)
        if proposal.get("on_accepted"):
            return by_id[parent]["accepted"] if parent else accepted
        # A candidate an operator abandoned is not development feedback.
        judged = [outcome for outcome in outcomes if "resolution" not in outcome]
        reference = by_id[parent] if parent else judged[-1] if judged else None
        if proposal.get("on_failure"):
            return bool(reference) and bool(reference.get("automatic_replan")) \
                and reference.get("category") in proposal["on_failure"]
        return reference is None and not accepted  # a starting hypothesis

    def _select(self, registry, router=None):
        outcomes = self.outcomes()
        closed = {outcome["candidate_id"] for outcome in outcomes}
        eligible = [(index, proposal) for index, proposal in enumerate(registry)
                    if proposal["id"] not in closed and self._triggered(proposal, outcomes)]
        if not eligible:
            return None
        # Finish a candidate that already spent budget, then priority, then registration order.
        started = lambda proposal: (self.root / "candidates" / proposal["id"] / "proposal.json").exists()
        default = max(eligible, key=lambda item: (started(item[1]), item[1].get("priority", 0), -item[0]))[1]
        if router is None or len(eligible) < 2 or started(default):
            return default
        return self._routed([proposal for _, proposal in eligible], outcomes, router) or default

    def _routed(self, eligible, outcomes, router):
        """Let a model pick among eligible hypotheses. It sees public results only and cannot add choices."""
        folder = self.root / "decisions"
        folder.mkdir(exist_ok=True)
        if len(list(folder.glob("*.json"))) >= self.frozen["task"]["budget"].get("router_calls", 20):
            return None
        # Reserve the call before contacting the provider, so a crash cannot erase spent budget.
        record = folder / (str(time.time_ns()) + ".json")
        scope = {"eligible": [proposal["id"] for proposal in eligible]}
        atomic_json(record, {"status": "requested", **scope})
        choices = [{"id": proposal["id"], "role": "candidate", "summary": proposal["hypothesis"],
                    **({"advances": proposal["advances"]} if "advances" in proposal else {})} for proposal in eligible]
        status = {"closed_candidates": [{key: outcome[key] for key in ("candidate_id", "accepted", "category", "public")
                                         if key in outcome} for outcome in outcomes]}
        try:
            chosen, receipt = router.choose(choices, status)
        except (ValueError, KeyError, TypeError, OSError) as error:
            # A provider problem must not stop the campaign: fall back to priority order.
            atomic_json(record, {"status": "fallback", "reason": str(error), **scope})
            return None
        atomic_json(record, {"status": "answered" if chosen else "fallback", **receipt, **scope})
        return next((proposal for proposal in eligible if chosen and proposal["id"] == chosen[0]), None)

    # --- coordination -------------------------------------------------------------

    @contextmanager
    def _lock(self):
        if sys.platform != "linux":
            raise ValueError("campaign execution requires Linux")
        with (self.root / "coordinator.lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("campaign coordinator already running") from None
            yield

    @contextmanager
    def _coordinate(self):
        with self._lock():
            record = {"state": "running", "owner": owner(), "started_at": time.time()}
            atomic_json(self.root / "coordinator.json", record)
            try:
                yield
            finally:
                atomic_json(self.root / "coordinator.json", {**record, "state": "stopped", "ended_at": time.time()})

    def run(self, timeout_s=86400, interval=.1, router=None):
        if timeout_s <= 0:
            raise ValueError("positive controller timeout required")
        with self._coordinate():
            deadline = time.monotonic() + timeout_s
            while True:
                self.verify()
                state = self.snapshot()
                state.pop("coordinator", None)
                if state.get("category") == "E_STALE_GOAL" or self._closed(state):
                    return state
                budget = state["budget"]
                if budget["wall_seconds_remaining"] <= 0:
                    return self._exhausted(state)
                remaining = min(deadline - time.monotonic(), budget["wall_seconds_remaining"])
                if infra.shared_phases(self.frozen["task"]) and not self._shared_link():
                    step = self._shared_step(remaining, interval)
                else:
                    step = self._candidate_step(state, budget, remaining, interval, router)
                if step is not None:
                    return step

    def _exhausted(self, state):
        # A job still queued for a lease must not start hours after the campaign stopped.
        folders = [self.root / SHARED] + ([self.root / "candidates" / state["active_candidate"]]
                                          if state.get("active_candidate") else [])
        cancelled = {}
        for folder in folders:
            if (folder / "workflow.json").exists():
                workflow = Workflow(folder)
                try:
                    stages = workflow.cancel_queued("campaign budget exhausted")
                finally:
                    if workflow.kernel is not None:
                        workflow.kernel.close()
                if stages:
                    cancelled[folder.name] = stages
        extra = {"cancelled_queued": cancelled} if cancelled else {}
        if self.best(accepted_only=True):
            return self._save({"status": "completed", "budget_exhausted": True, **extra})
        return self._save({"status": "budget_exhausted", "accepted": False, **extra})

    def _shared_step(self, remaining, interval):
        """Run candidate-independent phases once for the whole campaign."""
        folder, scope = self.root / SHARED, {"phase": SHARED}
        try:
            if (folder / "workflow.json").exists():
                workflow = Workflow(folder)
            else:
                folder.mkdir(exist_ok=True)
                atomic_json(folder / "source.json", infra.shared_plan(self.frozen, folder, self.root))
                workflow = Workflow.create(folder / "source.json", folder)
        except (OSError, ValueError):
            if not goal.current(self.goal_binding):
                return dict(goal.STALE)
            raise
        self._save({"status": "running", "accepted": None, **scope})
        if remaining <= 0:
            return self._save({"status": "paused", "accepted": None, **scope})
        try:
            result = workflow.run(timeout_s=remaining, interval=interval)
        finally:
            if workflow.kernel is not None:
                workflow.kernel.close()
        if result.get("category") == "E_STALE_GOAL" or not goal.current(self.goal_binding):
            return dict(goal.STALE)
        if result["status"] == "paused":
            return self._save({"status": "paused", "accepted": None, **scope})
        if result["status"] == "completed":
            return None
        return self._stopped(self._classify(workflow, result, None), result, scope)

    def _stopped(self, failure, result, scope):
        """Stop for review without closing anything; the same campaign resumes after a fix or retry."""
        state = {"status": "needs_review", "accepted": None, **scope, **failure}
        if failure["failure_class"] == "infrastructure":
            state.update(accepted=False, failed_stages=result["failed_stages"],
                         next="fix the cause, then infra retry-stage; or infra resolve to abandon the candidate")
        return self._save(state)

    def _candidate_step(self, state, budget, remaining, interval, router=None):
        registry = self.proposals()
        for proposal in registry:
            infra.validate_proposal(proposal)
        # A candidate stays active until it has an outcome: across a pause, a controller
        # crash, a coordinator error and an infrastructure failure awaiting a retry.
        active = state.get("active_candidate") if state.get("status") in {"paused", "running", "needs_review"} else None
        if active:
            proposal = next((p for p in registry if p["id"] == active), None)
            if proposal is None:
                raise ValueError("active candidate is not registered: " + active)
        else:
            proposal = self._select(registry, router)
        if proposal is None:
            if self.best(accepted_only=True):
                return self._save({"status": "completed"})
            return self._save({**{key: state[key] for key in ("category", "automatic_replan", "last_candidate",
                                                               "public_feedback") if key in state},
                               "status": "needs_review", "accepted": False,
                               "reason": "register a hypothesis for public feedback, or inspect the failed tool"})
        folder = self.root / "candidates" / proposal["id"]
        if not (folder / "workflow.json").exists():
            if not (folder / "proposal.json").exists() and budget["candidates_used"] >= budget["max_candidates"]:
                return self._exhausted(state)
            folder.mkdir(parents=True, exist_ok=True)
            atomic_json(folder / "proposal.json", proposal)
            parent = self._parent_link(proposal["parent"]) if "parent" in proposal else None
            # A child builds on its parent's public feedback; otherwise on the latest judged candidate's.
            judged = [outcome for outcome in self.outcomes() if "resolution" not in outcome]
            reference = read(Path(parent["outcome"]["path"])) if parent else judged[-1] if judged else {}
            plan = infra.candidate_plan(self.frozen, proposal, folder, self.root, reference.get("public_feedback"),
                                        self._shared_link(), parent)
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
        scope = {"active_candidate": proposal["id"]}
        self._save({"status": "running", "accepted": None, **scope})
        if remaining <= 0:
            return self._save({"status": "paused", "accepted": None, **scope})
        try:
            result = workflow.run(timeout_s=remaining, interval=interval)
            if result.get("category") == "E_STALE_GOAL" or not goal.current(self.goal_binding):
                return dict(goal.STALE)
            if result["status"] == "paused":
                return self._save({"status": "paused", "accepted": None, **scope})
            return self._settle(proposal, workflow, result, scope)
        finally:
            if workflow.kernel is not None:
                workflow.kernel.close()

    def _settle(self, proposal, workflow, result, scope):
        """Act on a finished candidate workflow. Returns a state to stop on, or None to continue."""
        task, folder = self.frozen["task"], workflow.workspace
        if result.get("accepted") is True:
            requirements = {key: result[key] for key in ("open_requirements", "requirement_evidence") if key in result}
            _, archive = self._close(proposal, workflow, {"accepted": True, "requirements": requirements})
            if self.best(accepted_only=True)["candidate_id"] == proposal["id"]:
                atomic_json(self.root / "experience.json", {
                    "status": "draft_not_promoted_to_skill", "scope": task["scope"], "target": task["target"],
                    "hypothesis": proposal, "outcome": archive,
                    "evaluation_receipt": {"path": str(folder / "receipts/evaluate.json"),
                                           "sha256": digest(folder / "receipts/evaluate.json")}})
            state = self._save({"status": "completed", "last_candidate": proposal["id"]})
            # With an objective the campaign keeps the best accepted candidate and goes on.
            return None if task.get("objective") else state
        failure = self._classify(workflow, result, proposal["id"])
        kind = failure["failure_class"]
        if kind in {"coordinator", "infrastructure"}:
            return self._stopped(failure, result, scope)
        rounds = sum(entry["actor"] == "campaign" for entry in workflow.retries())
        if kind == "candidate" and rounds < task["budget"].get("candidate_retries", 0):
            self._retry_candidate(proposal, workflow, failure, result, rounds)
            return None
        verdict = {key: failure[key] for key in ("category", "automatic_replan", "public_feedback") if key in failure}
        self._close(proposal, workflow, {"accepted": False, **verdict})
        if kind == "final":
            if self.best(accepted_only=True):
                # A later candidate failed final evaluation: stop tuning, keep the accepted one.
                return self._save({"status": "completed", "closed": True, "last_candidate": proposal["id"],
                                   "closed_by": {"candidate_id": proposal["id"], "category": "E_FINAL_ACCEPTANCE"}})
            return self._save({"status": "needs_review", "accepted": False, "last_candidate": proposal["id"], **verdict})
        self._save({"status": "needs_review", "accepted": False, "last_candidate": proposal["id"], **verdict})
        return None

    def _retry_candidate(self, proposal, workflow, failure, result, rounds):
        """Repeat implement..public gates inside the candidate, driven by validated public feedback."""
        gate = result["failed_stages"][0]
        phases = infra.candidate_phases(self.frozen["task"])
        start = "implement" if "implement" in phases else "compile"
        # The gate feedback moves with its superseded attempt; hand the Worker where it will be.
        archived = workflow.attempt_archive(gate) / "outputs" / (gate + ".json")
        evidence = {"category": failure["category"],
                    "public_feedback": {"path": str(archived), "sha256": failure["public_feedback"]["sha256"]}}
        receipt = workflow.retry(start, reason="public gate failed: " + failure["category"], actor="campaign",
                                 evidence=evidence, campaign=True)
        self._audit({"action": "candidate-retry", "candidate_id": proposal["id"], "round": rounds + 2,
                     "actor": "campaign", **evidence, "attempts": receipt["attempts"]})
        self._save({"status": "running", "accepted": None, "active_candidate": proposal["id"], "round": rounds + 2})

    # --- operator recovery --------------------------------------------------------

    def _recoverable(self):
        self.verify()
        state = self.snapshot()
        if state.get("category") == "E_STALE_GOAL":
            raise ValueError(goal.STALE["reason"])
        if self._closed(state):
            raise ValueError("closed campaign: outcomes are final")
        return state

    def retry_stage(self, stage=None, *, reason, actor=None):
        """Give a stopped stage a fresh attempt. The failed attempt and its evidence are kept."""
        actor = actor or operator()
        with self._lock():
            state = self._recoverable()
            stage = stage or next(iter(state.get("failed_stages") or []), None)
            if stage is None:
                raise ValueError("name the stage to retry")
            if stage in infra.stage_ids(infra.shared_phases(self.frozen["task"])):
                if any((self.root / "candidates").glob("*/workflow.json")):
                    raise ValueError("candidates already pin the shared phases; start a new campaign")
                workflow, scope = Workflow(self.root / SHARED), {"phase": SHARED}
            else:
                active = state.get("active_candidate")
                if not active or (self.root / "candidates" / active / "outcome.json").exists():
                    raise ValueError("no open candidate to retry")
                workflow, scope = Workflow(self.root / "candidates" / active), {"active_candidate": active}
                started = {job["stage_id"] for job in workflow.snapshot().get("jobs", [])}
                if "evaluate" in started and stage != "evaluate":
                    # Redoing development work after the held-out evaluation began would tune on it.
                    raise ValueError("independent evaluation has started; only the evaluate stage can be retried")
            try:
                receipt = workflow.retry(stage, reason=reason, actor=actor, campaign=True)
            finally:
                if workflow.kernel is not None:
                    workflow.kernel.close()
            event = {"action": "retry-stage", "stage": stage, **scope, "reason": reason, "actor": actor,
                     "attempts": receipt["attempts"]}
            self._audit(event)
            self._save({"status": "paused", "accepted": None, **scope, "retry": event})
        return {"retried": stage, **scope, "attempts": receipt["attempts"], "archive": receipt["archive"],
                "next": "oak-forge infra run --campaign " + str(self.root)}

    def resolve(self, action, *, reason, actor=None):
        """Record an operator's decision about a candidate stopped by an infrastructure failure."""
        if action != "abandon-candidate":
            raise ValueError("unsupported resolution: " + str(action))
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("resolution reason required")
        actor = actor or operator()
        with self._lock():
            state = self._recoverable()
            active = state.get("active_candidate")
            if state.get("status") != "needs_review" or state.get("failure_class") != "infrastructure" or not active:
                raise ValueError("only a candidate stopped by an infrastructure failure can be abandoned")
            proposal = next(p for p in self.proposals() if p["id"] == active)
            resolution = {"action": "abandoned", "reason": reason, "actor": actor, "at": time.time()}
            self._close(proposal, Workflow(self.root / "candidates" / active),
                        {"accepted": False, "category": state["category"], "automatic_replan": False,
                         "failed_stages": state.get("failed_stages", []), "resolution": resolution})
            self._audit({"action": "abandon-candidate", "candidate_id": active, "category": state["category"],
                         "reason": reason, "actor": actor})
            self._save({"status": "paused", "accepted": None, "last_candidate": active, "resolution": resolution})
        return {"abandoned": active, "category": state["category"],
                "next": "oak-forge infra run --campaign " + str(self.root)}
