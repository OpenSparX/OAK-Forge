"""Frozen Infra optimization campaigns; public feedback drives bounded candidates."""
from __future__ import annotations

import fcntl
import getpass
import json
import os
from contextlib import contextmanager
from pathlib import Path
import sys
import time

from . import catalog, discipline, goal, infra, journal
from .acceptance import check
from .artifacts import ArtifactStore
from .infra_gate import assess, assess_implementation
from .runtime.kernel import atomic_json, digest, owner, alive
from .workflow import Workflow

SHARED = "shared"
GATES = {"inventory_gate": "inventory", "public_quality_gate": "public_quality",
         "public_performance_gate": "public_performance"}
PUBLIC_GATES = {gate: phase for gate, phase in GATES.items() if phase != "inventory"}
DISCIPLINE_GATE = "implement_gate"
# The resume brief shows at most this many of each list and counts what it leaves out.
RESUME_LIMITS = {"tried": 8, "dead_ends": 5, "untried": 8, "notes": 12}
RESUME_TRIM = ("dead_ends", "tried", "untried", "notes")  # which list gives way first on a tie
TEXT_CLIP = 240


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
        # Interface contracts and the upstream deliverables this campaign builds on are inputs
        # like any other: the bytes it judged against must still be there when it resumes.
        for item in value["interfaces"]:
            pins.append({"path": item["path"], "sha256": item["sha256"]})
        for link in value["upstream"]:
            pins += infra._pins(link)
            # Whether the upstream will hear that someone depends on it is decided before freezing.
            link["registered"] = os.access(link["campaign"], os.W_OK)
        predecessor = cls._predecessor(value["root"], value["task"])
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
                  # Which release the pinned framework source is, as far as this installation
                  # can tell. Pins give continuity inside one campaign; this gives provenance.
                  "framework": infra.release_state(pins),
                  # Every declared fallback the project's own tools take, with its location.
                  **({"discipline": {key: value["discipline"][key] for key in ("files", "fallbacks")}}
                     if value["discipline"] else {}),
                  **({"interfaces": value["interfaces"]} if value["interfaces"] else {}),
                  **({"upstream": value["upstream"]} if value["upstream"] else {}),
                  **({"predecessor": predecessor} if predecessor else {}),
                  "selection": value["selection"], "pins": pins}
        if binding:
            frozen["goal_binding"] = binding
        atomic_json(root / "campaign.json", frozen)
        atomic_json(root / "freeze.json", {"campaign_sha256": digest(root / "campaign.json")})
        atomic_json(root / "registry.json", {"proposals": value["hypotheses"]})
        atomic_json(root / "registry-freeze.json", {"sha256": digest(root / "registry.json")})
        campaign = cls(root)
        for link in value["upstream"]:
            if link["registered"]:
                campaign._register(link)
        return campaign

    @staticmethod
    def _predecessor(project_root, task):
        """What an earlier campaign on the same task learned, copied in so it survives that
        campaign being moved. Its results were measured under other inputs and are context,
        never evidence for this campaign."""
        if "predecessor" not in task:
            return None
        old = Campaign((project_root / task["predecessor"]).resolve())
        history = old.digest()
        return {"campaign": str(old.root), "campaign_sha256": old.identity,
                "upstream": [{"name": link["name"], "candidate_id": link["candidate_id"]}
                             for link in old.frozen.get("upstream", [])],
                "candidates": [{key: item[key] for key in ("candidate_id", "status", "technique", "parameters", "hypothesis")}
                               for item in history["candidates"]],
                "dead_ends": history["dead_ends"],
                "notes": [note for note in old.notes() if note["open"]]}

    def _register(self, link):
        """Tell the upstream campaign who built on which of its candidates."""
        path = Path(link["campaign"]) / "dependents.json"
        with (Path(link["campaign"]) / "dependents.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            entries = read(path)["dependents"] if path.exists() else []
            entries.append({"campaign": str(self.root), "campaign_sha256": self.identity, "as": link["name"],
                            "pinned_candidate": link["candidate_id"], "at": time.time()})
            atomic_json(path, {"dependents": entries})

    def _upstream_state(self):
        """Has an upstream campaign delivered something newer than what this one was measured against?"""
        states = []
        for link in self.frozen.get("upstream", []):
            state = {"name": link["name"], "campaign": link["campaign"], "pinned_candidate": link["candidate_id"]}
            try:
                current = read(Path(link["campaign"]) / "result.json").get("accepted_candidate")
            except (OSError, ValueError):
                states.append({**state, "reachable": False})
                continue
            states.append({**state, "current_candidate": current, "stale": current != link["candidate_id"]})
        return states

    def _dependents(self):
        """Campaigns that registered as building on this one, and whether they pinned its current deliverable."""
        path = self.root / "dependents.json"
        if not path.exists():
            return []
        result = read(self.root / "result.json") if (self.root / "result.json").exists() else {}
        current = result.get("accepted_candidate")
        return [{"campaign": item["campaign"], "as": item["as"], "pinned_candidate": item["pinned_candidate"],
                 "stale": item["pinned_candidate"] != current} for item in read(path)["dependents"]]

    @staticmethod
    def _admit(proposal, known, task):
        if proposal["id"] in known:
            raise ValueError("proposal id already registered; preserve its historical result")
        if "parent" in proposal and proposal["parent"] not in known:
            raise ValueError("parent must be an already registered proposal")
        if proposal.get("on_accepted") and not task.get("objective"):
            raise ValueError("on_accepted proposals need a task objective")
        undefined = infra.term_issues(task, proposal)
        if undefined:
            raise ValueError(undefined[0])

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

    def _improves(self, challenger, incumbent):
        """Is the challenger better than the incumbent by more than the measurement noise of either?"""
        spec = self.frozen["task"].get("objective")
        new, old = (outcome.get("public", {}).get("objective") for outcome in (challenger, incumbent))
        if not spec or not new or not old or not old["value"]:
            return False
        gain = (old["value"] - new["value"] if spec["direction"] == "min" else new["value"] - old["value"]) / old["value"]
        return gain > max(new.get("noise", 0), old.get("noise", 0))

    def best(self, accepted_only=False):
        values = [outcome for outcome in self.outcomes() if outcome["accepted"] or not accepted_only]
        if not values or not accepted_only:
            return max(values, key=self._rank) if values else None
        # The deliverable only changes hands for a gain that exceeds the noise floor.
        incumbent = values[0]
        for outcome in values[1:]:
            if self._improves(outcome, incumbent):
                incumbent = outcome
        return incumbent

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
        framework = self.frozen.get("framework")
        if framework and not framework.get("verified"):
            # Separate from integrity: the inputs are intact, but the framework source they
            # pin is not the recorded release, so "frozen source verified" does not mean
            # "the deciding arithmetic is the released arithmetic".
            result["framework"] = {key: framework[key] for key in
                                   ("release", "verified", "changed", "absent", "unlisted", "note") if key in framework}
        upstream, dependents = self._upstream_state(), self._dependents()
        if upstream:
            # Not drift: the pinned upstream bytes are intact. It says the conclusions here hold
            # for the pinned upstream deliverable, and whether a newer one exists.
            result["upstream"] = upstream
        if dependents:
            result["dependents"] = dependents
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

    RULES = ["Create code through a registered coding Worker; the coordinator does not generate source",
             "Use public feedback only; do not tune on independent final evaluation",
             "Register a fresh hypothesis id; never mutate frozen target, references or acceptance",
             "Retry a stopped stage with infra retry-stage; a rejected final evaluation is never retried"]

    # --- notes that outlive a conversation -----------------------------------------

    def _undefined(self):
        """A check for coined terms the task does not define, or None when it keeps no glossary."""
        task = self.frozen["task"]
        config = task.get("discipline")
        if not isinstance(config, dict) or "glossary" not in config:
            return None
        registry = read(self.root / "registry.json").get("proposals", [])
        known = infra.known_terms(task) | discipline.words([p.get(key) for p in registry for key in ("id", "technique")])
        return lambda text: discipline.undefined_terms(text, config["glossary"], known)

    def note(self, kind, text, *, candidate=None, resolves=(), actor=None):
        """Record a decision, assumption, finding or question. Allowed while the coordinator runs."""
        registry = read(self.root / "registry.json").get("proposals", [])
        if candidate is not None and candidate not in {proposal["id"] for proposal in registry}:
            raise ValueError("note candidate is not a registered proposal: " + str(candidate))
        value = journal.add(self.root / "notes.json", kind, text, actor=actor or operator(), candidate=candidate,
                            resolves=resolves, undefined=self._undefined())
        return {"noted": value["n"], "kind": kind,
                "open_notes": sum(item["open"] for item in journal.read(self.root / "notes.json"))}

    def notes(self):
        return journal.read(self.root / "notes.json")

    def context(self, *, brief=None):
        state = self.snapshot()
        brief = bool(self.goal_binding) if brief is None else brief
        rules = self.RULES
        contract = self.goal_binding["contract"] if self.goal_binding else None
        shared = self._shared_link()
        if brief:
            result = {"view": "brief", "state": state, "task": str(self.root / "task.json"),
                      "skills": [{"name": item["name"], "path": item["path"], "sha256": item["sha256"]}
                                 for item in self.frozen["selection"]["selected"]],
                      "proposal_registry": str(self.root / "registry.json"), "rules": rules,
                      "resume": "oak-forge infra resume --campaign " + str(self.root)}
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
                "digest": self.digest(), "notes": self.notes(), "rules": rules}

    # --- resuming without the earlier conversation ----------------------------------

    def _output_log(self, folder, stage):
        """Where the current attempt of a stage wrote its output, without opening the workflow
        (a drifted one must still be readable)."""
        try:
            identity = digest(folder / "workflow.json")
        except OSError:
            return []
        attempts = read(folder / "attempts.json")["stages"] if (folder / "attempts.json").exists() else {}
        number = attempts.get(stage, 1)
        job = "flow-%s-%s%s" % (identity[:20], stage, "" if number == 1 else ".a%d" % number)
        path = folder / "runtime" / "jobs" / job / "output.log"
        return [str(path)] if path.exists() else []

    def _next(self, state):
        """What to do now, derived from state alone, for an Agent that remembers nothing."""
        command = lambda operation: "oak-forge infra %s --campaign %s" % (operation, self.root)
        active, category = state.get("active_candidate"), state.get("category")
        folder = self.root / "candidates" / active if active else self.root / SHARED
        failed = (state.get("failed_stages") or [None])[0]
        jobs = "oak-forge jobs --root %s status" % (folder / "runtime")
        step = lambda do, commands=(), read_first=(): {"do": do, "commands": list(commands), "read_first": list(read_first)}
        if state.get("integrity"):
            return step("frozen inputs changed: restore the listed files or start a new campaign; history stays readable",
                        read_first=state["integrity"]["drift"][:3])
        if category == "E_STALE_GOAL":
            return step("the bound goal changed: review it and freeze a new campaign")
        status = state.get("status")
        if status in ("not_started", "paused"):
            return step("continue the campaign", [command("run")])
        if status == "running":
            if (state.get("coordinator") or {}).get("alive") is False:
                return step("the coordinator is gone while the campaign was running: take it over", [command("run")])
            return step("a coordinator is running: wait, and poll with the cursor instead of re-reading everything",
                        [command("status") + " --since CURSOR"])
        if status == "budget_exhausted":
            return step("the budget is spent without an accepted candidate: report what was tried; new work needs a new campaign",
                        [command("digest")])
        if status == "completed":
            deliver = [str(self.root / "experience.json")]
            if self.frozen["task"].get("objective") and not state.get("closed") and not state.get("budget_exhausted"):
                return step("a candidate is accepted: deliver it, or register an on_accepted hypothesis to improve the objective",
                            [command("propose") + " --file FILE", command("run")], deliver)
            return step("a candidate is accepted: check its evaluation receipt and deliver it", read_first=deliver)
        if category == "E_FINAL_ACCEPTANCE":
            return step("final evaluation rejected the candidate: tuning is closed, report the result; do not retry or propose")
        if category == discipline.CATEGORY:
            return step("the implementation was written or reported badly: read the violations, fix them, redo implement",
                        [command("retry-stage") + ' --reason "WHAT WAS FIXED"', command("run")],
                        [str(folder / (DISCIPLINE_GATE + ".json"))])
        if category == "E_CANARY":
            return step("a tool accepted a deliberately broken input: fix the tool (a frozen tool needs a new campaign)",
                        [command("retry-stage") + ' --reason "WHAT WAS FIXED"', command("run")],
                        [str(folder / (str(failed) + ".json"))])
        kind = state.get("failure_class")
        if kind == "infrastructure":
            return step("a tool or the environment failed at stage %s: read its job log, check what it left behind, then retry "
                        "the stage or abandon the candidate" % failed,
                        [jobs, command("retry-stage") + ' --reason "CAUSE AND FIX"',
                         command("resolve") + ' --action abandon-candidate --reason "WHY"', command("run")],
                        self._output_log(folder, failed) if failed else [])
        if kind == "coordinator":
            return step("the coordinator could not read its own state; nothing was judged: run again", [command("run")])
        return step("no registered hypothesis fits the last public failure: read the digest, register a new hypothesis, run",
                    [command("digest"), command("propose") + " --file FILE", command("run")])

    def resume(self, max_chars=6000):
        """Everything needed to take the campaign over, in a fixed shape and a bounded size.

        It is for an Agent whose earlier conversation is gone. Lists that grow with the
        campaign show their newest entries and count the rest under `omitted`; nothing is cut
        silently, and the state, the next step and the rules are never what gives way.
        """
        if type(max_chars) is not int or max_chars < 2000:
            raise ValueError("max_chars must be an integer of at least 2000")
        task, state, history = self.frozen["task"], self.snapshot(), self.digest()
        clipped = [0]

        def clip(text, limit=TEXT_CLIP):
            if isinstance(text, str) and len(text) > limit:
                clipped[0] += 1
                return text[:limit - 1] + "…"
            return text

        def failing(candidate):
            """What the framework's own gates last said is wrong with this candidate."""
            last = candidate["rounds"][-1]
            found = [{"phase": phase, "category": view.get("category"), "failed_gates": view.get("failed_gates", []),
                      "values": {name: view["values"].get(name) for name in view.get("failed_gates", [])}}
                     for phase, view in last["gates"].items() if view.get("passed") is False]
            written = last.get("discipline") or {}
            if written.get("passed") is False:
                found.insert(0, {"phase": "implement", "category": discipline.CATEGORY,
                                 "violations": len(written.get("violations", []))})
            return found

        by_id = {candidate["candidate_id"]: candidate for candidate in history["candidates"]}
        lists = {
            "tried": [{"candidate": c["candidate_id"], "status": c["status"], "technique": c["technique"],
                       "hypothesis": clip(c["hypothesis"]), **({"rationale": clip(c["rationale"])} if "rationale" in c else {}),
                       "rounds": len(c["rounds"]), "failing": failing(c)} for c in reversed(history["candidates"])],
            "dead_ends": [{key: item[key] for key in ("candidate", "round", "technique", "category", "failed_gates")}
                          for item in reversed(history["dead_ends"])],
            "untried": sorted(({"id": p["id"], "hypothesis": clip(p["hypothesis"]), "triggered": p["triggered"],
                                **({"rationale": clip(p["rationale"])} if "rationale" in p else {})}
                               for p in history["not_run"]), key=lambda item: not item["triggered"]),
            "notes": [{key: note[key] for key in ("n", "kind", "text", "candidate", "actor") if key in note}
                      for note in reversed(self.notes()) if note["open"]]}
        shown = {name: min(len(items), RESUME_LIMITS[name]) for name, items in lists.items()}
        focus = state.get("active_candidate") or (state.get("best_candidate") or {}).get("candidate_id")
        integrity = state.get("integrity")
        attention = []
        for link in state.get("upstream", []):
            if link.get("reachable") is False:
                attention.append("upstream %s cannot be read at %s" % (link["name"], link["campaign"]))
            elif link["stale"]:
                attention.append("upstream %s now delivers %s; this campaign was measured against %s and its results hold for "
                                 "that one only. To follow the upstream, start a new campaign with this one as predecessor"
                                 % (link["name"], link["current_candidate"], link["pinned_candidate"]))
        stale = [item["campaign"] for item in state.get("dependents", []) if item["stale"]]
        if stale:
            attention.append("%d campaign(s) built on an earlier deliverable of this one: %s" % (len(stale), ", ".join(stale[:3])))
        previous = self.frozen.get("predecessor")
        core = {
            "view": "resume", "campaign": str(self.root), "goal": clip(task["goal"], 400),
            "target": {**{key: task["target"].get(key) for key in ("backend", "soc_model", "sdk_version")},
                       "kind": task["kind"], "scope": task["scope"]},
            "acceptance": {"final_gates": task["acceptance"]["gates"], "objective": task.get("objective")},
            "rules": ["Trust this brief and the files it points to over anything remembered from an earlier conversation"]
                     + self.RULES + (infra.DISCIPLINE_RULES if isinstance(task.get("discipline"), dict) else []),
            "state": {**{key: state[key] for key in ("status", "accepted", "accepted_candidate", "active_candidate",
                                                      "last_candidate", "phase", "round", "failure_class", "category",
                                                      "failed_stages", "automatic_replan", "closed") if key in state},
                      "candidates_used": state["budget"]["candidates_used"],
                      "max_candidates": state["budget"]["max_candidates"],
                      "wall_seconds_remaining": int(state["budget"]["wall_seconds_remaining"]),
                      **({"integrity": {"ok": False, "drifted": len(integrity["drift"])}} if integrity else {})},
            "next": self._next(state),
            **({"attention": attention} if attention else {}),
            **({"predecessor": {"campaign": previous["campaign"], "dead_ends": len(previous["dead_ends"]),
                                "candidates": len(previous["candidates"]), "see": "infra digest"}} if previous else {}),
            **({"focus": {"candidate": focus, "failing": failing(by_id[focus])}} if focus in by_id else {}),
            # Where the full material is. Paths are under `campaign`; commands take --campaign.
            "pointers": {"files": ["task.json", "registry.json", "notes.json", "audit.json", "shared/", "candidates/ID/"],
                         "commands": ["infra digest", "infra context --full", "infra note --kind KIND --text TEXT",
                                      "infra status --since CURSOR"]}}
        measure = lambda value: len(json.dumps(value, ensure_ascii=False, sort_keys=True))

        def build():
            return {**core, **{name: items[:shown[name]] for name, items in lists.items()},
                    "omitted": {**{name: len(items) - shown[name] for name, items in lists.items()},
                                "clipped_texts": clipped[0]}}

        body = build()
        while measure(body) + 64 > max_chars and any(shown.values()):
            # The longest list gives one entry at a time, so each keeps something for as long as it can.
            longest = max(RESUME_TRIM, key=lambda name: (shown[name], -RESUME_TRIM.index(name)))
            shown[longest] -= 1
            body = build()
        body["size"] = {"chars": 0, "max_chars": max_chars, "within": True}
        for _ in range(4):  # the size counts itself
            body["size"]["chars"] = measure(body)
            body["size"]["within"] = body["size"]["chars"] <= max_chars
        return body

    # --- trajectory digest --------------------------------------------------------

    def _gate_view(self, path, candidate_id):
        value = read(path)
        view = {key: value[key] for key in ("passed", "category", "failed_gates", "reason", "paired", "calibrated")
                if key in value}
        view["values"] = {name: item.get("value") for name, item in value.get("gates", {}).items()}
        view["verified"] = (value.get("task_sha256") == digest(self.root / "task.json")
                            and value.get("candidate_id") == candidate_id)
        return view

    def _discipline_view(self, path, candidate_id):
        value = read(path)
        view = {key: value[key] for key in ("passed", "violations", "fallbacks", "report") if key in value}
        view["verified"] = (value.get("task_sha256") == digest(self.root / "task.json")
                            and value.get("candidate_id") == candidate_id)
        return view

    def digest(self):
        """What every candidate tried and what the public gates said, in one fixed structure.

        It is assembled mechanically from gate feedback the framework wrote. No model
        summarises it, so nothing is lost or reinterpreted on the way to whoever plans the
        next hypothesis, and no final-evaluation measurement can enter it.
        """
        task = self.frozen["task"]
        objective = (task.get("objective") or {}).get("metric")
        registry = read(self.root / "registry.json").get("proposals", [])
        result = read(self.root / "result.json") if (self.root / "result.json").exists() else {}
        active = result.get("active_candidate")
        outcomes = self.outcomes()
        closed = {outcome["candidate_id"]: outcome for outcome in outcomes}
        candidates, curve, dead_ends = [], [], []
        for proposal in registry:
            name, folder = proposal["id"], self.root / "candidates" / proposal["id"]
            if not (folder / "proposal.json").exists():
                continue
            rounds = []
            log = read(folder / "attempts.json")["log"] if (folder / "attempts.json").exists() else []
            for entry in log:  # each retry that superseded a public gate ended one round
                gates = {}
                for gate, phase in PUBLIC_GATES.items():
                    path = folder / "attempts" / gate / ("a%d" % entry["superseded"].get(gate, 0)) / "outputs" / (gate + ".json")
                    if path.exists():
                        gates[phase] = self._gate_view(path, name)
                path = (folder / "attempts" / DISCIPLINE_GATE / ("a%d" % entry["superseded"].get(DISCIPLINE_GATE, 0))
                        / "outputs" / (DISCIPLINE_GATE + ".json"))
                written = {"discipline": self._discipline_view(path, name)} if path.exists() else {}
                if gates or written:
                    rounds.append({"round": len(rounds) + 1, "gates": gates, **written,
                                   "ended_by": {"actor": entry["actor"], "reason": entry["reason"]}})
            current = {phase: self._gate_view(folder / (gate + ".json"), name)
                       for gate, phase in PUBLIC_GATES.items() if (folder / (gate + ".json")).exists()}
            path = folder / (DISCIPLINE_GATE + ".json")
            written = {"discipline": self._discipline_view(path, name)} if path.exists() else {}
            if current or written or not rounds:
                rounds.append({"round": len(rounds) + 1, "gates": current, **written})
            outcome = closed.get(name)
            status = ("active" if outcome is None and name == active else
                      "open" if outcome is None else "accepted" if outcome["accepted"]
                      else "abandoned" if "resolution" in outcome else "closed")
            for item in rounds:
                performance = item["gates"].get("public_performance", {})
                value = ((performance.get("paired") or {}).get(objective) or {}).get("value", performance.get("values", {}).get(objective))
                curve.append({"candidate": name, "round": item["round"],
                              "gates_passed": sum(view.get("passed") is True for view in item["gates"].values()),
                              **({"objective": value} if objective else {})})
                for phase, view in item["gates"].items():
                    if view.get("category") in infra.PUBLIC_FAILURES:
                        dead_ends.append({"candidate": name, "round": item["round"], "technique": proposal["technique"],
                                          "parameters": proposal["parameters"], "phase": phase,
                                          "category": view["category"], "failed_gates": view.get("failed_gates", []),
                                          "values": view["values"]})
            candidates.append({"candidate_id": name, "status": status, "hypothesis": proposal["hypothesis"],
                               **({"rationale": proposal["rationale"]} if "rationale" in proposal else {}),
                               "technique": proposal["technique"], "parameters": proposal["parameters"],
                               **({"parent": proposal["parent"]} if "parent" in proposal else {}),
                               **({"category": outcome["category"]} if outcome and "category" in outcome else {}),
                               "rounds": rounds})
        not_run = [{**{key: proposal[key] for key in ("id", "hypothesis", "rationale", "technique", "on_failure",
                                                        "on_accepted", "parent", "priority") if key in proposal},
                    "triggered": self._triggered(proposal, outcomes)}
                   for proposal in registry if not (self.root / "candidates" / proposal["id"] / "proposal.json").exists()]
        audit = read(self.root / "audit.json")["events"] if (self.root / "audit.json").exists() else []
        return {"target": {"final_gates": task["acceptance"]["gates"],
                           "public": task["acceptance"].get("public", infra.DEFAULT_PUBLIC),
                           "paired": task["acceptance"].get("paired", {}), "objective": task.get("objective"),
                           # The terms a reader needs and every fallback path that is allowed to exist.
                           **({"discipline": {"glossary": task["discipline"].get("glossary", {}),
                                              "fallbacks": task["discipline"].get("fallbacks", {}),
                                              "tool_fallbacks_in_use": self.frozen.get("discipline", {}).get("fallbacks", [])}}
                              if isinstance(task.get("discipline"), dict) else {}),
                           **({"interfaces": [{key: item[key] for key in ("name", "role", "version", "conditions")}
                                              for item in self.frozen["interfaces"]]} if self.frozen.get("interfaces") else {}),
                           **({"upstream": self._upstream_state()} if self.frozen.get("upstream") else {})},
                **({"predecessor": self.frozen["predecessor"]} if self.frozen.get("predecessor") else {}),
                "candidates": candidates, "curve": curve, "dead_ends": dead_ends, "not_run": not_run,
                "interventions": [{key: event[key] for key in ("action", "stage", "candidate_id", "active_candidate",
                                                                "reason", "actor") if key in event} for event in audit]}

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
                argv = next(s["argv"] for s in workflow.plan["stages"] if s["id"] == stage)
                reference = read(Path(argv[argv.index("--reference") + 1])) if "--reference" in argv else None
                checked = assess(self.frozen["task"], phase, read(measurements), reference)
                if (value.get("task_sha256") == digest(self.root / "task.json")
                        and value.get("measurements_sha256") == digest(measurements)
                        and value.get("candidate_id") == candidate_id
                        and value.get("category") == checked.get("category") and not checked["passed"]):
                    category = value["category"]
                    public = category in infra.PUBLIC_FAILURES
                    return {"failure_class": "candidate" if public else "infrastructure", "category": category,
                            "automatic_replan": public,
                            "public_feedback": {"path": str(feedback), "sha256": digest(feedback)}}
        if failed == [DISCIPLINE_GATE] and states.get(stage) == "failed":
            feedback = workflow.workspace / (stage + ".json")
            published = workflow.workspace / (infra.OUTPUTS["implement"] + ".json")
            if feedback.exists() and published.exists():
                value = read(feedback)
                argv = next(s["argv"] for s in workflow.plan["stages"] if s["id"] == stage)
                sources = [argv[index + 1] for index, word in enumerate(argv[:-1]) if word == "--source"]
                checked = assess_implementation(self.frozen["task"], read(published), workflow.workspace, sources,
                                                read(workflow.workspace / "proposal.json"))
                if (value.get("task_sha256") == digest(self.root / "task.json")
                        and value.get("measurements_sha256") == digest(published)
                        and value.get("candidate_id") == candidate_id
                        and value.get("category") == checked["category"] == discipline.CATEGORY):
                    # The change is written or reported badly. That says nothing about the
                    # hypothesis, so it never selects another one: only the implementation is redone.
                    return {"failure_class": "candidate", "category": discipline.CATEGORY, "automatic_replan": False,
                            "public_feedback": {"path": str(feedback), "sha256": digest(feedback)}}
        if failed == ["evaluate"] and (states.get("evaluate") == "rejected" or self._final_verdict(workflow)):
            return {"failure_class": "final", "category": "E_FINAL_ACCEPTANCE", "automatic_replan": False}
        record = workflow.workspace / (stage + ".json")
        if stage.endswith("_canary") and states.get(stage) == "failed" and record.exists() \
                and read(record).get("refused") is False:
            return {"failure_class": "infrastructure", "category": "E_CANARY", "automatic_replan": False,
                    "stage_state": "failed", "negative_test": str(record),
                    "reason": "the tool accepted a deliberately broken input; fix the tool before trusting what it measures"}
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
                paired = (value.get("paired") or {}).get(metric)
                objective = ({"metric": metric, "value": paired["value"], "noise": paired["noise"]} if paired
                             else {"metric": metric, "value": read(measurements)[metric], "noise": 0.0})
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
        elif failure.get("category") == discipline.CATEGORY:
            state.update(accepted=False, failed_stages=result["failed_stages"],
                         next="fix what the gate reported, then infra retry-stage (it redoes implement); "
                              "or infra resolve to abandon the candidate")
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
        if failure["category"] == discipline.CATEGORY:
            # Nothing was measured, so nothing is concluded about the hypothesis: the candidate
            # stays open for a corrected implementation instead of being closed as a dead end.
            return self._stopped(failure, result, scope)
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
        kind = "discipline" if failure["category"] == discipline.CATEGORY else "public"
        receipt = workflow.retry(start, reason=kind + " gate failed: " + failure["category"], actor="campaign",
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
            # Re-running only the discipline gate would judge the same files again.
            stage = stage or ("implement" if state.get("category") == discipline.CATEGORY
                              else next(iter(state.get("failed_stages") or []), None))
            if stage is None:
                raise ValueError("name the stage to retry")
            if stage in infra.stage_ids(infra.shared_phases(self.frozen["task"]), self.frozen["task"], self.frozen["tools"]):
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
            stopped = state.get("failure_class") == "infrastructure" or state.get("category") == discipline.CATEGORY
            if state.get("status") != "needs_review" or not stopped or not active:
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
