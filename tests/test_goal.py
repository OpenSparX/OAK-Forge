import fcntl
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from oak_forge import goal, infra
from oak_forge.campaign import Campaign
from oak_forge.runtime.kernel import TERMINAL, alive, atomic_json
from oak_forge.workflow import Workflow


def fixture(root):
    rule = {"equals": True}
    contract = {"revision": 1, "goal": "Preserve exact state across optimized inference",
                "constraints": ["Run on CPU for this protocol fixture"],
                "requirements": {"state": {"description": "Exact state match", "stage": "evaluate",
                                           "gate": "state_exact", "rule": rule}},
                "stages": {"implement": ["state"], "evaluate": ["state"]}}
    atomic_json(root / "goal.json", contract)
    plan = {"schema_version": 1, "goal": contract["goal"], "goal_contract": "goal.json",
            "stages": [{"id": "implement", "role": "worker", "argv": ["{python}", "-c", "pass"]},
                       {"id": "evaluate", "role": "evaluator", "needs": ["implement"],
                        "argv": ["{python}", "-c", "from pathlib import Path; "
                                 "Path('measurements.json').write_text('{\"compile_ok\": true}')"],
                        "outputs": [{"id": "measurements", "path": "{workspace}/measurements.json"}],
                        "acceptance": {"measurements": "{workspace}/measurements.json",
                                       "contract": {"gates": {"state_exact": rule}}}}]}
    return plan, contract


def freeze(root, plan, name):
    source = root / (name + ".json")
    atomic_json(source, plan)
    return Workflow.create(source, root / name)


def replay(root):
    plan, contract = fixture(root)
    inputs = []
    for number in range(32):
        path = root / f"registered-input-{number:02d}.json"
        atomic_json(path, {})
        inputs.append({"path": str(path)})
    plan["stages"][1]["inputs"] = inputs
    legacy = freeze(root, {k: v for k, v in plan.items() if k != "goal_contract"}, "legacy")
    bound = freeze(root, plan, "current")
    for workflow in (legacy, bound):
        atomic_json(workflow.workspace / "receipts/implement.json",
                    {"passed": True, "outputs": [{"path": item["path"], "sha256": "a" * 64} for item in inputs]})
    old_context, new_context = legacy.context("evaluate"), bound.context("evaluate")
    states = [{"status": "not_started"}]
    states += [{"status": "running", "progress": n} for n in range(24)]
    states += [{"status": "running", "coordinator": {"recorded_state": "running", "alive": False}}] * 2
    states += [{"status": "running"}]
    states += [{"status": "completed", "accepted": True}] * 2
    cursor, events = "", []
    for state in states:
        atomic_json(bound.workspace / "result.json", state)
        change = goal.observe(bound.snapshot(), cursor)
        if change["wake"]:
            events.append(change["event"])
        cursor = change["cursor"]
    atomic_json(root / "goal.json", {**contract, "revision": 2})
    atomic_json(legacy.workspace / "result.json", states[-1])
    for _ in range(2):
        change = goal.observe(bound.snapshot(), cursor)
        if change["wake"]:
            events.append(change["event"])
        cursor = change["cursor"]
    return {"legacy_bytes": len(json.dumps(old_context, ensure_ascii=False).encode()),
            "brief_bytes": len(json.dumps(new_context, ensure_ascii=False).encode()),
            "polls": len(states) + 2, "events": events, "legacy_after_revision": legacy.snapshot()["status"],
            "bound_after_revision": bound.tick()["category"],
            "raw_receipt_recoverable": Path(new_context["upstream_receipts"]["implement"]).is_file()}


class GoalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_compact_replay(self):
        report = replay(self.root)
        self.assertLess(report["brief_bytes"], report["legacy_bytes"] / 2)
        self.assertEqual(report["events"], ["coordinator_lost", "completed", "needs_review"])
        self.assertEqual(report["legacy_after_revision"], "completed")
        self.assertEqual(report["bound_after_revision"], "E_STALE_GOAL")
        self.assertTrue(report["raw_receipt_recoverable"])

    def test_rejects_a_different_evaluator_rule(self):
        plan, _ = fixture(self.root)
        plan["stages"][1]["acceptance"]["contract"]["gates"]["state_exact"] = {"equals": False}
        with self.assertRaisesRegex(ValueError, "no matching frozen evaluator gate"):
            freeze(self.root, plan, "drift")

    def test_stale_router_choice_cannot_submit_and_no_call_without_choice(self):
        plan, contract = fixture(self.root)
        kernel = Mock()
        kernel.status.return_value = []
        router = Mock()
        linear = freeze(self.root, plan, "linear")
        with patch.object(linear, "_open", return_value=kernel):
            linear.tick(router)
        router.choose.assert_not_called()
        self.assertEqual(kernel.submit.call_count, 1)

        plan["stages"].append({**plan["stages"][0], "id": "other"})
        contract["stages"]["other"] = ["state"]
        atomic_json(self.root / "goal.json", contract)
        parallel = freeze(self.root, plan, "parallel")
        kernel.reset_mock()

        def choose(choices, states):
            self.assertEqual(choices[0]["advances"], ["state"])
            atomic_json(self.root / "goal.json", {**contract, "revision": 2})
            return ["implement"], {}

        router.choose.side_effect = choose
        with patch.object(parallel, "_open", return_value=kernel):
            self.assertEqual(parallel.tick(router)["category"], "E_STALE_GOAL")
        kernel.submit.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "requires Linux Worker runtime")
    def test_goal_change_while_waiting_for_lease_blocks_worker_exec(self):
        plan, contract = fixture(self.root)
        resource = self.root / "cpu-fixture.lock"
        plan["resources"] = {"fixture": str(resource)}
        plan["stages"][0]["resources"] = ["fixture"]
        plan["stages"][0]["argv"][-1] = "from pathlib import Path; Path('started').touch()"
        workflow = freeze(self.root, plan, "queued")
        with resource.open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            workflow.tick()
            self.addCleanup(workflow.kernel.close)
            job_id = workflow._job(plan["stages"][0])
            self.wait(lambda: workflow.kernel.status(job_id)["status"] == "waiting_resources")
            atomic_json(self.root / "goal.json", {**contract, "revision": 2})
        self.wait(lambda: workflow.kernel.status(job_id)["status"] in TERMINAL)
        self.wait(lambda: not alive(workflow.kernel.status(job_id)["data"].get("runner")))
        self.assertEqual(workflow.tick()["category"], "E_STALE_GOAL")
        self.assertFalse((workflow.workspace / "started").exists())

    @unittest.skipUnless(sys.platform == "linux", "requires Linux Worker runtime")
    def test_zero_exit_with_unrelated_measurement_leaves_requirement_open(self):
        plan, _ = fixture(self.root)
        workflow = freeze(self.root, plan, "rejected")
        result = workflow.run(timeout_s=30, interval=.05)
        self.addCleanup(workflow.kernel.close)
        self.wait(lambda: not any(alive(job["data"].get("runner")) for job in workflow.kernel.status()))
        self.assertEqual(result["stages"], {"implement": "passed", "evaluate": "rejected"})
        self.assertEqual(result["open_requirements"], ["state"])
        self.assertFalse(result["accepted"])

    @unittest.skipUnless(sys.platform == "linux", "requires Linux Worker runtime")
    def test_campaign_closes_goal_with_verified_receipt_and_preserves_it_on_revision(self):
        project = self.root / "project"
        infra.create_project(project, fixture=True)
        config = json.loads((project / "project.json").read_text())
        atomic_json(project / "project.json", {**config, "goal_contract": "goal.json"})
        proposals = json.loads((project / "hypotheses.json").read_text())
        atomic_json(project / "hypotheses.json", [{**proposals[0], "advances": ["state"],
                                                   "parameters": {"method": "correct"}}])
        _, contract = fixture(self.root)
        phases = infra.PHASES_BY_KIND["inference_acceleration"] + [
            "inventory_gate", "public_quality_gate", "public_performance_gate"]
        contract["stages"] = {phase: ["state"] for phase in phases}
        atomic_json(project / "goal.json", contract)
        campaign = Campaign.create(project, self.root / "campaign")
        self.assertIn("state", campaign.context()["open_requirements"])
        result = campaign.run(timeout_s=60, interval=.05)
        workflow = Workflow(campaign.root / "candidates/baseline")
        kernel = workflow._open()
        self.addCleanup(kernel.close)
        self.wait(lambda: not any(alive(job["data"].get("runner")) for job in kernel.status()))
        self.assertTrue(result["accepted"])
        self.assertEqual(result["open_requirements"], [])
        self.assertTrue(Path(result["requirement_evidence"]["state"]["receipt"]).is_file())
        atomic_json(project / "goal.json", {**contract, "revision": 2})
        self.assertEqual(campaign.run()["category"], "E_STALE_GOAL")
        self.assertTrue(json.loads((campaign.root / "result.json").read_text())["accepted"])

    def wait(self, condition):
        deadline = time.monotonic() + 15
        while not condition():
            if time.monotonic() >= deadline:
                self.fail("timed out waiting for the CPU fixture")
            time.sleep(.05)
