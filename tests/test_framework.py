import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from oak_forge.acceptance import check
from oak_forge.project import initialize
from oak_forge.runtime.kernel import atomic_json
from oak_forge.worker import WorkerContext, CommandFailed
from oak_forge.workflow import Workflow


class TempCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.doCleanups()
        self.temp.cleanup()


class OnboardingTests(TempCase):
    def test_project_is_complete_and_does_not_overwrite(self):
        result = initialize(self.root / "project")
        plan = json.loads(Path(result["manifest"]).read_text())
        self.assertEqual(len(plan["stages"]), 5)
        self.assertTrue((self.root / "project/worker.py").is_file())
        self.assertEqual(len(list((self.root / "project/skills").glob("*/SKILL.md"))), 6)
        with self.assertRaises(ValueError):
            initialize(self.root / "project")

    def test_handoff_binds_goal_stage_skills_and_upstream(self):
        result = initialize(self.root / "project")
        flow = Workflow.create(result["manifest"], self.root / "work")
        context = flow.context("engineer")
        self.assertEqual(context["workflow_sha256"], flow.plan_sha)
        self.assertEqual(context["stage"]["role"], "engineer")
        self.assertEqual(len(context["skills"]), 6)
        self.assertEqual(context["upstream_receipts"]["plan"]["status"], "not_available")
        with self.assertRaises(ValueError):
            flow.context("unknown")

    def test_outputs_cannot_overwrite_coordinator_state(self):
        for index, name in enumerate(["result.json", "workflow.json", "runtime/state.sqlite", "receipts/fake.json"]):
            path = self.root / ("plan-" + str(index) + ".json")
            path.write_text(json.dumps({"schema_version": 1, "stages": [
                {"id": "one", "argv": [sys.executable, "-c", "pass"],
                 "outputs": [{"id": "out", "path": "{workspace}/" + name}]}]}))
            with self.assertRaises(ValueError):
                Workflow.create(path, self.root / ("work-" + str(index)))

    def test_invalid_threshold_rejected_before_measurements_exist(self):
        for rule in [{"max": float("nan")}, {"min": 3, "max": 2}, {"min": True}]:
            with self.assertRaises(ValueError):
                check({"gates": {"score": rule}}, {})

    def test_doctor_contains_no_environment_credentials(self):
        from oak_forge.doctor import inspect
        with patch.dict("os.environ", {"OAK_FORGE_API_KEY": "fixture-not-a-real-key"}):
            result = inspect()
        self.assertNotIn("fixture-not-a-real-key", json.dumps(result))
        self.assertIsInstance(result["execution_ready"], bool)


class CommandTests(TempCase):
    def setUp(self):
        super().setUp()
        self.events = []
        fake = SimpleNamespace(root=self.root / "runtime",
            status=lambda _: {"spec": {"cwd": str(self.root), "stage_id": "engineer"}},
            message=lambda *args: self.events.append(args))
        self.context = WorkerContext(fake, "test-job")
        self.patcher = patch("oak_forge.worker.child_process_options", return_value={})
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_separate_streams_and_returncode_are_durable(self):
        receipt = self.context.command("tool", [sys.executable, "-c", "import sys; print('out'); print('err',file=sys.stderr)"])
        self.assertEqual(receipt["returncode"], 0)
        self.assertEqual(Path(receipt["streams"]["stdout"]["path"]).read_text(), "out\n")
        self.assertEqual(Path(receipt["streams"]["stderr"]["path"]).read_text(), "err\n")
        self.assertEqual(json.loads(Path(receipt["receipt_path"]).read_text()), receipt)

    def test_failed_tool_keeps_logs_before_raising(self):
        with self.assertRaises(CommandFailed) as caught:
            self.context.command("bad", [sys.executable, "-c", "import sys; print('failure',file=sys.stderr); sys.exit(7)"])
        receipt = caught.exception.receipt
        self.assertEqual(receipt["returncode"], 7)
        self.assertIn("failure", Path(receipt["streams"]["stderr"]["path"]).read_text())
        self.assertTrue(Path(receipt["receipt_path"]).exists())

    def test_launch_error_keeps_evidence(self):
        with self.assertRaises(CommandFailed) as caught:
            self.context.command("missing", [str(self.root / "does-not-exist")])
        self.assertIsNone(caught.exception.receipt["returncode"])
        self.assertEqual(caught.exception.receipt["error_type"], "FileNotFoundError")

    def test_explicit_success_reuse_does_not_repeat_effect(self):
        code = "from pathlib import Path; p=Path('counter'); p.open('a').write('once\\n')"
        argv = [sys.executable, "-c", code]
        first = self.context.command("once", argv)
        with self.assertRaises(ValueError):
            self.context.command("once", argv)
        second = self.context.command("once", argv, reuse_success=True)
        self.assertEqual(first, second)
        self.assertEqual((self.root / "counter").read_text().splitlines(), ["once"])

    def test_command_identity_change_and_evidence_drift_reject(self):
        argv = [sys.executable, "-c", "print('ok')"]
        receipt = self.context.command("fixed", argv)
        with self.assertRaises(ValueError):
            self.context.command("fixed", [sys.executable, "-c", "print('changed')"], reuse_success=True)
        Path(receipt["streams"]["stdout"]["path"]).write_text("tampered")
        with self.assertRaises(ValueError):
            self.context.command("fixed", argv, reuse_success=True)

    def test_uncertain_command_never_replays(self):
        directory = self.root / "runtime/jobs/test-job/commands/uncertain"
        request = {"job_id": "test-job", "cwd": str(self.root), "argv": [sys.executable, "-c", "pass"]}
        atomic_json(directory / "request.json", request)
        with self.assertRaisesRegex(ValueError, "uncertain"):
            self.context.command("uncertain", request["argv"], reuse_success=True)


@unittest.skipUnless(sys.platform == "linux", "Linux supervisor integration")
class TeamIntegrationTests(TempCase):
    def create(self, name, broken=False):
        project = initialize(self.root / name)
        if broken:
            settings = Path(project["project"]) / "settings.json"
            value = json.loads(settings.read_text())
            value["method"] = "broken"
            settings.write_text(json.dumps(value))
        flow = Workflow.create(project["manifest"], self.root / (name + "-run"))
        self.addCleanup(lambda: flow.kernel and flow.kernel.close())
        return flow

    def test_team_accepts_and_resume_preserves_execution_count(self):
        flow = self.create("good")
        self.assertTrue(flow.run(timeout_s=30, interval=.05)["accepted"])
        self.assertEqual(len(flow.kernel.status()), 5)
        starts = sum(e["kind"] == "job.started" for e in flow.kernel.events())
        self.assertTrue(flow.run(timeout_s=30)["accepted"])
        self.assertEqual(starts, sum(e["kind"] == "job.started" for e in flow.kernel.events()))
        context = flow.context("engineer")
        self.assertTrue(context["upstream_receipts"]["plan"]["passed"])
        self.assertFalse(flow.snapshot()["coordinator"]["alive"])

    def test_evaluator_rejects_bad_candidate_and_blocks_archive(self):
        flow = self.create("bad", broken=True)
        result = flow.run(timeout_s=30, interval=.05)
        self.assertFalse(result["accepted"])
        self.assertEqual(result["stages"]["evaluate"], "rejected")
        self.assertEqual(result["stages"]["archive"], "pending")
        self.assertEqual(len(flow.kernel.status()), 4)

    def test_controller_pause_is_persisted_and_job_resumes(self):
        path = self.root / "slow.json"
        path.write_text(json.dumps({"schema_version": 1, "stages": [
            {"id": "slow", "argv": [sys.executable, "-c", "import time; time.sleep(.4)"]}]}))
        flow = Workflow.create(path, self.root / "slow-work")
        self.addCleanup(lambda: flow.kernel and flow.kernel.close())
        self.assertEqual(flow.run(timeout_s=.01, interval=.02)["status"], "paused")
        self.assertEqual(flow.snapshot()["status"], "paused")
        self.assertEqual(flow.run(timeout_s=30, interval=.05)["status"], "completed")
        self.assertEqual(len(flow.kernel.status()), 1)

    def test_nested_tool_inherits_verified_lease(self):
        script = self.root / "nested.py"
        script.write_text("from oak_forge.worker import WorkerContext\nimport sys\n"
            "ctx=WorkerContext.from_environment()\n"
            "r=ctx.command('nested',[sys.executable,'-c',"
            "\"from oak_forge.runtime import verified_inherited_leases; assert 'board' in verified_inherited_leases(required=('board',)); print('verified')\"])\n"
            "ctx.output('result',{'returncode':r['returncode']})\n")
        manifest = self.root / "nested.json"
        manifest.write_text(json.dumps({"schema_version": 1, "resources": {"board": str(self.root / "synthetic-board.lock")},
            "stages": [{"id": "engineer", "argv": [sys.executable, str(script)], "resources": ["board"],
                        "outputs": [{"id": "result", "path": "{workspace}/result-tool.json"}]}]}))
        flow = Workflow.create(manifest, self.root / "nested-work")
        self.addCleanup(lambda: flow.kernel and flow.kernel.close())
        result = flow.run(timeout_s=30, interval=.05)
        self.assertEqual(result["status"], "completed")


if __name__ == "__main__":
    unittest.main()
