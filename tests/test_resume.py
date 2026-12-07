"""Notes that outlive a conversation, the bounded resume brief and the bounded stage handoff."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from oak_forge import infra, journal
from oak_forge.campaign import Campaign
from oak_forge.runtime.kernel import Kernel, alive, atomic_json
from oak_forge.workflow import BRIEF_NOTES, Workflow

LINUX = unittest.skipUnless(sys.platform == "linux", "process execution requires Linux")

# The fixture's implement phase, plus a Worker that writes down what it found and, on a
# later attempt, reads back what earlier attempts wrote.
NOTING_TOOL = """import json, runpy, sys
from pathlib import Path
phase, workspace = sys.argv[1], Path(sys.argv[2])
sys.argv = ["fixture", phase, "--workspace", str(workspace)]
runpy.run_module("oak_forge.infra_fixture", run_name="__main__")
from oak_forge.worker import WorkerContext
ctx = WorkerContext.from_environment()
seen = [note["text"] for note in ctx.notes()]
ctx.note("finding", "attempt %d saw %d earlier notes" % (ctx.handoff()["attempt"], len(seen)))
"""


class TempCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        infra.create_project(self.project, fixture=True)

    def tearDown(self):
        self.temp._finalizer.detach()
        for path in self.root.rglob("runtime/config.json"):
            kernel = Kernel(str(path.parent))
            try:
                deadline = time.monotonic() + 15
                while any(alive(j["data"].get("runner")) or alive(j["data"].get("child")) for j in kernel.status()):
                    if time.monotonic() > deadline:
                        self.fail("supervisor still active after terminal receipt")
                    time.sleep(.05)
            finally:
                kernel.close()
        result = self._outcome.result
        if any(test is self for test, _ in result.errors + result.failures):
            print("Resume test workspace retained: " + str(self.root), file=sys.stderr)
            return
        self.temp.cleanup()

    def edit(self, name, mutate):
        path = self.project / name
        value = json.loads(path.read_text())
        mutate(value)
        atomic_json(path, value)

    def campaign(self):
        return Campaign.create(self.project, self.root / "campaign")

    def cli(self, *arguments):
        return subprocess.run([sys.executable, "-m", "oak_forge", "infra", *arguments], capture_output=True,
                              text=True, timeout=60)


class JournalTests(TempCase):
    def test_notes_are_kept_verbatim_and_stay_open_until_resolved(self):
        path = self.root / "notes.json"
        self.assertEqual(journal.read(path), [])
        first = journal.add(path, "question", "Does the board keep the cache between runs?", actor="agent")
        journal.add(path, "assumption", "It does not; every run starts cold", actor="agent", candidate="baseline")
        journal.add(path, "finding", "The cache survives a reboot", actor="operator", resolves=[1, 2])
        notes = journal.read(path)
        self.assertEqual([(n["n"], n["kind"], n["open"], n.get("resolved_by")) for n in notes],
                         [(1, "question", False, 3), (2, "assumption", False, 3), (3, "finding", True, None)])
        self.assertEqual((first["n"], notes[0]["text"]), (1, "Does the board keep the cache between runs?"))
        self.assertEqual([n["n"] for n in journal.relevant(path)], [3])

    def test_notes_fail_closed(self):
        path = self.root / "notes.json"
        journal.add(path, "decision", "Fix numerics before performance", actor="agent")
        for arguments in (("idea", "x"), ("decision", ""), ("decision", "x" * 401)):
            with self.assertRaises(ValueError):
                journal.add(path, *arguments, actor="agent")
        with self.assertRaises(ValueError):
            journal.add(path, "finding", "x", actor="agent", resolves=[7])        # no such note
        journal.add(path, "finding", "superseded", actor="agent", resolves=[1])
        with self.assertRaises(ValueError):
            journal.add(path, "finding", "x", actor="agent", resolves=[1])        # already resolved
        with self.assertRaises(ValueError):
            journal.add(path, "finding", "x", actor="")
        self.assertEqual(len(journal.read(path)), 2)                               # refused notes leave no trace

    def test_relevant_notes_are_the_candidates_own_and_the_campaign_wide(self):
        path = self.root / "notes.json"
        journal.add(path, "decision", "campaign-wide", actor="a")
        journal.add(path, "finding", "about baseline", actor="a", candidate="baseline")
        journal.add(path, "finding", "about another", actor="a", candidate="other")
        self.assertEqual([n["text"] for n in journal.relevant(path, "baseline")], ["about baseline", "campaign-wide"])


class NoteTests(TempCase):
    def test_campaign_notes_and_rationale_reach_context_digest_and_resume(self):
        self.edit("hypotheses.json", lambda p: p[1].update(rationale="Numerics fail first, so performance is not worth tuning yet"))
        campaign = self.campaign()
        with self.assertRaisesRegex(ValueError, "not a registered proposal"):
            campaign.note("finding", "x", candidate="nobody")
        self.assertEqual(campaign.note("question", "Is the reference deterministic?", actor="agent"),
                         {"noted": 1, "kind": "question", "open_notes": 1})
        campaign.note("decision", "Fix numerics before performance", candidate="baseline", actor="agent")
        campaign.note("finding", "Yes: three runs agree bit for bit", actor="agent", resolves=[1])
        resume = campaign.resume()
        self.assertEqual([(n["n"], n["kind"], n.get("candidate")) for n in resume["notes"]],
                         [(3, "finding", None), (2, "decision", "baseline")])       # newest first, resolved ones gone
        self.assertEqual([n["open"] for n in campaign.context(brief=False)["notes"]], [False, True, True])
        untried = {item["id"]: item for item in resume["untried"]}
        self.assertIn("rationale", untried["repair-numerics"])
        self.assertEqual(campaign.digest()["not_run"][1]["rationale"],
                         "Numerics fail first, so performance is not worth tuning yet")
        cli = self.cli("note", "--campaign", str(campaign.root), "--kind", "assumption", "--text", "The fixture is CPU only",
                       "--actor", "agent")
        self.assertEqual((cli.returncode, json.loads(cli.stdout)["noted"]), (0, 4), cli.stderr)
        self.assertEqual(self.cli("note", "--campaign", str(campaign.root), "--kind", "decision", "--text", "x" * 401).returncode, 2)

    def test_rationale_and_notes_follow_the_glossary(self):
        self.edit("task.json", lambda t: t.update(discipline={"glossary": {"KV": "attention key/value state"}}))
        self.edit("tools.json", lambda t: None)
        proposal = {"id": "later", "hypothesis": "Reuse the KV cache", "technique": "cache_reuse", "parameters": {},
                    "on_failure": ["E_PERFORMANCE"]}
        for bad in ("", "x" * 401, 3):
            with self.assertRaisesRegex(ValueError, "rationale"):
                infra.validate_proposal({**proposal, "rationale": bad})
        campaign = self.campaign()
        with self.assertRaisesRegex(ValueError, "undefined terms \\(W4PC\\)"):
            campaign.propose({**proposal, "rationale": "W4PC left latency on the table"})
        campaign.propose({**proposal, "rationale": "The KV cache is rebuilt every turn"})
        with self.assertRaisesRegex(ValueError, "undefined terms \\(RoPE\\)"):
            campaign.note("finding", "RoPE tables dominate", actor="agent")
        campaign.note("finding", "RoPE (rotary position embedding) tables dominate; see cache_reuse", actor="agent")
        self.assertEqual(len(campaign.notes()), 1)


class ResumeTests(TempCase):
    def test_a_fresh_campaign_says_what_to_do_first(self):
        campaign = self.campaign()
        resume = campaign.resume()
        self.assertEqual(resume["next"]["commands"], ["oak-forge infra run --campaign " + str(campaign.root)])
        self.assertTrue(resume["rules"][0].startswith("Trust this brief"))
        self.assertEqual([(item["id"], item["triggered"]) for item in resume["untried"]],
                         [("baseline", True), ("repair-numerics", False)])
        self.assertEqual(resume["omitted"], {"tried": 0, "dead_ends": 0, "untried": 0, "notes": 0, "clipped_texts": 0})
        self.assertEqual((resume["state"]["status"], resume["size"]["within"]), ("not_started", True))
        cli = self.cli("resume", "--campaign", str(campaign.root))
        self.assertEqual((cli.returncode, len(cli.stdout.strip())), (0, json.loads(cli.stdout)["size"]["chars"]), cli.stderr)

    def test_the_brief_stays_within_its_size_and_counts_what_it_leaves_out(self):
        campaign = self.campaign()
        for index in range(30):
            campaign.propose({"id": "idea-%02d" % index, "hypothesis": "Try variant %d. " % index + "detail " * 80,
                              "technique": "variant", "parameters": {"index": index}, "on_failure": []})
        for index in range(40):
            campaign.note("finding", "observation %d: " % index + "x" * 200, actor="agent")
        small, default = campaign.resume(3500), campaign.resume()
        for resume, limit in ((small, 3500), (default, 6000)):
            size = len(json.dumps(resume, ensure_ascii=False, sort_keys=True))
            self.assertEqual((resume["size"]["chars"], resume["size"]["within"]), (size, True))
            self.assertLessEqual(size, limit)
            self.assertEqual(len(resume["untried"]) + resume["omitted"]["untried"], 32)
            self.assertEqual(len(resume["notes"]) + resume["omitted"]["notes"], 40)
            self.assertTrue({"state", "next", "rules", "acceptance", "pointers"} <= set(resume))
            self.assertGreater(resume["omitted"]["clipped_texts"], 0)
        self.assertLess(len(small["notes"]), len(default["notes"]))
        self.assertEqual(default["notes"][0]["n"], 40)                               # the newest survive
        self.assertTrue(all(len(item["hypothesis"]) <= 240 for item in default["untried"]))
        # 100 more notes change the counts, not the size.
        for index in range(100):
            campaign.note("finding", "later %d: " % index + "y" * 200, actor="agent")
        self.assertLessEqual(campaign.resume()["size"]["chars"], 6000)
        self.assertEqual(campaign.resume()["omitted"]["notes"] + len(campaign.resume()["notes"]), 140)

    def test_state_and_next_step_are_never_what_gives_way(self):
        campaign = self.campaign()
        campaign.note("decision", "z" * 400, actor="agent")
        resume = campaign.resume(2000)
        self.assertTrue({"state", "next", "rules", "acceptance"} <= set(resume))
        self.assertEqual(resume["size"]["within"], resume["size"]["chars"] <= 2000)
        self.assertTrue(resume["size"]["within"] or resume["size"]["floor"] > 2000, resume["size"])
        self.assertEqual(resume["size"]["chars"], len(json.dumps(resume, ensure_ascii=False, sort_keys=True)))
        for bad in (1999, 3000.0, "6000"):
            with self.assertRaises(ValueError):
                campaign.resume(bad)

    def test_a_task_with_many_gates_keeps_its_cap_and_its_history(self):
        """The fixed part of the brief used to grow with the task: 160 more gates gave about
        10,000 characters against a 6,000 cap. The gate list now gives way to a count and a
        pointer, and the notes, which exist nowhere else, keep the space."""
        task = json.loads((self.project / "task.json").read_text())
        public = task["acceptance"].setdefault("public", {phase: {name: {"category": category}
                                                                  for name, category in gates.items()}
                                                          for phase, gates in infra.DEFAULT_PUBLIC.items()})
        for index in range(160):
            name = "per_layer_relative_error_block_%03d" % index
            task["acceptance"]["gates"][name] = {"max": 0.01}
            public["public_quality"][name] = {"category": "E_NUMERICAL"}
        atomic_json(self.project / "task.json", task)
        self.assertEqual(infra.planning_report(self.project)["configuration_issues"], [])
        campaign = self.campaign()
        for index in range(40):
            campaign.note("finding", "observation %d: " % index + "x" * 100, actor="agent")
        for limit in (2000, 3500, 6000):
            brief = campaign.resume(limit)
            self.assertEqual(brief["size"]["chars"], len(json.dumps(brief, ensure_ascii=False, sort_keys=True)))
            self.assertTrue(brief["size"]["within"], brief["size"])
            self.assertIn("final_gates", brief["omitted"]["compacted"])
            self.assertEqual(brief["acceptance"]["final_gates"]["count"], len(task["acceptance"]["gates"]))
            self.assertTrue({"state", "next", "rules"} <= set(brief))
        self.assertEqual(len(campaign.resume()["notes"]), 12)
        # The part that never gives way does not grow with the campaign.
        floor = campaign.resume()["size"]["floor"]
        for index in range(100):
            campaign.note("finding", "later %d: " % index + "y" * 100, actor="agent")
        self.assertLessEqual(abs(campaign.resume()["size"]["floor"] - floor), 2)  # a count gained a digit

    def test_what_grows_with_the_task_gives_way_before_the_state(self):
        """160 failing gates on the active candidate and 90 warnings about other campaigns."""
        campaign = self.campaign()
        real_snapshot, real_digest = campaign.snapshot, campaign.digest
        names = ["gate_%03d_" % index + "x" * 40 for index in range(160)]
        failing = {"passed": False, "category": "E_NUMERICAL", "failed_gates": names, "values": dict.fromkeys(names, 1.0)}

        def snapshot(**options):
            state = real_snapshot(**options)
            state.update(status="needs_review", active_candidate="wide", failure_class="candidate", category="E_NUMERICAL")
            state["dependents"] = [{"campaign": "/elsewhere/c%03d" % index, "as": "k", "pinned_candidate": "old",
                                    "stale": True} for index in range(50)]
            state["upstream"] = [{"name": "up%02d" % index, "campaign": "/up/%d" % index, "pinned_candidate": "a",
                                  "current_candidate": "b", "stale": True} for index in range(40)]
            return state

        def digest():
            value = real_digest()
            value["candidates"] = [{"candidate_id": "wide", "status": "open", "technique": "t", "hypothesis": "h",
                                    "rounds": [{"gates": {"public_quality": failing}}]}]
            return value
        campaign.snapshot, campaign.digest = snapshot, digest
        floor = campaign.resume()["size"]["floor"]
        for limit in (max(2000, floor), 4000):
            brief = campaign.resume(limit)
            self.assertTrue(brief["size"]["within"], brief["size"])
            self.assertEqual(brief["size"]["floor"], floor)
            self.assertEqual((brief["state"]["status"], brief["state"]["active_candidate"]), ("needs_review", "wide"))
            self.assertTrue(brief["next"]["do"])
            self.assertTrue({"focus", "attention"} <= set(brief["omitted"]["compacted"]), brief["omitted"])
            if "failing" in brief["focus"]:
                self.assertEqual(brief["focus"]["failing"][0]["failed"], 160)
                self.assertIn("more: see infra status", brief["attention"][-1])
            else:                                                     # at the floor only counts remain
                self.assertEqual(brief["focus"]["failing_phases"], 1)
                self.assertIn("41 warning(s)", brief["attention"][0])          # 40 upstream, 1 for all dependents

    def test_every_stopping_state_names_a_next_step(self):
        campaign = self.campaign()
        step = lambda **state: campaign._next({"budget": {}, **state})
        commands = lambda **state: " | ".join(step(**state)["commands"])
        self.assertIn("infra run", commands(status="paused"))
        self.assertIn("--since CURSOR", commands(status="running", coordinator={"alive": True}))
        self.assertIn("infra run", commands(status="running", coordinator={"alive": False}))
        self.assertIn("propose", commands(status="needs_review", failure_class="candidate", category="E_NUMERICAL"))
        infrastructure = step(status="needs_review", failure_class="infrastructure", category="E_COMPILE",
                              failed_stages=["compile"], active_candidate="baseline")
        self.assertIn("stage compile", infrastructure["do"])
        self.assertTrue(any("retry-stage" in c for c in infrastructure["commands"])
                        and any("abandon-candidate" in c for c in infrastructure["commands"]))
        written = step(status="needs_review", failure_class="candidate", category="E_DISCIPLINE",
                       failed_stages=["implement_gate"], active_candidate="baseline")
        self.assertEqual(written["read_first"], [str(campaign.root / "candidates/baseline/implement_gate.json")])
        refused = step(status="needs_review", failure_class="infrastructure", category="E_CANARY",
                       failed_stages=["public_quality_canary"], active_candidate="baseline")
        self.assertEqual(refused["read_first"], [str(campaign.root / "candidates/baseline/public_quality_canary.json")])
        self.assertEqual(step(status="needs_review", category="E_FINAL_ACCEPTANCE", failure_class="final")["commands"], [])
        self.assertEqual(commands(status="needs_review", failure_class="coordinator", category="E_COORDINATOR"),
                         "oak-forge infra run --campaign " + str(campaign.root))
        self.assertEqual(step(status="completed")["read_first"], [str(campaign.root / "experience.json")])
        self.assertIn("digest", commands(status="budget_exhausted"))
        drifted = step(status="paused", integrity={"ok": False, "drift": ["campaign input drift: /x", "b", "c", "d"]})
        self.assertEqual(len(drifted["read_first"]), 3)
        self.assertEqual([c.split(" --campaign")[0] for c in drifted["commands"]], ["oak-forge infra rebase"])
        continued = step(status="paused", integrity={"ok": False, "drift": ["x"]}, successor={"campaign": "/next"})
        self.assertEqual(continued["commands"], ["oak-forge infra resume --campaign /next"])
        self.assertIn("explore", commands(status="needs_review", category="E_FINAL_ACCEPTANCE", failure_class="final",
                                          tuning_open=True, last_candidate="a", budget={"holdout_uses": 3, "holdout_used": 1}))
        self.assertIn("budget is spent", step(status="needs_review", category="E_FINAL_ACCEPTANCE",
                                              budget={"holdout_uses": 1, "holdout_used": 1})["do"])
        self.assertIn("goal changed", step(status="needs_review", category="E_STALE_GOAL")["do"])

    @LINUX
    def test_a_failed_tool_is_named_with_the_log_to_read(self):
        self.edit("tools.json", lambda t: t.update(compile={"argv": [
            "{python}", "-c", "import sys; print('linker: cannot find -lnpu', file=sys.stderr); sys.exit(3)"]}))
        self.edit("hypotheses.json", lambda p: p[0]["parameters"].update(method="correct"))
        campaign = self.campaign()
        stopped = campaign.run(timeout_s=240)
        self.assertEqual((stopped["failure_class"], stopped["category"]), ("infrastructure", "E_COMPILE"), stopped)
        step = campaign.resume()["next"]
        self.assertIn("stage compile", step["do"])
        (log,) = step["read_first"]
        self.assertIn("linker: cannot find -lnpu", Path(log).read_text())
        campaign.retry_stage(reason="still broken, but a second attempt has its own log")
        self.assertEqual(campaign.run(timeout_s=240)["category"], "E_COMPILE")
        (second,) = campaign.resume()["next"]["read_first"]
        self.assertTrue(second != log and second.endswith("-compile.a2/output.log"), second)

    @LINUX
    def test_a_stopped_campaign_can_be_taken_over_from_the_brief_alone(self):
        (self.project / "noting_tool.py").write_text(NOTING_TOOL)
        self.edit("tools.json", lambda t: t.update(implement={
            "argv": ["{python}", "{project}/noting_tool.py", "implement", "{workspace}"], "inputs": [{"path": "noting_tool.py"}]}))
        self.edit("hypotheses.json", lambda p: p.pop())                             # only the hypothesis that fails
        campaign = self.campaign()
        campaign.note("decision", "Establish the baseline before anything else", actor="agent")
        stopped = campaign.run(timeout_s=240)
        self.assertEqual((stopped["status"], stopped["category"]), ("needs_review", "E_NUMERICAL"), stopped)
        resume = campaign.resume()
        self.assertEqual(resume["next"]["commands"][0], "oak-forge infra digest --campaign " + str(campaign.root))
        self.assertEqual(resume["tried"][0]["failing"],
                         [{"phase": "public_quality", "category": "E_NUMERICAL", "failed_gates": ["numeric_pass"],
                           "values": {"numeric_pass": False}}])
        self.assertEqual((resume["tried"][0]["status"], resume["focus"]["candidate"], len(resume["dead_ends"])),
                         ("closed", "baseline", 1))
        worker = resume["notes"][0]                                                  # written by the Worker, read back verbatim
        self.assertEqual((worker["actor"], worker["candidate"], worker["text"]),
                         ("worker:implement", "baseline", "attempt 1 saw 1 earlier notes"))
        polled = self.cli("status", "--campaign", str(campaign.root), "--since", "")
        self.assertEqual(json.loads(polled.stdout)["resume"], "oak-forge infra resume --campaign " + str(campaign.root))
        campaign.propose({"id": "repair", "hypothesis": "Restore reference-equivalent arithmetic",
                          "technique": "restore_equivalence", "parameters": {"method": "correct"},
                          "on_failure": ["E_NUMERICAL"], "rationale": "The baseline adds one to every sum"})
        self.assertTrue(campaign.run(timeout_s=240)["accepted"])
        resume = campaign.resume()
        self.assertEqual((resume["state"]["accepted_candidate"], resume["next"]["read_first"], resume["tried"][0]["rationale"]),
                         ("repair", [str(campaign.root / "experience.json")], "The baseline adds one to every sum"))
        handoff = Workflow(campaign.root / "candidates/repair").context("implement", brief=True)
        self.assertEqual([n["text"] for n in handoff["notes"]],                      # its own note and the campaign-wide one
                         ["attempt 1 saw 1 earlier notes", "Establish the baseline before anything else"])


class HandoffTests(TempCase):
    def workflow(self, campaign, name="baseline"):
        folder = campaign.root / "candidates" / name
        folder.mkdir(parents=True)
        proposal = next(p for p in campaign.proposals() if p["id"] == name)
        atomic_json(folder / "proposal.json", proposal)
        atomic_json(folder / "source.json", infra.candidate_plan(campaign.frozen, proposal, folder, campaign.root))
        return Workflow.create(folder / "source.json", folder)

    def test_the_brief_handoff_points_instead_of_repeating_and_does_not_grow(self):
        campaign = self.campaign()
        workflow = self.workflow(campaign)
        campaign.note("decision", "campaign-wide decision", actor="agent")
        campaign.note("finding", "about the other candidate", actor="agent", candidate="repair-numerics")
        for index in range(20):
            campaign.note("finding", "baseline observation %02d" % index, actor="agent", candidate="baseline")
        brief, full = workflow.context("implement", brief=True), workflow.context("implement", brief=False)
        self.assertEqual((len(brief["notes"]), brief["notes_omitted"], brief["notes"][0]["text"]),
                         (BRIEF_NOTES, 21 - BRIEF_NOTES, "baseline observation 19"))
        self.assertNotIn("about the other candidate", [n["text"] for n in brief["notes"]])
        self.assertEqual(set(brief["infra"]), {"kind", "target", "scope", "hypothesis", "task_file", "notes_file"})
        self.assertEqual((brief["infra"]["task_file"], brief["infra"]["notes_file"]),
                         (str(campaign.root / "task.json"), str(campaign.root / "notes.json")))
        self.assertIn("task", full["infra"])                                         # the full view still carries everything
        self.assertEqual(full["notes"], brief["notes"])
        size = lambda value: len(json.dumps(value, ensure_ascii=False))
        before = size(brief)
        self.assertLess(before, size(full) / 2)
        for index in range(60):
            campaign.note("finding", "baseline observation %02d" % (20 + index), actor="agent", candidate="baseline")
        # Only the omitted count widens, and note timestamps print with a varying number of
        # digits; 60 more notes would add thousands of characters if the handoff grew.
        self.assertLessEqual(abs(size(workflow.context("implement", brief=True)) - before), 16)

    def test_the_brief_handoff_repeats_only_the_latest_retries(self):
        workflow = self.workflow(self.campaign())
        log = [{"superseded": {"implement": n}, "actor": "campaign", "reason": "round %d" % n} for n in range(1, 6)]
        workflow._attempts = lambda: {"stages": {"implement": 6}, "log": log}
        brief = workflow.context("implement", brief=True)
        self.assertEqual(([entry["reason"] for entry in brief["retries"]], brief["retries_omitted"], brief["attempt"]),
                         (["round 3", "round 4", "round 5"], 2, 6))
        self.assertEqual(len(workflow.context("implement", brief=False)["retries"]), 5)


if __name__ == "__main__":
    unittest.main()
