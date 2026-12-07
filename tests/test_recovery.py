"""Failure classes, stage retries, shared phases and candidate selection."""
import fcntl
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from oak_forge import infra
from oak_forge.campaign import Campaign
from oak_forge.runtime.kernel import Kernel, alive, atomic_json
from oak_forge.workflow import Workflow, validate

LINUX = unittest.skipUnless(sys.platform == "linux", "process execution requires Linux")

# A registered tool that fails until an operator "fixes the environment", then runs the fixture phase.
UNTIL_FIXED = """import runpy, sys
from pathlib import Path
if not Path({marker!r}).exists():
    raise SystemExit(7)
sys.argv = ["fixture", {phase!r}, "--workspace", sys.argv[1]]
runpy.run_module("oak_forge.infra_fixture", run_name="__main__")
"""

# An evaluator that publishes a well-formed, failing final measurement and exits with `code`.
REJECTING = """import json, sys
from oak_forge.runtime.kernel import sha
from oak_forge.worker import WorkerContext
c = WorkerContext.from_environment()
proposal = json.loads((c.workspace / "proposal.json").read_text())
if proposal["parameters"].get("final") != "fail" and {only_marked!r}:
    import runpy
    sys.argv = ["fixture", "evaluate", "--workspace", str(c.workspace)]
    runpy.run_module("oak_forge.infra_fixture", run_name="__main__")
    raise SystemExit(0)
t = json.loads((c.workspace.parent.parent / "task.json").read_text())
c.output("measurements", {{**t["target"], "numeric_pass": False, "state_exact": True, "accelerator_coverage": False,
                          "latency_ms": 1, "memory_bytes": 1, "measurement_source": t["scope"],
                          "protocol_sha256": sha(t["measurement_protocol"])}})
raise SystemExit({code})
"""

# An evaluator on a task with a paired final gate. Each attempt reads its instruction from a
# list: "crash" publishes an accepting measurement and then exits non-zero, "platform" names
# another device, "malformed" leaves out a gate, "ok" is a clean accepting run.
SCRIPTED_EVALUATOR = """import json, runpy, sys
from pathlib import Path
workspace, script = Path(sys.argv[1]), Path(sys.argv[2])
steps = json.loads(script.read_text())
step = steps.pop(0) if len(steps) > 1 else steps[0]
script.write_text(json.dumps(steps))
sys.argv = ["fixture", "evaluate", "--workspace", str(workspace)]
runpy.run_module("oak_forge.infra_fixture", run_name="__main__")
path = workspace / "measurements.json"
value = json.loads(path.read_text())
value["pairs"] = {"accuracy_delta": [{"baseline": 1, "candidate": 1}] * 95 + [{"baseline": 0, "candidate": 1}] * 5}
if step == "platform":
    value["soc_model"] = "another-board"
if step == "malformed":
    value.pop("numeric_pass")
path.write_text(json.dumps(value))
raise SystemExit(3 if step == "crash" else 0)
"""


class TempCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp._finalizer.detach()
        # Wait for terminal supervisors before removing an NFS workspace.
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
            print("Recovery test workspace retained: " + str(self.root), file=sys.stderr)
            return
        self.temp.cleanup()

    def jobs(self, workspace):
        kernel = Kernel(str(Path(workspace) / "runtime"))
        try:
            return kernel.status()
        finally:
            kernel.close()


class CampaignCase(TempCase):
    def setUp(self):
        super().setUp()
        self.project = self.root / "project"
        infra.create_project(self.project, fixture=True)
        self.fixed = self.root / "environment-fixed"

    def edit(self, name, mutate):
        path = self.project / name
        value = json.loads(path.read_text())
        mutate(value)
        atomic_json(path, value)

    def correct_baseline(self):
        self.edit("hypotheses.json", lambda p: p[0]["parameters"].update(method="correct"))

    def tool(self, phase, source):
        (self.project / (phase + "_tool.py")).write_text(source)
        self.edit("tools.json", lambda t: t.update({phase: {
            "argv": ["{python}", "{project}/" + phase + "_tool.py", "{workspace}"],
            "inputs": [{"path": phase + "_tool.py"}]}}))

    def until_fixed(self, phase):
        self.tool(phase, UNTIL_FIXED.format(marker=str(self.fixed), phase=phase))

    def campaign(self):
        return Campaign.create(self.project, self.root / "campaign")

    def outcome(self, campaign, candidate):
        return json.loads((campaign.root / "candidates" / candidate / "outcome.json").read_text())


class ContractTests(CampaignCase):
    def test_proposal_lineage_priority_and_trigger_fields(self):
        base = {"id": "child", "hypothesis": "h", "technique": "t", "parameters": {}}
        infra.validate_proposal({**base, "parent": "baseline", "on_failure": ["E_NUMERICAL"], "priority": 3})
        infra.validate_proposal({**base, "on_accepted": True})
        for bad in [{"parent": "child", "on_failure": ["E_STATE"]}, {"parent": "baseline"}, {"priority": "high"},
                    {"on_accepted": 1}, {"on_accepted": True, "on_failure": ["E_STATE"]}]:
            with self.assertRaises(ValueError, msg=bad):
                infra.validate_proposal({**base, **bad})

    def test_task_options_fail_closed(self):
        task = json.loads((self.project / "task.json").read_text())
        self.assertEqual(task["shared_phases"], infra.SHAREABLE)
        self.assertEqual(infra.validate_task(task), [])
        budget = {"budget": {**task["budget"], "holdout_uses": 2}}
        self.assertEqual(infra.validate_task({**task, **budget, "objective": {"metric": "latency_ms", "direction": "min"}}), [])
        # Tuning after an acceptance reads the held-out data again; how often is declared up front.
        refused = infra.validate_task({**task, "objective": {"metric": "latency_ms", "direction": "min"}})
        self.assertTrue(any("holdout_uses" in issue for issue in refused), refused)
        for change in [{"budget": {**task["budget"], "holdout_uses": 0}},
                       {"budget": {**task["budget"], "holdout_uses": True}}, {"shared_phases": ["implement"]}, {"shared_phases": ["profile", "profile"]},
                       {"objective": {"metric": "numeric_pass", "direction": "min"}},
                       {"objective": {"metric": "latency_ms", "direction": "fastest"}},
                       {"budget": {**task["budget"], "candidate_retries": -1}}]:
            self.assertTrue(infra.validate_task({**task, **change}), change)
        self.assertEqual(infra.candidate_phases({**task, "shared_phases": ["reference"]})[:2], ["inventory", "profile"])

    def test_shared_tool_cannot_depend_on_a_proposal_and_retries_are_bounded(self):
        self.edit("tools.json", lambda t: t["reference"]["argv"].append("{proposal}"))
        self.edit("tools.json", lambda t: (t["compile"].update(retries=9), t["evaluate"].update(retries=1)))
        issues = infra.planning_report(self.project)["configuration_issues"]
        self.assertIn("shared phase cannot depend on a proposal: reference", issues)
        self.assertIn("tool retries must be an integer 0..5: compile", issues)
        self.assertIn("the independent evaluator is never retried automatically", issues)

    def test_registration_does_not_wait_for_the_coordinator(self):
        campaign = self.campaign()
        child = {"id": "child", "hypothesis": "h", "technique": "t", "parameters": {},
                 "parent": "baseline", "on_failure": ["E_NUMERICAL"]}
        with (campaign.root / "coordinator.lock").open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # a coordinator is running this campaign
            self.assertEqual(campaign.propose(child)["registered"], "child")
        self.assertEqual([p["id"] for p in campaign.proposals()][-1], "child")
        with self.assertRaisesRegex(ValueError, "parent must be"):
            campaign.propose({**child, "id": "orphan", "parent": "unknown"})
        with self.assertRaisesRegex(ValueError, "task objective"):
            campaign.propose({"id": "more", "hypothesis": "h", "technique": "t", "parameters": {}, "on_accepted": True})

    def test_stage_retries_are_validated(self):
        stage = {"id": "one", "argv": ["true"]}
        validate({"schema_version": 1, "stages": [{**stage, "retries": 2}]})
        judge = {**stage, "role": "evaluator", "retries": 1,
                 "acceptance": {"measurements": "m.json", "contract": {"gates": {"x": {"max": 1}}}}}
        for plan in [{"stages": [{**stage, "retries": 6}]}, {"stages": [stage], "external_stages": ["one"]},
                     {"stages": [judge]}]:
            with self.assertRaises(ValueError):
                validate({"schema_version": 1, **plan})


@LINUX
class FailureClassTests(CampaignCase):
    def test_tool_failure_keeps_candidate_open_and_retry_stage_resumes(self):
        self.correct_baseline()
        self.until_fixed("compile")
        campaign = self.campaign()
        result = campaign.run(timeout_s=120)
        self.assertEqual((result["status"], result["category"], result["failure_class"]),
                         ("needs_review", "E_COMPILE", "infrastructure"), result)
        self.assertEqual((result["active_candidate"], result["failed_stages"]), ("baseline", ["compile"]))
        self.assertFalse((campaign.root / "candidates/baseline/outcome.json").exists())
        self.assertEqual(campaign.run()["category"], "E_COMPILE")  # resuming without a fix changes nothing
        with self.assertRaisesRegex(ValueError, "use infra retry-stage"):
            Workflow(campaign.root / "candidates/baseline").retry("compile", reason="bypass the campaign")
        self.fixed.touch()
        receipt = campaign.retry_stage(reason="compiler driver reinstalled", actor="tester")
        self.assertEqual(receipt["attempts"], {"compile": 2})
        result = campaign.run(timeout_s=120)
        self.assertTrue(result["accepted"], result)
        self.assertEqual(campaign.budget()["candidates_used"], 1)
        jobs = self.jobs(campaign.root / "candidates/baseline")
        compiles = [(job["id"].rsplit("-", 1)[1], job["status"]) for job in jobs if job["spec"]["stage_id"] == "compile"]
        self.assertEqual(compiles, [("compile", "failed"), ("compile.a2", "succeeded")])
        self.assertEqual(sum(job["spec"]["stage_id"] == "implement" for job in jobs), 1)  # passed work not replayed
        log = Workflow(campaign.root / "candidates/baseline").retries()
        self.assertEqual((log[0]["actor"], log[0]["reason"], log[0]["archived"]),
                         ("tester", "compiler driver reinstalled", True))
        audit = json.loads((campaign.root / "audit.json").read_text())["events"]
        self.assertEqual([event["action"] for event in audit], ["retry-stage"])

    def test_evaluator_crash_is_not_a_final_verdict(self):
        self.correct_baseline()
        self.until_fixed("evaluate")
        campaign = self.campaign()
        result = campaign.run(timeout_s=120)
        self.assertEqual((result["category"], result["failure_class"]), ("E_TOOL", "infrastructure"), result)
        self.assertEqual(result["failed_stages"], ["evaluate"])
        self.assertFalse((campaign.root / "candidates/baseline/outcome.json").exists())
        with self.assertRaisesRegex(ValueError, "only the evaluate stage"):
            campaign.retry_stage("implement", reason="tune after seeing the evaluator")
        self.fixed.touch()
        campaign.retry_stage(reason="evaluation host restored")
        self.assertTrue(campaign.run(timeout_s=120)["accepted"])

    def test_failed_evaluator_that_published_a_rejection_still_closes(self):
        self.correct_baseline()
        self.tool("evaluate", REJECTING.format(only_marked=False, code=3))
        campaign = self.campaign()
        result = campaign.run(timeout_s=120)
        self.assertEqual(result["category"], "E_FINAL_ACCEPTANCE", result)
        self.assertEqual(self.outcome(campaign, "baseline")["category"], "E_FINAL_ACCEPTANCE")
        with self.assertRaisesRegex(ValueError, "closed campaign"):
            campaign.retry_stage("evaluate", reason="roll the dice again")

    def scripted(self, *steps):
        """A paired final gate (non-inferiority, 5-point margin) and an evaluator that follows steps."""
        script = self.root / "evaluator-steps.json"
        script.write_text(json.dumps(list(steps)))
        (self.project / "evaluate_tool.py").write_text(SCRIPTED_EVALUATOR)
        self.edit("tools.json", lambda t: t.update(evaluate={
            "argv": ["{python}", "{project}/evaluate_tool.py", "{workspace}", str(script)],
            "inputs": [{"path": "evaluate_tool.py"}]}))
        self.edit("task.json", lambda t: (
            t["acceptance"]["gates"].update(accuracy_delta={"min": -0.05}),
            t["acceptance"].update(paired={"accuracy_delta": {"statistic": "paired_difference", "confidence": 0.95,
                                                              "min_pairs": 50}})))
        self.correct_baseline()
        self.assertEqual(infra.planning_report(self.project)["configuration_issues"], [])
        return self.campaign()

    def test_a_crash_after_an_accepting_paired_verdict_is_not_a_rejection(self):
        """The campaign used to re-check a crashed evaluator's raw report, in which a paired gate
        has no value, and close the campaign as rejected although the computed verdict passed."""
        campaign = self.scripted("crash", "ok")
        result = campaign.run(timeout_s=120)
        self.assertEqual((result["category"], result["failure_class"]), ("E_TOOL", "infrastructure"), result)
        self.assertFalse(result.get("closed"))
        self.assertFalse((campaign.root / "candidates/baseline/outcome.json").exists())
        campaign.retry_stage("evaluate", reason="evaluation host restarted")
        result = campaign.run(timeout_s=120)
        self.assertTrue(result["accepted"], result)
        receipt = json.loads((campaign.root / "candidates/baseline/receipts/evaluate.json").read_text())
        verdict = receipt["acceptance"]["measurement_contract"]
        self.assertEqual(verdict["paired"]["accuracy_delta"]["statistic"], "paired_difference")
        self.assertGreater(verdict["paired"]["accuracy_delta"]["bound"], -0.05)
        # The receipt says what the verdict is about: the work it judged, the evaluator's own
        # inputs and the platform the evaluator reported, which matched the frozen target.
        binding = receipt["acceptance"]["binding"]
        task = json.loads((campaign.root / "task.json").read_text())
        self.assertEqual(binding["platform"], {key: task["target"][key] for key in ("backend", "soc_model", "sdk_version")})
        self.assertTrue({"implement", "compile", "deploy", "public_quality", "public_performance"}
                        <= set(binding["candidate_receipts"]))
        self.assertIn(str((self.project / "evaluate_tool.py").resolve()),
                      {str(Path(item["path"]).resolve()) for item in binding["evaluator_inputs"]})

    def test_a_malformed_or_misplaced_final_measurement_is_not_a_rejection(self):
        """Exit status zero used to make any failing final measurement a rejection, including one
        that leaves out a gate or was taken on another device. Neither is a verdict."""
        campaign = self.scripted("platform", "malformed", "ok")
        for expected in ("frozen target: soc_model", "measurement contract"):
            result = campaign.run(timeout_s=120)
            self.assertEqual((result["category"], result["failure_class"], result["stage_state"]),
                             ("E_TOOL", "infrastructure", "invalid_output"), result)
            self.assertFalse((campaign.root / "candidates/baseline/outcome.json").exists())
            self.assertIn(expected, result["stage_error"])
            campaign.retry_stage("evaluate", reason="evaluator fixed")
        self.assertTrue(campaign.run(timeout_s=120)["accepted"])

    def test_coordinator_error_is_retried_then_stops_without_an_outcome(self):
        self.correct_baseline()
        campaign = self.campaign()
        real, calls = Workflow.tick, {"transient": 0}

        def drifting(flow, router=None):
            if flow.workspace.name == "baseline":
                raise ValueError("pinned input drift: simulated")
            return real(flow, router)

        def hiccup(flow, router=None):
            if flow.workspace.name == "baseline" and calls["transient"] < 2:
                calls["transient"] += 1
                raise OSError("simulated storage hiccup")
            return real(flow, router)

        with patch.object(Workflow, "tick", drifting):
            result = campaign.run(timeout_s=120)
        self.assertEqual((result["status"], result["category"], result["failure_class"]),
                         ("needs_review", "E_COORDINATOR", "coordinator"), result)
        self.assertEqual(result["active_candidate"], "baseline")
        self.assertIsNone(result["accepted"])
        self.assertFalse((campaign.root / "candidates/baseline/outcome.json").exists())
        with patch.object(Workflow, "tick", hiccup):
            result = campaign.run(timeout_s=120, interval=.05)
        self.assertTrue(result["accepted"], result)
        self.assertEqual(calls["transient"], 2)

    def test_abandoned_candidate_frees_the_campaign_for_another_start(self):
        self.edit("hypotheses.json", lambda p: p.append(
            {"id": "alternative", "hypothesis": "Another starting point", "technique": "t",
             "parameters": {"method": "correct"}, "on_failure": []}))
        self.until_fixed("deploy")
        campaign = self.campaign()
        self.assertEqual(campaign.run(timeout_s=120)["category"], "E_DEPLOYMENT")
        with self.assertRaisesRegex(ValueError, "reason required"):
            campaign.resolve("abandon-candidate", reason=" ")
        campaign.resolve("abandon-candidate", reason="board image cannot host this layout", actor="tester")
        outcome = self.outcome(campaign, "baseline")
        self.assertEqual((outcome["category"], outcome["resolution"]["action"], outcome["automatic_replan"]),
                         ("E_DEPLOYMENT", "abandoned", False))
        self.fixed.touch()
        result = campaign.run(timeout_s=120)
        self.assertEqual(result["accepted_candidate"], "alternative", result)
        self.assertEqual(campaign.budget()["candidates_used"], 2)


@LINUX
class IterationTests(CampaignCase):
    def test_shared_phases_run_once_and_candidates_pin_them(self):
        campaign = self.campaign()
        self.assertTrue(campaign.run(timeout_s=120)["accepted"])
        shared = campaign.root / "shared"
        self.assertEqual([job["spec"]["stage_id"] for job in self.jobs(shared)],
                         ["inventory", "inventory_gate", "reference", "profile"])
        for candidate in ("baseline", "repair-numerics"):
            plan = json.loads((campaign.root / "candidates" / candidate / "workflow.json").read_text())
            self.assertEqual(plan["stages"][0]["id"], "hypothesis")
            self.assertEqual(plan["external_stages"], ["inventory", "inventory_gate", "reference", "profile"])
            pinned = {item["path"] for item in plan["stages"][0]["inputs"]}
            self.assertIn(str(shared / "reference.json"), pinned)
            self.assertIn(str(shared / "receipts/profile.json"), pinned)
            self.assertEqual(plan["infra"]["shared"]["workspace"], str(shared))
        self.assertEqual(campaign.context()["shared"]["workspace"], str(shared))

    def test_without_shared_phases_every_candidate_runs_the_full_chain(self):
        self.correct_baseline()
        self.edit("task.json", lambda t: t.pop("shared_phases"))
        campaign = self.campaign()
        self.assertTrue(campaign.run(timeout_s=120)["accepted"])
        self.assertFalse((campaign.root / "shared").exists())
        plan = json.loads((campaign.root / "candidates/baseline/workflow.json").read_text())
        self.assertEqual(len(plan["stages"]), 13)
        self.assertEqual(plan["external_stages"], [])

    def test_shared_failure_stops_before_any_candidate_and_can_be_retried(self):
        self.correct_baseline()
        self.until_fixed("inventory")
        campaign = self.campaign()
        result = campaign.run(timeout_s=120)
        self.assertEqual((result["phase"], result["category"], result["failure_class"]),
                         ("shared", "E_TOOL", "infrastructure"), result)
        self.assertEqual(campaign.budget()["candidates_used"], 0)
        self.fixed.touch()
        self.assertEqual(campaign.retry_stage(reason="probe cable reseated")["attempts"], {"inventory": 2})
        self.assertTrue(campaign.run(timeout_s=120)["accepted"])
        with self.assertRaisesRegex(ValueError, "closed campaign"):
            campaign.retry_stage("reference", reason="too late")

    def test_public_failure_is_repaired_inside_the_candidate(self):
        self.edit("task.json", lambda t: t["budget"].update(candidate_retries=1))
        self.edit("hypotheses.json", lambda p: (p[0]["parameters"].update(method="repairable"), p.pop()))
        campaign = self.campaign()
        result = campaign.run(timeout_s=180)
        self.assertEqual((result["accepted"], result["accepted_candidate"]), (True, "baseline"), result)
        self.assertEqual(campaign.budget()["candidates_used"], 1)
        folder = campaign.root / "candidates/baseline"
        self.assertEqual(self.outcome(campaign, "baseline")["rounds"], 2)
        first = json.loads((folder / "attempts/public_quality_gate/a1/outputs/public_quality_gate.json").read_text())
        self.assertEqual(first["category"], "E_NUMERICAL")  # the failed round's evidence is kept
        self.assertEqual(json.loads((folder / "attempts/implement/a1/outputs/implementation.json").read_text())["method"], "bad")
        self.assertEqual(json.loads((folder / "implementation.json").read_text())["method"], "correct")
        started = [job["spec"]["stage_id"] for job in self.jobs(folder)]
        self.assertEqual((started.count("hypothesis"), started.count("implement"), started.count("evaluate")), (1, 2, 1))
        entry = Workflow(folder).context("implement")["retries"][0]
        self.assertEqual((entry["actor"], entry["evidence"]["category"]), ("campaign", "E_NUMERICAL"))
        self.assertTrue(Path(entry["evidence"]["public_feedback"]["path"]).is_file())
        audit = json.loads((campaign.root / "audit.json").read_text())["events"]
        self.assertEqual([event["action"] for event in audit], ["candidate-retry"])

    def test_retry_budget_is_bounded_then_the_next_candidate_runs(self):
        self.edit("task.json", lambda t: t["budget"].update(candidate_retries=1))
        campaign = self.campaign()
        result = campaign.run(timeout_s=180)
        self.assertEqual(result["accepted_candidate"], "repair-numerics", result)
        baseline = self.outcome(campaign, "baseline")
        self.assertEqual((baseline["rounds"], baseline["category"]), (2, "E_NUMERICAL"))
        self.assertTrue(Path(baseline["public_feedback"]["path"]).is_file())

    def test_priority_orders_candidates_and_a_child_builds_on_its_parent(self):
        self.edit("hypotheses.json", lambda p: p.append(
            {"id": "child", "hypothesis": "Fix the parent's first divergence", "technique": "t",
             "parameters": {"method": "correct"}, "parent": "baseline", "on_failure": ["E_NUMERICAL"], "priority": 5}))
        campaign = self.campaign()
        result = campaign.run(timeout_s=120)
        self.assertEqual(result["accepted_candidate"], "child", result)  # outranks the earlier repair-numerics
        self.assertFalse((campaign.root / "candidates/repair-numerics").exists())
        plan = json.loads((campaign.root / "candidates/child/workflow.json").read_text())
        parent = plan["infra"]["parent"]
        baseline = self.outcome(campaign, "baseline")
        self.assertEqual(parent["candidate_id"], "baseline")
        self.assertIn(parent["outcome"]["path"], {item["path"] for item in plan["stages"][0]["inputs"]})
        self.assertEqual(plan["infra"]["development_feedback"], baseline["public_feedback"])
        self.assertEqual(self.outcome(campaign, "child")["parent"], "baseline")


@LINUX
class ObjectiveTests(CampaignCase):
    def test_objective_keeps_the_best_accepted_and_a_final_rejection_stops_tuning(self):
        self.correct_baseline()
        self.edit("task.json", lambda t: (t.update(objective={"metric": "latency_ms", "direction": "min"}),
                                          t["budget"].update(holdout_uses=3)))
        self.edit("hypotheses.json", lambda p: (p.pop(), p.append(
            {"id": "faster", "hypothesis": "Reduce latency further", "technique": "t",
             "parameters": {"method": "correct"}, "parent": "baseline", "on_accepted": True})))
        self.tool("evaluate", REJECTING.format(only_marked=True, code=0))
        campaign = self.campaign()
        result = campaign.run(timeout_s=180)
        self.assertEqual((result["status"], result["accepted"]), ("completed", True), result)
        self.assertEqual(campaign.budget()["candidates_used"], 2)  # did not stop at the first acceptance
        values = {name: self.outcome(campaign, name)["public"]["objective"]["value"] for name in ("baseline", "faster")}
        best = min(sorted(values), key=values.get)
        self.assertEqual(result["accepted_candidate"], best)
        self.assertEqual(result["best_candidate"]["candidate_id"], best)
        campaign.propose({"id": "reckless", "hypothesis": "Trade accuracy for speed", "technique": "t",
                          "parameters": {"method": "correct", "final": "fail"}, "on_accepted": True})
        result = campaign.run(timeout_s=180)
        self.assertEqual((result["status"], result["accepted_candidate"], result["closed"]), ("completed", best, True))
        self.assertEqual(result["closed_by"], {"candidate_id": "reckless", "category": "E_FINAL_ACCEPTANCE"})
        self.assertEqual(self.outcome(campaign, "reckless")["category"], "E_FINAL_ACCEPTANCE")
        with self.assertRaisesRegex(ValueError, "closed campaign"):
            campaign.propose({"id": "again", "hypothesis": "h", "technique": "t", "parameters": {}, "on_accepted": True})
        self.assertEqual(campaign.run()["accepted_candidate"], best)

    def test_the_holdout_budget_stops_tuning_after_its_last_use(self):
        """Each acceptance read the held-out data; with one use declared, no further candidate
        may be evaluated, so none is started."""
        self.correct_baseline()
        self.edit("task.json", lambda t: (t.update(objective={"metric": "latency_ms", "direction": "min"}),
                                          t["budget"].update(holdout_uses=1)))
        self.edit("hypotheses.json", lambda p: (p.pop(), p.append(
            {"id": "faster", "hypothesis": "Reduce latency further", "technique": "t",
             "parameters": {"method": "correct"}, "parent": "baseline", "on_accepted": True})))
        campaign = self.campaign()
        result = campaign.run(timeout_s=180)
        self.assertEqual((result["status"], result["accepted_candidate"], result["closed"], result["holdout_exhausted"]),
                         ("completed", "baseline", True, True), result)
        self.assertEqual(campaign.budget()["candidates_used"], 1)                # "faster" never started
        self.assertEqual((campaign.budget()["holdout_used"], campaign.budget()["holdout_uses"]), (1, 1))
        self.assertEqual(campaign.resume()["state"]["holdout_used"], 1)
        with self.assertRaisesRegex(ValueError, "closed campaign"):
            campaign.propose({"id": "again", "hypothesis": "h", "technique": "t", "parameters": {}, "on_accepted": True})


@LINUX
class WorkflowRetryTests(TempCase):
    def flow(self, stages):
        path = self.root / "plan.json"
        path.write_text(json.dumps({"schema_version": 1, "stages": stages}))
        workflow = Workflow.create(path, self.root / "work")
        self.addCleanup(lambda: workflow.kernel and workflow.kernel.close())
        return workflow

    def test_declared_retries_use_new_attempts_and_stop_at_the_bound(self):
        flaky = ("from pathlib import Path; p = Path('runs'); n = int(p.read_text()) if p.exists() else 0; "
                 "p.write_text(str(n + 1)); raise SystemExit(0 if n >= {} else 5)")
        workflow = self.flow([{"id": "probe", "retries": 1, "argv": [sys.executable, "-c", flaky.format(1)]},
                              {"id": "stuck", "retries": 1, "needs": ["probe"],
                               "argv": [sys.executable, "-c", "raise SystemExit(5)"]}])
        result = workflow.run(timeout_s=60, interval=.05)
        self.assertEqual(result["stages"], {"probe": "passed", "stuck": "failed"})
        self.assertEqual(workflow.snapshot()["attempts"], {"probe": 2, "stuck": 2})
        self.assertEqual([entry["actor"] for entry in workflow.retries()], ["workflow", "workflow"])
        self.assertEqual(len(workflow.kernel.status()), 4)

    def test_exit_zero_without_declared_output_is_that_stage_failing(self):
        write = "from pathlib import Path; Path('fixed').exists() and Path('out.json').write_text('{}')"
        workflow = self.flow([{"id": "one", "argv": [sys.executable, "-c", write],
                               "outputs": [{"id": "out", "path": "{workspace}/out.json"}]}])
        result = workflow.run(timeout_s=60, interval=.05)
        self.assertEqual((result["status"], result["failed_stages"], result["stages"]["one"]),
                         ("needs_review", ["one"], "invalid_output"))
        self.assertIn("missing or escaped stage output", result["stage_errors"]["one"])
        (workflow.workspace / "fixed").touch()
        with self.assertRaisesRegex(ValueError, "reason required"):
            workflow.retry("one", reason="")
        workflow.retry("one", reason="output path repaired")
        self.assertEqual(workflow.run(timeout_s=60, interval=.05)["status"], "completed")

    def test_retry_archives_superseded_evidence_and_cascades_to_dependents(self):
        stamp = "import time; from pathlib import Path; Path('{}.txt').write_text(str(time.time_ns()))"
        workflow = self.flow([
            {"id": "build", "argv": [sys.executable, "-c", stamp.format("build")],
             "outputs": [{"id": "out", "path": "{workspace}/build.txt"}]},
            {"id": "check", "needs": ["build"], "argv": [sys.executable, "-c", stamp.format("check")],
             "outputs": [{"id": "out", "path": "{workspace}/check.txt"}]},
            {"id": "aside", "argv": [sys.executable, "-c", "pass"]}])
        self.assertEqual(workflow.run(timeout_s=60, interval=.05)["status"], "completed")
        before = (workflow.workspace / "build.txt").read_text()
        with self.assertRaisesRegex(ValueError, "unknown stage"):
            workflow.retry("missing", reason="x")
        receipt = workflow.retry("build", reason="toolchain rebuilt", actor="tester")
        self.assertEqual(receipt["attempts"], {"build": 2, "check": 2})  # the independent stage is untouched
        self.assertFalse((workflow.workspace / "build.txt").exists())
        archive = workflow.workspace / "attempts/build/a1"
        self.assertEqual((archive / "outputs/build.txt").read_text(), before)
        self.assertEqual(json.loads((archive / "receipt.json").read_text())["job_id"], workflow.task + "-build")
        self.assertEqual(workflow.snapshot()["status"], "paused")
        self.assertEqual(workflow.run(timeout_s=60, interval=.05)["status"], "completed")
        self.assertNotEqual((workflow.workspace / "build.txt").read_text(), before)
        self.assertEqual(json.loads((workflow.workspace / "receipts/check.json").read_text())["job_id"],
                         workflow.task + "-check.a2")
        handoff = workflow.context("check")
        self.assertEqual((handoff["attempt"], handoff["retries"][0]["reason"]), (2, "toolchain rebuilt"))
        self.assertEqual(workflow.context("aside")["attempt"], 1)
        self.assertEqual(len(workflow.kernel.status()), 5)

    def test_rejected_evaluation_cannot_be_retried(self):
        measure = "from pathlib import Path; Path('m.json').write_text('{\"top1\": 844}')"
        workflow = self.flow([
            {"id": "build", "argv": [sys.executable, "-c", "pass"]},
            {"id": "evaluate", "role": "evaluator", "needs": ["build"], "argv": [sys.executable, "-c", measure],
             "outputs": [{"id": "measurements", "path": "{workspace}/m.json"}],
             "acceptance": {"measurements": "{workspace}/m.json", "contract": {"gates": {"top1": {"min": 922}}}}}])
        self.assertEqual(workflow.run(timeout_s=60, interval=.05)["stages"]["evaluate"], "rejected")
        for stage in ("evaluate", "build"):  # neither the verdict nor the work it judged
            with self.assertRaisesRegex(ValueError, "rejection is final"):
                workflow.retry(stage, reason="try again")
        self.assertEqual(workflow.snapshot().get("attempts"), None)

    def test_interrupted_retry_rolls_forward_before_the_next_attempt(self):
        workflow = self.flow([{"id": "one", "argv": [sys.executable, "-c", "open('out.txt', 'w').write('x')"],
                               "outputs": [{"id": "out", "path": "{workspace}/out.txt"}]}])
        self.assertEqual(workflow.run(timeout_s=60, interval=.05)["status"], "completed")
        real = Workflow._recover

        def dying(flow):  # the new attempt numbers are durable, the old files not yet moved
            if not all(entry["archived"] for entry in flow.retries()):
                raise OSError("controller died mid-archive")
            return real(flow)

        with patch.object(Workflow, "_recover", dying):
            with self.assertRaises(OSError):
                workflow.retry("one", reason="redo")
        self.assertFalse(workflow.retries()[0]["archived"])
        self.assertTrue((workflow.workspace / "receipts/one.json").exists())  # not yet moved aside
        self.assertEqual(workflow.run(timeout_s=60, interval=.05)["status"], "completed")
        self.assertTrue(workflow.retries()[0]["archived"])
        self.assertTrue((workflow.workspace / "attempts/one/a1/receipt.json").exists())
        self.assertEqual(json.loads((workflow.workspace / "receipts/one.json").read_text())["job_id"],
                         workflow.task + "-one.a2")


if __name__ == "__main__":
    unittest.main()
