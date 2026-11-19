"""Operating cost and operability: drift reporting, fast verification, queues, policy and routing."""
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from oak_forge import infra, workflow as workflow_module
from oak_forge.campaign import Campaign
from oak_forge.infra_gate import verify_evidence
from oak_forge.runtime.kernel import DEFAULT_POLICY, Kernel, RuntimeErrorCode, alive, atomic_json, digest
from oak_forge.workflow import Workflow, validate

LINUX = unittest.skipUnless(sys.platform == "linux", "process execution requires Linux")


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
            print("Operations test workspace retained: " + str(self.root), file=sys.stderr)
            return
        self.temp.cleanup()

    def edit(self, name, mutate):
        path = self.project / name
        value = json.loads(path.read_text())
        mutate(value)
        atomic_json(path, value)

    def campaign(self):
        return Campaign.create(self.project, self.root / "campaign")

    def flow(self, plan, name="work"):
        path = self.root / (name + ".json")
        path.write_text(json.dumps({"schema_version": 1, **plan}))
        workflow = Workflow.create(path, self.root / name)
        self.addCleanup(lambda: workflow.kernel and workflow.kernel.close())
        return workflow


class DriftTests(TempCase):
    def test_history_stays_readable_and_execution_still_refuses(self):
        campaign = self.campaign()
        skill = self.project / "skills/operator-engineering/SKILL.md"
        skill.write_text(skill.read_text() + "\nedited after the freeze\n")
        reopened = Campaign(campaign.root)  # constructing no longer verifies every pin
        state = reopened.snapshot()
        self.assertEqual(state["integrity"]["drift"], ["campaign input drift: " + str(skill)])
        self.assertEqual(state["status"], "not_started")
        self.assertEqual(reopened.context()["state"]["integrity"]["ok"], False)
        self.assertEqual(len(reopened.context()["proposals"]), 2)
        for refused in (reopened.verify, lambda: reopened.propose(
                {"id": "new", "hypothesis": "h", "technique": "t", "parameters": {}})):
            with self.assertRaisesRegex(ValueError, "campaign input drift"):
                refused()
        cli = subprocess.run([sys.executable, "-m", "oak_forge", "infra", "status", "--campaign", str(campaign.root)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertFalse(json.loads(cli.stdout)["integrity"]["ok"])

    def test_editing_the_project_files_afterwards_is_not_drift(self):
        campaign = self.campaign()
        self.edit("hypotheses.json", lambda p: p.append(
            {"id": "next-campaign", "hypothesis": "h", "technique": "t", "parameters": {}, "on_failure": []}))
        self.edit("tools.json", lambda t: t["compile"].update(timeout_s=30))
        self.edit("task.json", lambda t: t["budget"].update(max_candidates=9))
        self.assertNotIn("integrity", Campaign(campaign.root).snapshot())
        Campaign(campaign.root).verify()
        recorded = {Path(item["path"]).name for item in campaign.frozen["project_files"]}
        self.assertEqual(recorded, {"project.json", "task.json", "tools.json", "hypotheses.json"})
        self.assertEqual(campaign.frozen["task"]["budget"]["max_candidates"], 3)  # the frozen copy governs

    def test_missing_pin_and_registry_edits_are_reported(self):
        campaign = self.campaign()
        (self.project / "skills/numerical-validation/oak-skill.json").unlink()
        (campaign.root / "registry.json").write_text('{"proposals": []}')
        drift = Campaign(campaign.root).snapshot()["integrity"]["drift"]
        self.assertTrue(any("numerical-validation/oak-skill.json" in item for item in drift))
        self.assertIn("proposal registry drift; use infra propose", drift)

    def test_stage_handoff_is_strict_unless_history_is_inspected(self):
        script = self.root / "tool.py"
        script.write_text("pass\n")
        workflow = self.flow({"stages": [{"id": "one", "argv": [sys.executable, str(script)],
                                          "inputs": [{"path": str(script)}]}]})
        self.assertNotIn("integrity", workflow.context("one"))
        script.write_text("changed\n")
        with self.assertRaisesRegex(ValueError, "pinned input drift"):
            workflow.context("one")
        handoff = workflow.context("one", strict=False)
        self.assertEqual(handoff["integrity"], {"ok": False, "drift": ["pinned input drift: " + str(script)]})
        script.unlink()
        self.assertEqual(len(workflow.drift()), 1)
        cli = subprocess.run([sys.executable, "-m", "oak_forge", "context", "--workspace", str(workflow.workspace),
                              "--stage", "one", "--allow-drift"], capture_output=True, text=True, timeout=60)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertFalse(json.loads(cli.stdout)["integrity"]["ok"])


class ProvenanceTests(TempCase):
    """A pin says the bytes did not change during this campaign. It does not say which
    version of the deciding arithmetic they are: the anchor is whatever was on disk at
    freeze time. That difference is now recorded instead of being left unstated."""

    def manifest(self):
        recorded = infra.release_manifest()
        if recorded is None:
            self.skipTest("no release manifest in this installation")
        return recorded

    def test_freezing_records_which_release_the_framework_source_is(self):
        manifest, campaign = self.manifest(), self.campaign()
        framework = campaign.frozen["framework"]
        self.assertEqual(framework["release"], manifest["release"])
        self.assertIn("infra_gate.py", {Path(pin["path"]).name for pin in campaign.frozen["pins"]})
        recorded = {name for name in manifest["files"] if name.startswith("src/") and name.endswith(".py")}
        buckets = set(framework["matched"]) | set(framework["changed"]) | set(framework["absent"])
        self.assertEqual(buckets, recorded)  # every recorded source lands in exactly one bucket
        self.assertNotIn("src/oak_forge/data/demo.json", framework["absent"])  # a campaign pins sources
        state = campaign.snapshot()
        self.assertNotIn("integrity", state)  # the inputs are intact either way
        if framework["verified"]:
            self.assertEqual((framework["changed"], framework["unlisted"]), ([], []))
            self.assertNotIn("framework", state)
        else:
            self.assertEqual(state["framework"]["changed"], framework["changed"])

    def test_comparison_names_changed_absent_and_unlisted_files(self):
        manifest = self.manifest()
        package = Path(infra.__file__).resolve().parent
        changed = infra.release_state([{"path": str(package / "infra_gate.py"), "sha256": "0" * 64}])
        self.assertEqual(changed["changed"], ["src/oak_forge/infra_gate.py"])
        self.assertFalse(changed["verified"])
        self.assertIn("src/oak_forge/campaign.py", changed["absent"])  # recorded, not pinned by this call
        added = infra.release_state([{"path": str(package / "brand_new.py"), "sha256": "1" * 64}])
        self.assertEqual(added["unlisted"], ["src/oak_forge/brand_new.py"])
        self.assertEqual(infra.release_state([])["changed"], [])  # nothing pinned, nothing contradicted
        intact = [{"path": str(package.parent / name[4:]), "sha256": sha} for name, sha in manifest["files"].items()
                  if name.startswith("src/") and name.endswith(".py")]
        self.assertTrue(infra.release_state(intact)["verified"])

    def test_digest_marks_the_candidate_that_is_still_active(self):
        campaign = self.campaign()
        proposal = campaign.proposals()[0]
        folder = campaign.root / "candidates" / proposal["id"]
        folder.mkdir(parents=True)
        atomic_json(folder / "proposal.json", proposal)
        self.assertEqual(campaign.digest()["candidates"][0]["status"], "open")
        atomic_json(campaign.root / "result.json", {"status": "needs_review", "active_candidate": proposal["id"]})
        self.assertEqual(campaign.digest()["candidates"][0]["status"], "active")


class EvidenceTests(TempCase):
    def test_framework_hashes_evidence_and_only_cross_checks_a_reported_sha(self):
        task = {"scope": "target_device"}
        evidence = self.root / "trace.bin"
        evidence.write_bytes(b"raw trace")
        verify_evidence(task, {"evidence": [{"path": str(evidence)}]}, self.root)
        verify_evidence(task, {"evidence": [{"path": str(evidence), "sha256": digest(evidence)}]}, self.root)
        outside = Path(tempfile.gettempdir()).resolve() / "elsewhere.bin"
        for bad in ([{"path": str(evidence), "sha256": "0" * 64}], [{"path": str(outside)}],
                    [{"path": str(self.root / "missing.bin")}], []):
            with self.assertRaises(ValueError):
                verify_evidence(task, {"evidence": bad}, self.root)


class KernelTests(TempCase):
    def kernel(self, name="state", **options):
        resources = {key: str(self.root / (key + ".lock")) for key in ("board", "adb_sync", "adb_transport", "jtag")}
        kernel = Kernel.initialize(str(self.root / name), resources, **options)
        self.addCleanup(kernel.close)
        return kernel

    def spec(self, **extra):
        return {"job_id": "j", "task_id": "t", "argv": ["true"], "cwd": str(self.root), **extra}

    def test_reads_use_a_query_only_view(self):
        kernel = self.kernel()
        self.assertEqual(kernel.status(), [])
        self.assertEqual(kernel.events(), [])
        with kernel.reading() as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute("INSERT INTO tasks VALUES('x', NULL, 0)")
            with self.assertRaises(RuntimeErrorCode):
                kernel.status()  # one view at a time per thread, as with write transactions
        with kernel.transaction() as db:
            db.execute("INSERT INTO tasks VALUES('x', NULL, 0)")
        with kernel.reading() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 1)

    def test_default_policy_keeps_the_device_rules_and_a_runtime_may_declare_its_own(self):
        legacy = self.kernel()
        self.assertEqual(legacy.normalize(self.spec(resources=["board", "adb_sync"]))["resources"],
                         ["adb_sync", "adb_transport", "board"])
        with self.assertRaises(RuntimeErrorCode) as refused:
            legacy.normalize(self.spec(resources=["adb_sync"]))
        self.assertEqual(refused.exception.code, "resource_requires_lease")
        self.assertNotIn("policy", legacy.config)
        policy = {"requires": {"jtag": ["board"]}}
        custom = self.kernel("custom", policy=policy)
        self.assertEqual(custom.normalize(self.spec(resources=["adb_sync"]))["resources"], ["adb_sync"])
        with self.assertRaises(RuntimeErrorCode):
            custom.normalize(self.spec(resources=["jtag"]))
        for other in (DEFAULT_POLICY, {"requires": {"jtag": "board"}}, {"unknown": {}}):
            with self.assertRaises(RuntimeErrorCode):
                self.kernel("custom", policy=other)
        self.assertEqual(Kernel(str(self.root / "custom")).config["policy"], policy)

    def test_queue_timeout_and_policy_are_validated(self):
        kernel = self.kernel()
        self.assertEqual(kernel.normalize(self.spec(queue_timeout_s=2))["queue_timeout_s"], 2.0)
        with self.assertRaises(RuntimeErrorCode):
            kernel.normalize(self.spec(queue_timeout_s=0))
        stage = {"id": "one", "argv": ["true"]}
        validate({"schema_version": 1, "resource_policy": {"yields_to": {"a": ["b"]}}, "stages": [{**stage, "queue_timeout_s": 5}]})
        with self.assertRaises(ValueError):
            validate({"schema_version": 1, "stages": [{**stage, "queue_timeout_s": -1}]})
        with self.assertRaises(RuntimeErrorCode):
            validate({"schema_version": 1, "resource_policy": {"requires": []}, "stages": [stage]})
        self.edit("project.json", lambda p: p.update(resource_policy={"requires": "board"}))
        self.edit("task.json", lambda t: t["budget"].update(queue_timeout_s=0))
        issues = infra.planning_report(self.project)["configuration_issues"]
        self.assertIn("resource_policy needs requires/implies/yields_to maps of resource names", issues)
        self.assertIn("positive integer budget required: queue_timeout_s", issues)


class RoutingTests(TempCase):
    class Router:
        def __init__(self, answer):
            self.answer, self.calls = answer, []

        def choose(self, choices, status):
            self.calls.append((choices, status))
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer, {"model": "fixture", "stage_ids": self.answer, "usage": {}}

    def setUp(self):
        super().setUp()
        self.edit("hypotheses.json", lambda p: p.append(
            {"id": "alternative", "hypothesis": "Another starting point", "technique": "t",
             "parameters": {"method": "correct"}, "on_failure": []}))
        self.campaign_ = self.campaign()

    def decisions(self):
        return [json.loads(path.read_text()) for path in sorted((self.campaign_.root / "decisions").glob("*.json"))]

    def test_router_picks_among_eligible_hypotheses_from_public_facts(self):
        campaign, router = self.campaign_, self.Router(["alternative"])
        self.assertEqual(campaign._select(campaign.proposals())["id"], "baseline")  # registration order by default
        self.assertEqual(campaign._select(campaign.proposals(), router)["id"], "alternative")
        choices, status = router.calls[0]
        self.assertEqual([choice["id"] for choice in choices], ["baseline", "alternative"])  # only eligible ones
        self.assertEqual(set(choices[0]), {"id", "role", "summary"})
        self.assertEqual(status, {"closed_candidates": []})
        self.assertEqual((self.decisions()[0]["status"], self.decisions()[0]["eligible"]),
                         ("answered", ["baseline", "alternative"]))

    def test_router_problems_fall_back_to_priority_order_within_a_call_budget(self):
        campaign = self.campaign_
        for answer in (ValueError("provider_http_503"), []):
            self.assertEqual(campaign._select(campaign.proposals(), self.Router(answer))["id"], "baseline")
        self.assertEqual([item["status"] for item in self.decisions()], ["fallback", "fallback"])
        campaign.frozen["task"]["budget"]["router_calls"] = 2
        spent = self.Router(["alternative"])
        self.assertEqual(campaign._select(campaign.proposals(), spent)["id"], "baseline")
        self.assertEqual(spent.calls, [])  # the two recorded calls used the budget
        single = self.Router(["baseline"])
        self.assertEqual(campaign._select(campaign.proposals()[:1], single)["id"], "baseline")
        self.assertEqual(single.calls, [])  # nothing to choose between


@LINUX
class ExecutionTests(TempCase):
    def test_ticks_trust_settled_files_and_still_catch_changes(self):
        pinned = self.root / "weights.bin"
        pinned.write_bytes(b"x" * 4096)
        os.utime(pinned, (time.time() - 60, time.time() - 60))  # a settled input, not one written a moment ago
        workflow = self.flow({"stages": [{"id": "slow", "inputs": [{"path": str(pinned)}],
                                          "argv": [sys.executable, "-c", "import time; time.sleep(1.2)"]}]})
        hashed, ticks, real_digest, real_tick = [], [], workflow_module.digest, Workflow.tick

        def counting(path):
            hashed.append(str(path))
            return real_digest(path)

        def tick(flow, router=None):
            ticks.append(1)
            return real_tick(flow, router)

        with patch.object(workflow_module, "digest", counting), patch.object(Workflow, "tick", tick):
            result = workflow.run(timeout_s=60, interval=.05)
        self.assertEqual(result["status"], "completed")
        self.assertGreater(len(ticks), 8)
        # Read once on the first tick and once more before reporting completion, not once per tick.
        self.assertEqual(hashed.count(str(pinned)), 2, (len(ticks), hashed.count(str(pinned))))
        stamp = pinned.stat()
        pinned.write_bytes(b"y" * 4096)  # same size, and the original mtime put back
        os.utime(pinned, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        again = workflow.run(timeout_s=60, interval=.05)
        self.assertEqual((again["status"], again["category"]), ("needs_review", "E_COORDINATOR"))
        self.assertIn("pinned input drift", again["reason"])

    def test_a_stage_stops_waiting_for_a_lease_after_its_queue_timeout(self):
        lock = self.root / "board.lock"
        workflow = self.flow({"resources": {"board": str(lock)}, "stages": [
            {"id": "deploy", "resources": ["board"], "queue_timeout_s": 0.5,
             "argv": [sys.executable, "-c", "open('started', 'w').close()"]}]})
        with lock.open("a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)  # another experiment owns the board
            result = workflow.run(timeout_s=60, interval=.05)
        self.assertEqual((result["status"], result["stages"]), ("needs_review", {"deploy": "timed_out"}))
        job = workflow.kernel.status()[0]
        self.assertEqual(job["data"]["error_code"], "resource_wait_timeout")
        self.assertFalse((workflow.workspace / "started").exists())

    def test_budget_exhaustion_cancels_work_still_queued_for_a_lease(self):
        lock = self.root / "board.lock"
        self.edit("project.json", lambda p: p.update(resources={"board": str(lock)}))
        self.edit("tools.json", lambda t: t["inventory"].update(resources=["board"]))
        campaign = self.campaign()
        with lock.open("a+") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(campaign.run(timeout_s=2)["status"], "paused")  # the job keeps waiting for the board
            waiting = Kernel(str(campaign.root / "shared/runtime"))
            self.addCleanup(waiting.close)
            self.assertEqual(waiting.status()[0]["status"], "waiting_resources")
            campaign.frozen["created_at"] = time.time() - 10000  # the wall budget runs out while it waits
            atomic_json(campaign.root / "campaign.json", campaign.frozen)
            atomic_json(campaign.root / "freeze.json", {"campaign_sha256": digest(campaign.root / "campaign.json")})
            result = Campaign(campaign.root).run()
            self.assertEqual((result["status"], result["cancelled_queued"]), ("budget_exhausted", {"shared": ["inventory"]}))
            deadline = time.monotonic() + 15
            while waiting.status()[0]["status"] != "cancelled":
                self.assertLess(time.monotonic(), deadline, waiting.status()[0]["status"])
                time.sleep(.05)
        time.sleep(.3)  # the lease is free now; the cancelled job must not start
        self.assertFalse((campaign.root / "shared/inventory.json").exists())


if __name__ == "__main__":
    unittest.main()
