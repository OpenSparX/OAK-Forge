"""Frozen Infra optimization campaigns; public feedback drives bounded candidates."""
from __future__ import annotations

import fcntl
import getpass
import json
import os
from contextlib import contextmanager
from pathlib import Path
import shutil
import sqlite3
import sys
import time

from . import briefing, catalog, delivery, discipline, goal, index, infra, journal, noop, records, submission as submission_mod
from .acceptance import check
from .artifacts import ArtifactStore
from .infra_gate import assess, assess_implementation, final_verdict
from .runtime.kernel import atomic_json, digest, owner, alive
from .workflow import Workflow

SHARED = "shared"
EXPLORE = "explore"  # explorations: development stages only, never evidence, never budget
GATES ={"inventory_gate": "inventory", "public_quality_gate": "public_quality",
         "public_performance_gate": "public_performance"}
PUBLIC_GATES = {gate: phase for gate, phase in GATES.items() if phase != "inventory"}
DISCIPLINE_GATE = "implement_gate"
# The resume brief shows at most this many of each list and counts what it leaves out.
RESUME_LIMITS = {"tried": 8, "dead_ends": 5, "untried": 8, "notes": 12, "explored": 5}
RESUME_TRIM = ("explored", "dead_ends", "tried", "untried", "notes")  # which list gives way first on a tie
FINAL = "E_FINAL_ACCEPTANCE"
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
    def create(cls, project, directory, *, hypotheses=None, predecessor=None, rebased_from=None):
        """Freeze a campaign from the project's current files.

        `hypotheses`, `predecessor` and `rebased_from` are set by rebase: the successor registers
        the earlier campaign's hypotheses instead of the project's list and names it as predecessor.
        """
        value = infra.load_project(project)
        if value["issues"]:
            raise ValueError("; ".join(value["issues"] + infra.remedies(value["issues"])))
        if hypotheses is not None:
            value["hypotheses"] = hypotheses
        if predecessor is not None:
            value["task"]["predecessor"] = str(Path(predecessor).resolve())
        goal_path = value["project"].get("goal_contract")
        binding = goal.bind(value["root"] / goal_path) if goal_path is not None else None
        if not value["hypotheses"] or len({p["id"] for p in value["hypotheses"]}) != len(value["hypotheses"]):
            raise ValueError("nonempty unique hypotheses required")
        if rebased_from is None and any(isinstance(p, dict) and "submission" in p for p in value["hypotheses"]):
            raise ValueError("a submission is registered with infra submit, which stores the files it judges; "
                             "it cannot be listed in hypotheses.json")
        known = []
        for proposal in value["hypotheses"]:
            infra.validate_proposal(proposal)
            cls._admit(proposal, known, value["task"])
            if binding:
                goal.validate_advances(binding["contract"], proposal.get("advances"))
            known.append(proposal["id"])
        root = Path(directory).resolve()
        ledger = cls._ledger_spec(value["root"], value["task"])
        if binding and Path(binding["path"]).resolve().is_relative_to(root):
            raise ValueError("active goal contract must be outside the campaign")
        root.mkdir(parents=True, exist_ok=False)
        # task, tools, resources and the registry are copied into the campaign, so the project's
        # own JSON files are provenance only: editing them later must not break this campaign.
        pins = catalog.pins(value["selection"]["selected"])
        tools = value["tools"]
        if rebased_from is not None:
            # Submissions carried from the predecessor are stored again here, so this campaign never
            # depends on files kept in another one. One that no longer fits the current tools is dropped.
            value["hypotheses"], dropped = cls._carry_submissions(root, value["task"], tools, value["hypotheses"])
            if dropped:
                rebased_from = {**rebased_from, "dropped_submissions": dropped}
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
                  **({"lease_hooks": value["project"]["lease_hooks"]} if value["project"].get("lease_hooks") else {}),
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
                  **({"holdout_ledger": ledger} if ledger else {}),
                  **({"rebased_from": rebased_from} if rebased_from else {}),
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
        campaign._sync_index()
        return campaign

    def _sync_index(self):
        """Best-effort update of the project-level SQLite subtask index."""
        try:
            index.index_campaign(self)
        except (OSError, sqlite3.Error):
            pass  # read-only project root or a busy index; every infra query re-indexes the registered campaigns

    @staticmethod
    def _store_submission(root, proposal_id, entry, task, tools, files, actor, carried_from=None, sources=None, skip=()):
        return submission_mod.store_submission(
            root, proposal_id, entry, task, tools, files, actor, carried_from=carried_from, sources=sources, skip=skip)

    @staticmethod
    def _submission_intact(proposal):
        return submission_mod.submission_intact(proposal)

    @classmethod
    def _carry_submissions(cls, root, task, tools, proposals):
        """Store a predecessor's submissions in a successor campaign; drop those that no longer fit."""
        kept, dropped = [], []
        for proposal in proposals:
            if not isinstance(proposal, dict) or "submission" not in proposal:
                kept.append(proposal)
                continue
            try:
                old = read(Path(proposal["submission"]["manifest"]))
                files = {item["name"]: {"path": item["stored"], "sha256": item["sha256"]} for item in old["files"]}
                sources = [{"path": s["stored"], "sha256": s["sha256"]} for s in old.get("sources", [])]
                submission = cls._store_submission(root, proposal["id"], old["entry"], task, tools, files,
                                                   old.get("submitted_by"), carried_from=proposal["submission"]["manifest"],
                                                   sources=sources)
            except (OSError, ValueError, KeyError, TypeError) as error:
                dropped.append({"id": proposal["id"], "reason": str(error)[:300]})
                continue
            kept.append({**proposal, "submission": submission})
        return kept, dropped

    @staticmethod
    def _ledger_spec(project_root, task):
        """Where the project's held-out reads are counted, shared by every campaign of the project.

        A new campaign on the same task (after input drift, after a rejection, or started by a
        colleague taking over) reads the same held-out data, so it must not start with a fresh
        budget. The ledger lives in the project, not in a campaign."""
        limit = task["budget"].get("holdout_uses")
        if limit is None:
            return None
        folder = (project_root / ".oak-forge" / "holdout-ledger").resolve()
        folder.mkdir(parents=True, exist_ok=True)
        if not os.access(folder, os.W_OK):
            raise ValueError("the held-out ledger is not writable: " + str(folder))
        spec = {"path": str(folder), "set": task["budget"].get("holdout_set", "default")}
        used = Campaign._ledger_entries(spec)
        if len(used) >= limit:
            campaigns = sorted({entry["campaign"] for entry in used})
            raise ValueError("the held-out budget of this project is spent: %d of %d reads used (by %s); another campaign "
                             "could only accept by reading the held-out data again. Report the result; new held-out data "
                             "needs its own budget.holdout_set" % (len(used), limit, ", ".join(campaigns)[:400]))
        return spec

    @staticmethod
    def _ledger_entries(spec):
        """Recorded reads of this held-out set. An unreadable entry counts as a read."""
        entries = []
        for path in sorted(Path(spec["path"]).glob("*.json")):
            try:
                entry = read(path)
                if entry.get("set") != spec["set"]:
                    continue
            except (OSError, ValueError, AttributeError):
                entry = {"campaign": str(path), "campaign_sha256": path.stem, "candidate_id": "", "unreadable": True}
            entries.append(entry)
        return entries

    def _ledger_record(self, outcome):
        """Record a final verdict that read the held-out data. Idempotent after a crash."""
        spec = self.frozen.get("holdout_ledger")
        if not spec or not (outcome["accepted"] or outcome.get("category") == "E_FINAL_ACCEPTANCE"):
            return
        path = Path(spec["path"]) / ("%s-%s.json" % (self.identity[:16], outcome["candidate_id"]))
        if not path.exists():
            atomic_json(path, {"set": spec["set"], "campaign": str(self.root), "campaign_sha256": self.identity,
                               "candidate_id": outcome["candidate_id"], "accepted": outcome["accepted"],
                               "closed_at": outcome["closed_at"]})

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

    def _registry_value(self):
        if digest(self.root / "registry.json") != read(self.root / "registry-freeze.json")["sha256"]:
            raise ValueError("proposal registry drift; use infra propose")
        return read(self.root / "registry.json")

    def _proposals(self):
        return self._registry_value()["proposals"]

    def _stamps(self):
        """When each proposal was registered, as the framework recorded it: how many candidates had
        closed by then and, with a held-out budget, how many held-out reads had been spent. The
        proposals frozen with the campaign have no stamp: they precede every outcome."""
        return read(self.root / "registry.json").get("registered", {})

    def proposals(self):
        with self._registry():
            return self._proposals()

    # --- audited hotfixes of producer tools ------------------------------------------

    def _hotfixable(self, phase):
        """The tool files a hotfix of `phase` may re-pin, or raise.

        Only the producer side may change after the freeze: the implement, compile and deploy tools,
        whose outputs every later phase judges with frozen tools (the same boundary as infra submit).
        A file that is also an input of a measuring tool, a gate, an asset, a Skill or the framework
        changes how candidates are judged, and that still needs infra rebase."""
        task, tools = self.frozen["task"], self.frozen["tools"]
        if phase not in infra.PRODUCER_PHASES or phase not in infra.candidate_phases(task):
            raise ValueError("a hotfix re-pins the tool files of a producer phase (%s); what judges candidates "
                             "only changes with infra rebase" % ", ".join(p for p in infra.PRODUCER_PHASES
                                                                           if p in infra.candidate_phases(task)))
        files = list(dict.fromkeys(item["path"] for item in tools.get(phase, {}).get("inputs", [])))
        if not files:
            raise ValueError("the %s tool declares no input files to re-pin; a changed command needs infra rebase" % phase)
        producer = [item["path"] for name in infra.PRODUCER_PHASES for item in tools.get(name, {}).get("inputs", [])]
        judging = {item["path"] for name, spec in tools.items() if name not in infra.PRODUCER_PHASES
                   for item in spec.get("inputs", [])}
        pinned = [pin["path"] for pin in self.frozen["pins"]]
        for path in files:
            if path in judging or pinned.count(path) != producer.count(path):
                raise ValueError("%s is pinned for more than the producer tools (a measuring tool or gate, an asset, a "
                                 "Skill or the framework): changing it changes how candidates are judged; use infra "
                                 "rebase" % path)
        return files

    def _hotfixes(self):
        """The recorded hotfixes, each checked again against the producer-side boundary."""
        path = self.root / "hotfixes.json"
        if not path.exists():
            return []
        if digest(path) != read(self.root / "hotfixes-freeze.json")["sha256"]:
            raise ValueError("hotfix record drift; hotfixes are recorded with infra hotfix")
        entries = read(path)["hotfixes"]
        for entry in entries:
            allowed = set(self._hotfixable(entry["phase"]))
            if any(item["path"] not in allowed for item in entry["files"]):
                raise ValueError("hotfix %s names a file outside the %s tool's inputs" % (entry["n"], entry["phase"]))
        return entries

    def _overrides(self):
        """{path: sha256} the hotfixes put in place of the frozen pins; the latest one of a file wins."""
        return {item["path"]: item["to"] for entry in self._hotfixes() for item in entry["files"]}

    def _effective(self):
        """The frozen campaign with hotfixed tool files at their recorded bytes: what new plans pin."""
        overrides = self._overrides()
        if not overrides:
            return self.frozen
        frozen = json.loads(json.dumps(self.frozen))
        for item in frozen["pins"] + [item for spec in frozen["tools"].values() for item in spec.get("inputs", [])]:
            if item["path"] in overrides:
                item["sha256"] = overrides[item["path"]]
        return frozen

    def hotfix(self, stage, *, reason, actor=None, rerun=False):
        """Re-pin a producer tool's files at their current bytes, with the reason, and go on.

        For long tasks a bug in a training or export script is close to certain, and a rebuilt
        campaign throws away hours of work although nothing about how candidates are judged changed.
        The guarantee of a verdict is about the judged bytes, so the producer side may be fixed: the
        entry records the files, their old and new hashes, the reason and who; candidates planned
        after it pin the new bytes, and their outcomes and delivery records list the hotfixes in force.
        With a task discipline the changed files are reviewed by its rules first. An open candidate
        was planned with the old bytes: --rerun abandons it (recorded) and registers its hypothesis
        again under a fresh id, so it runs next with the fixed tool."""
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("hotfix reason required: what was broken and what changed")
        actor, reason = actor or operator(), reason.strip()[:400]
        files = self._hotfixable(stage)
        with (self.root / "coordinator.lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("campaign coordinator already running; stop it before a hotfix") from None
            overrides = self._overrides()
            current = {path: (digest(path) if Path(path).is_file() else None) for path in files}
            if any(value is None for value in current.values()):
                raise ValueError("a %s tool file is missing: %s" % (stage, ", ".join(p for p, v in current.items() if v is None)))
            frozen = {pin["path"]: overrides.get(pin["path"], pin["sha256"]) for pin in self.frozen["pins"]}
            changed = [path for path in files if current[path] != frozen[path]]
            if not changed:
                raise ValueError("the %s tool files are the bytes already pinned; nothing to hotfix" % stage)
            others = [entry for entry in self.drift() if not any(entry == "campaign input drift: " + path for path in changed)]
            if others:
                raise ValueError("other frozen inputs changed too (%s): a hotfix covers only the %s tool's files"
                                 % ("; ".join(others[:3]), stage))
            config = self.frozen["task"].get("discipline")
            if isinstance(config, dict):
                reviewed = discipline.review(changed, config.get("fallbacks", {}), Path(self.frozen["project_root"]),
                                             discipline.gate_names(self.frozen["task"]))
                if reviewed["violations"]:
                    raise ValueError("the changed files do not pass the task's coding discipline: " + "; ".join(
                        "%s:%s %s" % (item["file"], item["line"], item["rule"]) for item in reviewed["violations"][:5]))
            state = self.snapshot()
            active = state.get("active_candidate") if state.get("status") in ("running", "paused", "needs_review") else None
            if active and not rerun:
                raise ValueError("candidate %s is open and was planned with the old bytes: pass --rerun to abandon it "
                                 "(recorded) and register its hypothesis again under a fresh id, or finish it first" % active)
            if (self.root / SHARED / "workflow.json").exists() and not self._shared_link():
                raise ValueError("the shared phases are still running with the old pins; finish them before a hotfix")
            entries = self._hotfixes()
            entry = {"n": len(entries) + 1, "phase": stage, "reason": reason, "actor": actor, "at": time.time(),
                     "after_outcomes": len(self.outcomes()),
                     "files": [{"path": path, "from": frozen[path], "to": current[path]} for path in changed]}
            abandoned = None
            if active:
                abandoned = next(p for p in self.proposals() if p["id"] == active)
                resolution = {"action": "abandoned", "reason": "hotfix %d of %s: %s" % (entry["n"], stage, reason),
                              "actor": actor, "at": entry["at"]}
                workflow = Workflow(self.root / "candidates" / active)
                try:
                    self._close(abandoned, workflow, {"accepted": False, "category": state.get("category") or "E_HOTFIX",
                                                      "automatic_replan": False,
                                                      "failed_stages": state.get("failed_stages", []),
                                                      "resolution": resolution})
                finally:
                    if workflow.kernel is not None:
                        workflow.kernel.close()
                self._save({"status": "paused", "accepted": None, "last_candidate": active, "resolution": resolution})
            atomic_json(self.root / "hotfixes.json", {"hotfixes": entries + [entry]})
            atomic_json(self.root / "hotfixes-freeze.json", {"sha256": digest(self.root / "hotfixes.json")})
            self._audit({"action": "hotfix", "n": entry["n"], "stage": stage, "files": entry["files"], "reason": reason,
                         "actor": actor, **({"abandoned": active} if active else {})})
        again = None
        if abandoned is not None:
            again = {**abandoned, "id": (abandoned["id"][:40] + "-hf%d" % entry["n"]),
                     "priority": max([p.get("priority", 0) for p in self.proposals()] + [0]) + 1}
            self._append(again, hotfix=entry["n"], rerun_of=abandoned["id"])
        return {"hotfix": entry["n"], "stage": stage, "files": entry["files"],
                **({"abandoned": active, "registered": again["id"]} if again else {}),
                "next": {"do": "run the campaign: candidates planned from now on pin the fixed %s tool" % stage,
                         "commands": ["oak-forge infra run --campaign %s" % self.root]}}

    def drift(self, first=False):
        """Frozen facts that no longer hold. Reading a campaign reports them; running it refuses.
        A producer tool file re-pinned by infra hotfix is checked against its hotfixed bytes."""
        found = []
        if digest(self.root / "campaign.json") != self.identity:
            found.append("frozen campaign drift")
        try:
            overrides = self._overrides()
        except (OSError, ValueError, KeyError, TypeError):
            overrides = {}
            found.append("hotfix record drift; hotfixes are recorded with infra hotfix")
        seen = set()
        for pin in [{**pin, "sha256": overrides.get(pin["path"], pin["sha256"])} for pin in self.frozen["pins"]]:
            if first and found:
                return found
            if (pin["path"], pin["sha256"]) in seen:
                continue  # the same file pinned by several tools is one fact
            seen.add((pin["path"], pin["sha256"]))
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

    def hotfix_phase(self, drift_entry):
        """The producer phase whose tool file a drift entry names, when infra hotfix could record it; else None."""
        prefix = "campaign input drift: "
        if not drift_entry.startswith(prefix):
            return None
        for phase in infra.PRODUCER_PHASES:
            try:
                if drift_entry[len(prefix):] in self._hotfixable(phase):
                    return phase
            except ValueError:
                continue
        return None

    def verify(self):
        found = self.drift(first=True)
        phase = self.hotfix_phase(found[0]) if found else None
        if phase and not (self.root / "successor.json").exists():
            raise ValueError('%s; it is a %s tool file: record the fix with oak-forge infra hotfix --campaign %s --stage %s '
                             '--reason "WHAT WAS BROKEN", or restore the file' % (found[0], phase, self.root, phase))
        if found and found[0].startswith("campaign input drift") and (self.root / "successor.json").exists():
            raise ValueError("%s; this campaign was continued in %s"
                             % (found[0], read(self.root / "successor.json")["campaign"]))
        if found and found[0].startswith("campaign input drift"):
            # The refusal names the way on: in the stress study a changed pinned input ended most runs.
            raise ValueError('%s; restore the file, or continue in a successor campaign frozen on the current files: '
                             'oak-forge infra rebase --campaign %s --out NEW_CAMPAIGN --reason "WHAT CHANGED"'
                             % (found[0], self.root))
        if found:
            raise ValueError(found[0])

    def propose(self, proposal):
        infra.validate_proposal(proposal)
        if "submission" in proposal:
            raise ValueError("a submission is registered with infra submit, which stores the files it judges")
        return self._append(proposal)

    def submit(self, proposal_id, entry, files, *, hypothesis, rationale=None, technique="submitted", advances=None,
               actor=None, sources=None, parameters=None, diff_from=None):
        """Register work made outside the campaign as a candidate, judged from its entry phase on.

        If `sources` are supplied (or submitted files are scannable source files) and the task enables
        `discipline`, source discipline review runs before the submission is accepted. Optional structured
        `parameters` and `diff_from` record composable recipe knobs and enable automatic `param_diff` attribution.
        """
        actor = actor or operator()
        infra.submission_slots(self.frozen["task"], self.frozen["tools"], entry)  # names the entries this task allows
        proposal = {"id": proposal_id, "hypothesis": hypothesis, "technique": technique,
                    "parameters": dict(parameters) if parameters else {},
                    **({"diff_from": diff_from} if diff_from is not None else {}),
                    **({"rationale": rationale} if rationale is not None else {}),
                    **({"advances": advances} if advances is not None else {}),
                    "submission": {"entry": entry, "manifest": "", "sha256": "0" * 64}}
        infra.validate_proposal(proposal)
        # The review does not follow imports into the campaign's frozen inputs (the task's own reference and kit).
        frozen = {pin["sha256"] for pin in self.frozen["pins"]}
        store = lambda value: value.update(submission=self._store_submission(
            self.root, proposal_id, entry, self.frozen["task"], self.frozen["tools"], files, actor, sources=sources,
            skip=frozen))
        result = self._append(proposal, before=store, submitted_by=actor)
        manifest = read(Path(proposal["submission"]["manifest"]))
        command = lambda operation: "oak-forge infra %s --campaign %s" % (operation, self.root)
        return {**result, "submission": {"entry": entry, "replaces": manifest["replaces"],
                                         "files": {item["name"]: item["sha256"] for item in manifest["files"]},
                                         **({"discipline_review": manifest["discipline_review"]}
                                            if "discipline_review" in manifest else {})},
                "next": {"do": "judge it: --only runs this submission and stops; a plain run judges it before other "
                               "eligible hypotheses and then goes on",
                         "commands": [command("run") + " --only " + proposal_id, command("run")]}}

    def reaffirm(self, proposal_id, *, rationale=None, actor=None):
        """Ask again for a stored submission to be judged: one carried over from a predecessor
        campaign, or one registered before the latest final rejection. Neither runs on its own.

        Bytes carried over by rebase were made from the inputs that changed; a submission registered
        before a rejection was chosen without that verdict. Whether such bytes still deserve a
        held-out read is the submitter's decision, made now, knowing both. Reaffirming changes
        nothing stored and copies nothing: it gives the same proposal a new registration stamp, which
        records the outcomes and held-out reads seen by then. In the continuation study an agent whose
        submission was held had to copy the same files in again under a new id."""
        actor = actor or operator()
        self.verify()
        state = self.snapshot()
        if state.get("category") == "E_STALE_GOAL":
            raise ValueError(goal.STALE["reason"])
        if self._closed(state):
            raise ValueError("closed campaign: final evaluation cannot become development feedback")
        if rationale is not None and (not isinstance(rationale, str) or not rationale.strip()):
            raise ValueError("a rationale, when given, says why these bytes deserve a verdict now")
        with self._registry(exclusive=True):
            registry = self._registry_value()
            proposal = next((p for p in registry["proposals"] if p["id"] == proposal_id), None)
            if proposal is None or "submission" not in proposal:
                raise ValueError("this campaign has no stored submission %s; infra submit stores new files" % proposal_id)
            if (self.root / "candidates" / proposal_id / "proposal.json").exists():
                raise ValueError("%s has already started as a candidate; its verdict is reached once" % proposal_id)
            if not self._submission_intact(proposal):
                raise ValueError("%s %s" % (proposal_id, self.HELD["changed"]))
            outcomes = self.outcomes()
            held = self._held(proposal, outcomes, registry.get("registered", {}))
            stamp = {"at": time.time(), "after_outcomes": len(outcomes), "submitted_by": actor, "reaffirmed": True,
                     **({"rationale": rationale.strip()[:400]} if rationale else {})}
            if "holdout_uses" in self.frozen["task"]["budget"]:
                stamp["holdout_used"] = self._holdout_used()
            registry.setdefault("registered", {})[proposal_id] = stamp
            atomic_json(self.root / "registry.json", registry)
            atomic_json(self.root / "registry-freeze.json", {"sha256": digest(self.root / "registry.json")})
        self._audit({"action": "reaffirm", "candidate_id": proposal_id, "was_held": held, "actor": actor,
                     **({"holdout_used": stamp["holdout_used"]} if "holdout_used" in stamp else {})})
        command = "oak-forge infra run --campaign %s" % self.root
        return {"reaffirmed": proposal_id, "was_held": held, "carried": self._carried(proposal),
                "campaign_sha256": self.identity,
                **({"after_holdout_reads": stamp["holdout_used"]} if "holdout_used" in stamp else {}),
                "next": {"do": "judge it: --only runs this submission and stops", "commands": [command + " --only " + proposal_id]}}

    def _append(self, proposal, before=None, **stamped):
        """Register a validated proposal: the shared path of propose and submit."""
        self.verify()
        state = self.snapshot()
        if state.get("category") == "E_STALE_GOAL":
            raise ValueError(goal.STALE["reason"])
        if self.goal_binding:
            goal.validate_advances(self.goal_binding["contract"], proposal.get("advances"))
        if self._closed(state):
            raise ValueError("closed campaign: final evaluation cannot become development feedback")
        with self._registry(exclusive=True):
            registry = self._registry_value()
            self._admit(proposal, [p["id"] for p in registry["proposals"]], self.frozen["task"])
            if before is not None:
                before(proposal)
            registry["proposals"].append(proposal)
            # A hypothesis registered after a held-out read may have been chosen knowing its verdict.
            # The stamp says so; it is what lets such a hypothesis run after a final rejection at all.
            stamp = {"at": time.time(), "after_outcomes": len(self.outcomes()), **stamped}
            if "holdout_uses" in self.frozen["task"]["budget"]:
                stamp["holdout_used"] = self._holdout_used()
            registry.setdefault("registered", {})[proposal["id"]] = stamp
            atomic_json(self.root / "registry.json", registry)
            atomic_json(self.root / "registry-freeze.json", {"sha256": digest(self.root / "registry.json")})
        self._sync_index()
        return {"registered": proposal["id"], "campaign_sha256": self.identity,
                **({"after_holdout_reads": stamp["holdout_used"]} if "holdout_used" in stamp else {})}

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

    def snapshot(self, check_records=False):
        """Current state. Never fails on drift, so the history of an old campaign stays readable.

        With `check_records`, also every stored public gate record checked against what the framework recorded
        when it was written (receipts, runtime ledger, archived outcome, recomputed values): an edited record
        is reported here and is never counted by promotion, early stopping or the project leaderboard."""
        result = read(self.root / "result.json") if (self.root / "result.json").exists() else {"status": "not_started"}
        result.update(campaign=str(self.root), campaign_sha256=self.identity,
                      scope=self.frozen["task"]["scope"], budget=self.budget())
        found = self.drift()
        edited = records.contradictions(self.root) if check_records else []
        if found or edited:
            result["integrity"] = {"ok": False, **({"drift": found} if found else {}),
                                   **({"records": edited} if edited else {}),
                                   "note": ("history is readable; run, propose and retry need intact inputs" if found else
                                            "these records contradict the framework's receipts; promotion, early "
                                            "stopping and the leaderboard ignore them")}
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
        if (self.root / "successor.json").exists():
            result["successor"] = read(self.root / "successor.json")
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
        value = {"candidates_used": used, "max_candidates": task["budget"]["max_candidates"],
                 "wall_seconds_remaining": max(0, self.frozen["created_at"] + task["budget"]["wall_seconds"] - time.time())}
        if "holdout_uses" in task["budget"]:
            value.update(holdout_used=self._holdout_used(), holdout_uses=task["budget"]["holdout_uses"])
        return value

    def _holdout_used(self):
        """Final evaluations that read the held-out data and gave a verdict: every acceptance and
        the rejection that closes the campaign. A crashed or malformed evaluation gave none.
        With a project ledger, the reads of every campaign of the project count."""
        own = {(self.identity, outcome["candidate_id"]) for outcome in self.outcomes()
               if outcome["accepted"] or outcome.get("category") == "E_FINAL_ACCEPTANCE"}
        spec = self.frozen.get("holdout_ledger")
        if not spec:
            return len(own)
        recorded = {(entry["campaign_sha256"], entry["candidate_id"]) for entry in self._ledger_entries(spec)}
        return len(own | recorded)

    def _holdout_remaining(self):
        """Held-out reads left, or None when the task declares no held-out budget."""
        limit = self.frozen["task"]["budget"].get("holdout_uses")
        return None if limit is None else max(0, limit - self._holdout_used())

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
        self._sync_index()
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

    def _waiting(self, reason):
        """Registered submissions held for `reason` (see _held). Empty when the registry cannot be read:
        the next step must stay derivable for a drifted campaign."""
        try:
            outcomes, stamps = self.outcomes(), self._stamps()
            return [p["id"] for p in self.proposals() if self._held(p, outcomes, stamps) == reason]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def _next(self, state):
        return briefing.next_step(self, state)

    def guide(self, result=None):
        """A state as `infra run` and `infra status` print it: with what is left to spend and the next step."""
        state = self.snapshot(check_records=True)
        if result is not None and "integrity" in state:
            result = {**result, "integrity": state["integrity"]}
        return {**(state if result is None else result), "budget": state["budget"], "next": self._next(state)}

    def resume(self, max_chars=6000):
        return briefing.resume_brief(self, max_chars=max_chars)

    def digest(self):
        return briefing.build_digest(self)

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

    def _incumbent_link(self):
        """The accepted candidate a challenger is timed against in the same job, when a promotion rule asks for it."""
        promote = self.frozen["task"]["acceptance"].get("promote") or {}
        if not any(infra.same_job(self.frozen["task"], phase) for phase in promote):
            return None
        best = self.best(accepted_only=True)
        if best is None:
            return None
        link = self._parent_link(best["candidate_id"])
        # Pin the receipted outputs themselves: the challenger is timed against exactly these bytes.
        outputs = {}
        for name, item in link["receipts"].items():
            try:
                outputs[name] = [{"path": output["path"], "sha256": output["sha256"]}
                                 for output in read(Path(item["path"]))["outputs"]]
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return {**link, "outputs": outputs}

    def _parent_link(self, candidate_id):
        folder = self.root / "candidates" / candidate_id
        receipts = {path.stem: {"path": str(path), "sha256": digest(path)}
                    for path in sorted((folder / "receipts").glob("*.json"))}
        return {"candidate_id": candidate_id, "workspace": str(folder), "receipts": receipts,
                "outcome": {"path": str(folder / "outcome.json"), "sha256": digest(folder / "outcome.json")}}

    # --- failure classification ---------------------------------------------------

    def _final_verdict(self, workflow):
        """Did a failed evaluator job still publish a well-formed measurement the contract rejects?

        Uses the same computation as the evaluation receipt (infra_gate.final_verdict), so a
        paired gate is judged on the statistic the framework computes, never on the raw report.
        A crash after an accepting or malformed measurement is an environment failure.
        """
        try:
            measurements = read(workflow.workspace / (infra.OUTPUTS["evaluate"] + ".json"))
            verdict = final_verdict(self.frozen["task"], measurements, workflow.workspace)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return False
        return verdict.get("passed") is False and verdict.get("category") == "E_FINAL_ACCEPTANCE"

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
                camp_arg = Path(argv[argv.index("--campaign") + 1]) if "--campaign" in argv else None
                incumbent = argv[argv.index("--incumbent") + 1] if "--incumbent" in argv else None
                checked = assess(self.frozen["task"], phase, read(measurements), reference,
                                 campaign_root=camp_arg, candidate_id=candidate_id, incumbent_id=incumbent)
                if (value.get("task_sha256") == digest(self.root / "task.json")
                        and value.get("measurements_sha256") == digest(measurements)
                        and value.get("candidate_id") == candidate_id
                        and value.get("category") == checked.get("category") and not checked["passed"]):
                    category = value["category"]
                    public = category in (infra.PUBLIC_FAILURES | {infra.NOT_PROMOTED})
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
        if failed == [infra.NO_OP_GATE] and states.get(stage) == "failed":
            record = workflow.workspace / (infra.NO_OP_GATE + ".json")
            argv = next(s["argv"] for s in workflow.plan["stages"] if s["id"] == stage)
            artifacts = [argv[index + 1] for index, word in enumerate(argv[:-1]) if word == "--artifact"]
            if record.exists():
                # Recomputed here from the bytes and the judged candidates' receipts, not taken from the record.
                checked = noop.compare(self.root, candidate_id, workflow.workspace, artifacts)
                value = read(record)
                if checked["same_as"] and value.get("same_as") == checked["same_as"] and value.get("candidate_id") == candidate_id:
                    return {"failure_class": "candidate", "category": infra.NO_OP, "automatic_replan": False,
                            "same_as": checked["same_as"], "evidence": {"path": str(record), "sha256": digest(record)}}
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
        error = (result.get("stage_errors") or {}).get(stage)
        return {"failure_class": "infrastructure",
                "category": {"compile": "E_COMPILE", "deploy": "E_DEPLOYMENT"}.get(stage, "E_TOOL"),
                "automatic_replan": False, "stage_state": states.get(stage),
                **({"stage_error": error} if error else {}),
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
                objective = ({"metric": metric, "value": paired["value"], "noise": paired.get("noise", 0.0)} if paired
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
            if "submission" in proposal:
                outcome["submitted"] = {"entry": proposal["submission"]["entry"]}
            if (workflow.plan.get("infra") or {}).get("hotfixes"):
                outcome["hotfixes"] = workflow.plan["infra"]["hotfixes"]
            if "holdout_uses" in self.frozen["task"]["budget"] and (verdict["accepted"] or verdict.get("category") == FINAL):
                # How many held-out reads came before this verdict, project-wide. A candidate judged after
                # earlier reads was chosen by someone who knew their verdicts; the delivery record says so.
                outcome["holdout_reads_before"] = self._holdout_used()
            atomic_json(path, outcome)
        self._ledger_record(outcome)
        archive = ArtifactStore(self.root / "artifacts").put(path, proposal["id"], {"campaign_sha256": self.identity})
        self._sync_index()
        return outcome, archive

    # --- delivery -----------------------------------------------------------------

    def _stated(self, fields, taken, required=()):
        return delivery.validate_stated(fields, taken, required)

    def deliver(self, out, artifacts, candidate=None, actor=None, fields=None):
        record = delivery.deliver_candidate(self, out, artifacts, candidate=candidate, actor=actor or operator(), fields=fields)
        self._sync_index()
        return record

    def decline(self, out, *, reason, fields=None, actor=None):
        record = delivery.decline_delivery(self, out, reason=reason, fields=fields, actor=actor or operator())
        self._sync_index()
        return record

    # --- exploration: development feedback that is neither evidence nor budget ------

    def explorations(self):
        """Every exploration of this campaign, oldest first, as the framework summarised it."""
        folder = self.root / EXPLORE
        values = []
        for path in sorted(folder.glob("*/exploration.json")) if folder.is_dir() else []:
            summary = path.parent / "summary.json"
            values.append(read(summary) if summary.exists() else {**read(path), "status": "unfinished"})
        return values

    def _explore_folder(self, name):
        base = self.root / EXPLORE
        base.mkdir(exist_ok=True)
        with (base / "explore.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            number = 1 + sum(path.is_dir() for path in base.iterdir())
            folder = base / ("%04d-%s" % (number, name))
            folder.mkdir()
        return folder

    def explore(self, proposal=None, *, until=None, resume=None, timeout_s=3600, interval=.1, actor=None):
        """Run a hypothesis's development stages on a workspace of its own, without making it a candidate.

        The same frozen tools, inputs, public gates and discipline review run as for a candidate, so
        the feedback is the feedback a candidate would get; the evaluate stage is not in the plan, so
        no held-out data is read. Nothing is registered, no candidate is spent and no outcome is
        written: an exploration is development feedback, not evidence, and it never selects a
        hypothesis. It exists so that tuning does not need a full candidate per attempt (in the
        stress study the framework arm ran a third as many tuning jobs). To keep a result, register
        the proposal with infra propose; the candidate re-runs these stages and its verdict counts.
        It may run while the coordinator runs a candidate: device leases are shared lock files.
        """
        if timeout_s <= 0:
            raise ValueError("positive exploration timeout required")
        if sys.platform != "linux":
            raise ValueError("exploration runs stage jobs and requires Linux")
        actor = actor or operator()
        self.verify()
        state = self.snapshot()
        if state.get("category") == "E_STALE_GOAL":
            raise ValueError(goal.STALE["reason"])
        if self._closed(state):
            raise ValueError("closed campaign: nothing explored here could become a candidate; report the result")
        wall = state["budget"]["wall_seconds_remaining"]
        if wall <= 0:
            raise ValueError("the campaign's wall-clock budget is spent")
        task = self.frozen["task"]
        if resume is not None:
            folder = (self.root / EXPLORE / str(resume)).resolve()
            if folder.parent != (self.root / EXPLORE).resolve() or not (folder / "workflow.json").exists():
                raise ValueError("no exploration to resume: " + str(resume))
            record = read(folder / "exploration.json")
            workflow = Workflow(folder)
        else:
            if not isinstance(proposal, dict):
                raise ValueError("an exploration needs a proposal: --file PROPOSAL.json")
            if "submission" in proposal:
                raise ValueError("an exploration runs a hypothesis's own stages; work made outside the campaign is "
                                 "judged with infra submit")
            infra.validate_proposal({key: value for key, value in proposal.items() if key != "parent"})
            undefined = infra.term_issues(task, proposal)
            if undefined:
                raise ValueError(undefined[0])
            parent = None
            if "parent" in proposal:
                if not (self.root / "candidates" / str(proposal["parent"]) / "outcome.json").exists():
                    raise ValueError("an exploration's parent must be a closed candidate of this campaign")
                parent = self._parent_link(proposal["parent"])
            shared = self._shared_link()
            phases = infra.exploration_phases(task, shared)
            if until is not None and until not in phases:
                raise ValueError("an exploration may stop after one of: " + ", ".join(phases))
            folder = self._explore_folder(proposal["id"])
            atomic_json(folder / "proposal.json", proposal)
            record = {"exploration": folder.name, "id": proposal["id"], "technique": proposal["technique"],
                      "parameters": proposal["parameters"], **({"parent": proposal["parent"]} if parent else {}),
                      "until": until, "actor": actor, "started_at": time.time(), "evidence": False}
            atomic_json(folder / "exploration.json", record)
            atomic_json(folder / "source.json", infra.explore_plan(self._effective(), proposal, folder, self.root, shared,
                                                                     parent, until))
            workflow = Workflow.create(folder / "source.json", folder)
        try:
            result = workflow.run(timeout_s=min(timeout_s, wall), interval=interval)
        finally:
            if workflow.kernel is not None:
                workflow.kernel.close()
        summary = self._explored(folder, record, result)
        atomic_json(folder / "summary.json", summary)
        return summary

    def _explored(self, folder, record, result):
        """What the framework's own gates said about an exploration, in the shape the digest shows."""
        gates, failing = {}, []
        for gate, phase in PUBLIC_GATES.items():
            path = folder / (gate + ".json")
            if path.exists():
                view = briefing._gate_view(self.root, path, record["id"])
                gates[phase] = view
                if view.get("passed") is False:
                    failing.append({"phase": phase, "category": view.get("category"),
                                    "failed_gates": view.get("failed_gates", []),
                                    "values": {name: view["values"].get(name) for name in view.get("failed_gates", [])}})
        path = folder / (DISCIPLINE_GATE + ".json")
        if path.exists():
            view = briefing._discipline_view(self.root, path, record["id"])
            if view.get("passed") is False:
                failing.insert(0, {"phase": "implement", "category": discipline.CATEGORY,
                                   "violations": len(view.get("violations", []))})
        objective, value = (self.frozen["task"].get("objective") or {}).get("metric"), None
        if objective and "public_performance" in gates:
            view = gates["public_performance"]
            value = ((view.get("paired") or {}).get(objective) or {}).get("value", view["values"].get(objective))
        status = result.get("status")
        passed = status == "completed" and not failing
        command = lambda operation: "oak-forge infra %s --campaign %s" % (operation, self.root)
        if passed:
            then = {"do": "the development stages passed: to make this a candidate, register the same parameters under a "
                          "fresh hypothesis id and run; the candidate re-runs these stages and only its verdict counts",
                    "commands": [command("propose") + " --file FILE", command("run")]}
        elif status == "paused":
            then = {"do": "the exploration ran out of time with its jobs retained: resume it",
                    "commands": [command("explore") + " --resume " + folder.name]}
        elif failing:
            then = {"do": "a public gate failed on development data: read the failing values, try another variant",
                    "commands": [command("explore") + " --file FILE"]}
        else:
            then = {"do": "a stage failed without a gate verdict: read its job log; nothing was learned about the hypothesis",
                    "commands": ["oak-forge jobs --root %s status" % (folder / "runtime"), command("explore") + " --file FILE"]}
        return {**record, "status": status, "ended_at": time.time(), "passed_public": passed,
                "gates": gates, "failing": failing, **({"objective": value} if objective else {}),
                **{key: result[key] for key in ("failed_stages", "stage_errors") if result.get(key)},
                "workspace": str(folder), "counts_against": [], "next": then,
                "note": "development feedback only: not evidence, not a candidate, no held-out read"}

    # --- successor campaigns ---------------------------------------------------------

    def _lead(self):
        """The best candidate by public rank, if it passed any public gate. A successor re-measures it
        first when it is a hypothesis (its stages run again on the changed inputs); a submission is
        fixed bytes made from the old inputs, so rebase reports it as stale and does not re-judge it."""
        best = self.best()
        if best is None or "resolution" in best:
            return None
        if not best["accepted"] and not (best.get("public") or {}).get("gates_passed"):
            return None
        return best["candidate_id"]

    def rebase(self, out, *, reason, actor=None):
        """Continue in a successor campaign frozen on the project's current files.

        For input drift (a replaced baseline, a fixed tool, a new asset), a stale upstream, or a
        campaign that cannot go on for another stated reason. The successor is an ordinary campaign
        created from the project as it is now, with three things carried over: this campaign as its
        predecessor (candidates, dead ends and open notes as context, never as evidence), every
        hypothesis registered here, and the project's held-out ledger, which every campaign shares
        anyway. When the best candidate here is a hypothesis, it becomes the successor's first, so the
        first thing the successor does is run its stages again on the changed inputs. In the stress
        study a pinned input that changed stopped the campaign, and most agents then delivered nothing.

        Submissions are stored again but do not run on their own: their bytes were made from the
        inputs that changed, and judging them again measures old work against new inputs. In the
        continuation study every successor first re-judged the predecessor's best submission; six of
        seven failed a public gate and one passed a public check on the images it was trained on and
        spent a held-out read. The submitter reaffirms one (infra submit --reaffirm) to judge it anyway.
        """
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("rebase reason required")
        actor, reason = actor or operator(), reason.strip()[:400]
        with (self.root / "coordinator.lock").open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("campaign coordinator already running; stop it before rebasing") from None
            if (self.root / "successor.json").exists():
                raise ValueError("this campaign was already continued in " + read(self.root / "successor.json")["campaign"])
            registry, lead, stale = self.proposals(), self._lead(), None
            if lead and "submission" in next(p for p in registry if p["id"] == lead):
                stale, lead = lead, None
            proposals = []
            if lead:
                first = {key: value for key, value in next(p for p in registry if p["id"] == lead).items()
                         if key not in ("parent", "on_failure", "on_accepted")}
                first["priority"] = max([p.get("priority", 0) for p in registry] + [0]) + 1
                proposals.append(first)
            proposals += [p for p in registry if p["id"] != lead]
            project = Path(self.frozen["project_root"])
            current = read(project / "hypotheses.json")
            known = {p["id"] for p in proposals}
            proposals += [p for p in current if isinstance(p, dict) and p.get("id") not in known]
            rebased = {"campaign": str(self.root), "campaign_sha256": self.identity, "reason": reason, "actor": actor,
                       "at": time.time(), "drift": self.drift(), "lead": lead, "status": self.snapshot().get("status"),
                       **({"stale_lead": stale} if stale else {})}
            successor = Campaign.create(project, out, hypotheses=proposals, predecessor=self.root, rebased_from=rebased)
            atomic_json(self.root / "successor.json", {"campaign": str(successor.root), "campaign_sha256": successor.identity,
                                                       "reason": reason, "actor": actor, "at": rebased["at"], "lead": lead,
                                                       **({"stale_lead": stale} if stale else {})})
            self._audit({"action": "rebase", "successor": str(successor.root), "reason": reason, "actor": actor})
        dropped = successor.frozen.get("rebased_from", {}).get("dropped_submissions", [])
        carried = [p["id"] for p in successor.proposals() if "submission" in p]
        command = lambda operation: "oak-forge infra %s --campaign %s" % (operation, successor.root)
        if carried:
            then = {"do": "submissions carried over (%s) were made from the old inputs and run only if reaffirmed. Submit "
                          "work made against the current inputs, or reaffirm stored bytes you still believe hold; a plain "
                          "run judges the registered hypotheses%s" % (", ".join(carried), " (the lead first)" if lead else ""),
                    "commands": [command("submit") + " --id ID --entry PHASE --file NAME=PATH --hypothesis TEXT --run",
                                 command("submit") + " --reaffirm ID --run", command("run")]}
        else:
            then = {"do": "run the successor" + ("; it re-measures the lead first" if lead else ""), "commands": [command("run")]}
        return {"successor": str(successor.root), "lead": lead, **({"stale_lead": stale} if stale else {}),
                "drift": rebased["drift"], "registered": [p["id"] for p in successor.proposals()],
                **({"carried_submissions": carried} if carried else {}),
                **({"dropped_submissions": dropped} if dropped else {}),
                "budget": successor.budget(), "next": then}

    # --- candidate selection ------------------------------------------------------

    def _closed(self, state):
        """Final evaluation has spoken: a rejection that left tuning closed, or the first acceptance when
        no objective is set. A rejection with held-out reads left keeps tuning open (see _rejected)."""
        # An early stop ends automatic tuning, not the campaign: new work may still be registered, and
        # judged when someone gives the reason to go past patience. In V0.4 it closed the campaign, so a
        # later submission was refused as if final evaluation had spoken.
        if (state.get("closed") and not state.get("early_stopped")) or (state.get("category") == FINAL
                                                                       and not state.get("tuning_open")):
            return True
        return state.get("status") == "completed" and not self.frozen["task"].get("objective")

    @staticmethod
    def _rejections(outcomes):
        """Sequence numbers of the final rejections that stand (an abandoned candidate is not one)."""
        return [outcome["sequence"] for outcome in outcomes if outcome.get("category") == FINAL and "resolution" not in outcome]

    @staticmethod
    def _carried(proposal):
        """Was this submission stored again from a predecessor campaign, so made before its inputs changed?"""
        try:
            return "carried_from" in read(Path(proposal["submission"]["manifest"]))
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def _held(self, proposal, outcomes, stamps):
        """Why a registered, unjudged submission waits for its submitter instead of running, or None.

        "changed": a stored copy is not the submitted bytes, so it can never be judged.
        "carried": rebase stored it again from the predecessor; it was made from the inputs that changed.
        "registered_before_rejection": it was registered before the latest final rejection, so it was
        chosen without that verdict. The last two run once the submitter reaffirms them (reaffirm)."""
        if not proposal.get("submission") or (self.root / "candidates" / proposal["id"] / "proposal.json").exists():
            return None
        if not self._submission_intact(proposal):
            return "changed"
        stamp = (stamps or {}).get(proposal["id"]) or {}
        if self._carried(proposal) and not stamp.get("reaffirmed"):
            return "carried"
        rejections = self._rejections(outcomes)
        if rejections and stamp.get("after_outcomes", 0) < rejections[-1]:
            return "registered_before_rejection"
        return None

    HELD = {"changed": "has a stored copy that is no longer the submitted bytes and can never be judged; submit the files "
                       "under a fresh id",
            "carried": "was carried over from the predecessor campaign: its bytes were made from the inputs that changed, "
                       "so it does not run on its own",
            "registered_before_rejection": "was registered before the latest final rejection, so it was chosen without that "
                                           "verdict and does not run on its own"}

    def _triggered(self, proposal, outcomes, stamps=None):
        by_id = {outcome["candidate_id"]: outcome for outcome in outcomes}
        parent = proposal.get("parent")
        if parent is not None and parent not in by_id:
            return False
        accepted = any(outcome["accepted"] for outcome in outcomes)
        # A final rejection read the held-out data, so it starts nothing by itself: a hypothesis
        # registered before the latest rejection does not run because of it. One registered after
        # it was chosen by someone who knew the verdict, and its registration stamp says so.
        rejections = self._rejections(outcomes)
        stamp = (stamps or {}).get(proposal["id"]) or {}
        if rejections and stamp.get("after_outcomes", 0) < rejections[-1]:
            return False
        if proposal.get("submission"):
            # Someone asked for exactly these bytes to be judged. That is not automatic selection, so
            # it waits for no public failure; it still waits for a rejection it was registered before.
            # Stored bytes that changed since can never be judged, so such a submission never runs.
            # Bytes carried over by rebase were made from the inputs that changed: they run only when
            # the submitter reaffirms them. In the continuation study each successor ran the stale
            # lead first, and one spent a held-out read on it.
            if self._carried(proposal) and not stamp.get("reaffirmed"):
                return False
            return self._submission_intact(proposal)
        if proposal.get("on_accepted"):
            return by_id[parent]["accepted"] if parent else accepted
        # A candidate an operator abandoned is not development feedback, and neither is a final rejection,
        # nor a no-op, which measured nothing: the feedback in force is the last real verdict before it.
        judged = [outcome for outcome in outcomes if "resolution" not in outcome
                  and outcome.get("category") not in (FINAL, infra.NO_OP)]
        reference = by_id[parent] if parent else judged[-1] if judged else None
        if proposal.get("on_failure"):
            return bool(reference) and bool(reference.get("automatic_replan")) \
                and reference.get("category") in proposal["on_failure"]
        # A starting hypothesis, or a fresh start registered after a final rejection.
        return (reference is None or bool(rejections)) and not accepted

    def _select(self, registry, router=None, only=None):
        outcomes, stamps = self.outcomes(), self._stamps()
        closed = {outcome["candidate_id"] for outcome in outcomes}
        eligible = [(index, proposal) for index, proposal in enumerate(registry)
                    if proposal["id"] not in closed and (only is None or proposal["id"] == only)
                    and self._triggered(proposal, outcomes, stamps)]
        if not eligible:
            return None
        if only is not None:
            return eligible[0][1]
        # Finish a candidate that already spent budget, then a submission someone is waiting for,
        # then priority, then registration order.
        started = lambda proposal: (self.root / "candidates" / proposal["id"] / "proposal.json").exists()
        default = max(eligible, key=lambda item: (started(item[1]), "submission" in item[1], item[1].get("priority", 0),
                                                  -item[0]))[1]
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

    def runnable(self, proposal_id):
        """Can the coordinator judge exactly this proposal now? Returns it, or says why not and what to do.

        An open candidate (one that already spent budget) can always finish. Otherwise the proposal
        must be eligible as the coordinator would select it: a held submission names reaffirm."""
        proposal = next((p for p in self.proposals() if p["id"] == proposal_id), None)
        if proposal is None:
            raise ValueError("not a registered proposal of this campaign: " + str(proposal_id))
        folder = self.root / "candidates" / proposal_id
        if (folder / "outcome.json").exists():
            raise ValueError("%s was already judged; its verdict stands" % proposal_id)
        if (folder / "proposal.json").exists():
            return proposal
        outcomes, stamps = self.outcomes(), self._stamps()
        held = self._held(proposal, outcomes, stamps)
        if held == "changed":
            raise ValueError("%s %s" % (proposal_id, self.HELD[held]))
        if held:
            raise ValueError("%s %s. To have these stored bytes judged anyway: oak-forge infra submit --campaign %s "
                             "--reaffirm %s --run" % (proposal_id, self.HELD[held], self.root, proposal_id))
        if not self._triggered(proposal, outcomes, stamps):
            raise ValueError("%s is not eligible now: its trigger (parent, on_failure, on_accepted) has not fired, or a "
                             "final rejection came after it was registered" % proposal_id)
        return proposal

    def run(self, timeout_s=86400, interval=.1, router=None, only=None, past_patience=None, actor=None):
        """Run the coordinator until the campaign stops. With `only`, judge that one registered
        candidate and stop, whatever else is eligible: someone asked for exactly it (infra submit
        --run). In the continuation study a submit-and-run first re-judged another candidate, whose
        rejection then kept the submitted one from running.

        Early stopping (budget.patience_candidates) applies to `only` as well: such a run is refused
        with E_EARLY_STOPPED unless `past_patience` gives the reason to judge it anyway, which is
        recorded. In V0.4 `only` skipped the check, and every agent submits with --run.

        A `past_patience` given while patience is not exhausted changes nothing; the result says so under
        `past_patience` and the audit log records it. In the multi-round study three agents passed it ahead of
        time and were told nothing."""
        if timeout_s <= 0:
            raise ValueError("positive controller timeout required")
        if past_patience is not None and (only is None or not str(past_patience).strip()):
            raise ValueError("--past-patience needs a reason and names one candidate (--only ID or submit --run)")
        said = None
        if only is not None:
            self.runnable(only)
            early = self._diminishing_returns()
            if early and past_patience is None:
                raise ValueError("E_EARLY_STOPPED: %s, so %s is not judged. Deliver the incumbent (oak-forge infra deliver "
                                 "--campaign %s ...), or judge it anyway with --past-patience \"WHY\""
                                 % (early, only, self.root))
            if early:
                self._audit({"event": "past_patience", "candidate_id": only, "early_stop_reason": early,
                             "reason": str(past_patience).strip(), "actor": actor or operator()})
                said = {"applied": True, "early_stop_reason": early}
            elif past_patience is not None:
                self._audit({"event": "past_patience_unused", "candidate_id": only,
                             "reason": str(past_patience).strip(), "actor": actor or operator()})
                said = {"applied": False,
                        "reason": "patience is not exhausted, so %s is judged as usual and --past-patience has no effect; "
                                  "it is needed only after an E_EARLY_STOPPED refusal" % only}
        result = self._until_stop(timeout_s, interval, router, only)
        return {**result, "past_patience": said} if said else result

    def _until_stop(self, timeout_s, interval, router, only):
        with self._coordinate():
            deadline = time.monotonic() + timeout_s
            while True:
                self.verify()
                state = self.snapshot()
                state.pop("coordinator", None)
                if state.get("category") == "E_STALE_GOAL" or self._closed(state):
                    return state
                if only is not None and (self.root / "candidates" / only / "outcome.json").exists():
                    return state
                budget = state["budget"]
                if budget["wall_seconds_remaining"] <= 0:
                    return self._exhausted(state)
                remaining = min(deadline - time.monotonic(), budget["wall_seconds_remaining"])
                if infra.shared_phases(self.frozen["task"]) and not self._shared_link():
                    step = self._shared_step(remaining, interval)
                else:
                    step = self._candidate_step(state, budget, remaining, interval, router, only)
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
                atomic_json(folder / "source.json", infra.shared_plan(self._effective(), folder, self.root))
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

    def _candidate_step(self, state, budget, remaining, interval, router=None, only=None):
        registry = self.proposals()
        for proposal in registry:
            infra.validate_proposal(proposal)
        # A candidate stays active until it has an outcome: across a pause, a controller
        # crash, a coordinator error and an infrastructure failure awaiting a retry.
        active = state.get("active_candidate") if state.get("status") in {"paused", "running", "needs_review"} else None
        if active and only is not None and active != only:
            raise ValueError("candidate %s is still open and has spent budget: finish it with oak-forge infra run --campaign "
                             "%s, or abandon it with infra resolve, before judging %s" % (active, self.root, only))
        if active:
            proposal = next((p for p in registry if p["id"] == active), None)
            if proposal is None:
                raise ValueError("active candidate is not registered: " + active)
        else:
            limit = self.frozen["task"]["budget"].get("holdout_uses")
            if limit is not None and self._holdout_used() >= limit:
                # Another candidate could only be accepted by reading the held-out data once more.
                if self.best(accepted_only=True):
                    return self._save({"status": "completed", "closed": True, "holdout_exhausted": True,
                                       "last_candidate": state.get("last_candidate")})
                return self._save({"status": "budget_exhausted", "accepted": False, "holdout_exhausted": True,
                                   "last_candidate": state.get("last_candidate")})
            if only is None and (early := self._diminishing_returns()):
                # With `only`, run() already refused or recorded the reason to go past patience.
                return self._save({"status": "completed", "closed": True, "early_stopped": True,
                                   "early_stop_reason": early, "last_candidate": state.get("last_candidate")})
            proposal = self._select(registry, router, only)
            if proposal is None and only is not None:
                self.runnable(only)   # names why it cannot run now
                raise ValueError("%s cannot run now" % only)
        if proposal is None:
            if self.best(accepted_only=True):
                return self._save({"status": "completed"})
            return self._save({**{key: state[key] for key in ("category", "automatic_replan", "last_candidate",
                                                               "public_feedback", "tuning_open", "holdout_remaining")
                                  if key in state},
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
            judged = [outcome for outcome in self.outcomes()
                      if "resolution" not in outcome and outcome.get("category") != infra.NO_OP]
            reference = read(Path(parent["outcome"]["path"])) if parent else judged[-1] if judged else {}
            plan = infra.candidate_plan(self._effective(), proposal, folder, self.root, reference.get("public_feedback"),
                                        self._shared_link(), parent, incumbent=self._incumbent_link())
            hotfixes = self._hotfixes()
            if hotfixes:
                # Which re-pinned producer tools this candidate runs; its outcome and delivery record repeat it.
                plan["infra"]["hotfixes"] = [{key: entry[key] for key in ("n", "phase", "reason", "actor", "files")}
                                             for entry in hotfixes]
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
        # A submission's files are fixed, an unpromoted funnel candidate passed its checks without beating the
        # cutoff, and a no-op produced bytes that already have a verdict: none is helped by doing it again.
        if (kind == "candidate" and failure["category"] not in (infra.NOT_PROMOTED, infra.NO_OP)
                and rounds < task["budget"].get("candidate_retries", 0) and "submission" not in proposal):
            self._retry_candidate(proposal, workflow, failure, result, rounds)
            return None
        if failure["category"] == discipline.CATEGORY:
            # Nothing was measured, so nothing is concluded about the hypothesis: the candidate
            # stays open for a corrected implementation instead of being closed as a dead end.
            return self._stopped(failure, result, scope)
        verdict = {key: failure[key] for key in ("category", "automatic_replan", "public_feedback", "same_as", "evidence")
                   if key in failure}
        self._close(proposal, workflow, {"accepted": False, **verdict})
        if kind == "final":
            return self._rejected(proposal, verdict)
        self._save({"status": "needs_review", "accepted": False, "last_candidate": proposal["id"], **verdict})
        return None

    def _diminishing_returns(self):
        """Return a reason string when automatic tuning should stop due to diminishing objective gains."""
        task = self.frozen["task"]
        patience = task["budget"].get("patience_candidates")
        objective = task.get("objective")
        if patience is None or objective is None or not self.best(accepted_only=True):
            return None
        metric, direction = objective["metric"], objective["direction"]
        min_gain = task["budget"].get("min_relative_gain", 0.01)
        judged = [o for o in self.outcomes() if "resolution" not in o]
        vals = []
        task_sha = digest(self.root / "task.json")
        for o in judged:
            path = self.root / "candidates" / o["candidate_id"] / "public_performance_gate.json"
            checked = records.check_gate(self.root, o["candidate_id"], "public_performance_gate", task=task, task_sha=task_sha)
            if path.is_file() and checked["ok"] is True:
                g = read(path)
                val = ((g.get("paired") or {}).get(metric) or {}).get("value",
                                                                      ((g.get("gates") or {}).get(metric) or {}).get("value"))
                if type(val) in (int, float):
                    vals.append(float(val))
                    continue
            vals.append(None)
        if len(vals) < patience + 1:
            return None
        prior_valid = [v for v in vals[:-patience] if v is not None]
        if not prior_valid:
            return None
        best_before = min(prior_valid) if direction == "min" else max(prior_valid)
        scale = abs(best_before) if best_before != 0 else 1.0
        margin = scale * float(min_gain)
        for v in vals[-patience:]:
            if v is not None and ((v < best_before - margin) if direction == "min" else (v > best_before + margin)):
                return None
        return "last %d candidate(s) did not improve %s by >= %.4g over %.6g" % (patience, metric, min_gain, best_before)

    def _rejected(self, proposal, verdict):
        """After a final rejection. Returns a state to stop on, or None to continue.

        Without a held-out budget nothing bounds how often the held-out data is read, so a rejection
        closes tuning. With one, the rejection has spent one read and tuning stays open while reads
        remain: the budget is what bounds adaptivity, not the closure, and closing only sent agents
        to a new campaign that counts against the same project ledger anyway. A rejection still
        starts nothing by itself (see _triggered) and the rejected candidate is never retried.
        """
        remaining = self._holdout_remaining()
        rejected = {"candidate_id": proposal["id"], "category": FINAL}
        if self.best(accepted_only=True):
            if remaining and self.frozen["task"].get("objective"):
                self._save({"status": "completed", "last_candidate": proposal["id"], "last_rejected": rejected,
                            "holdout_remaining": remaining})
                return None
            # A later candidate failed final evaluation with no read left: stop tuning, keep the accepted one.
            return self._save({"status": "completed", "closed": True, "last_candidate": proposal["id"],
                               "closed_by": rejected, **({"holdout_exhausted": True} if remaining == 0 else {})})
        state = {"status": "needs_review", "accepted": False, "last_candidate": proposal["id"], **verdict}
        if remaining:
            self._save({**state, "tuning_open": True, "holdout_remaining": remaining})
            return None
        return self._save({**state, **({"holdout_exhausted": True} if remaining == 0 else {})})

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
