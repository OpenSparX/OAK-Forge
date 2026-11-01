import copy
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from oak_forge.acceptance import check
from oak_forge.artifacts import ArtifactStore
from oak_forge.router import Router
from oak_forge.skills import inventory, verify
from oak_forge.workflow import Workflow, validate


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.contract = {"gates": {"ppl": {"max": 1.05}, "top1": {"min": 922}, "state": {"equals": True}}}

    def test_all_gates_required(self):
        self.assertTrue(check(self.contract, {"ppl": 1.01, "top1": 1015, "state": True})["accepted"])
        self.assertFalse(check(self.contract, {"ppl": 1.01, "top1": 844, "state": True})["accepted"])

    def test_missing_measurement_rejects(self):
        self.assertFalse(check(self.contract, {"ppl": 1.01})["accepted"])

    def test_nonfinite_measurements_reject(self):
        for value in [math.nan, math.inf, -math.inf, "0.1", True]:
            self.assertFalse(check({"gates": {"x": {"max": 1.05}}}, {"x": value})["accepted"])

    def test_bool_not_integer(self):
        self.assertFalse(check({"gates": {"x": {"equals": True}}}, {"x": 1})["accepted"])

    def test_contract_errors(self):
        for contract in [{}, {"gates": {}}, {"gates": {"x": {"close_enough": 1}}}, {"gates": {"x": {"max": math.nan}}}]:
            with self.assertRaises(ValueError):
                check(contract, {"x": 1})


class TempTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        # Registered Kernel closers must run before deleting a NAS workspace;
        # NFS retains unlinked open lock files as .nfs entries.
        self.doCleanups()
        self.temp.cleanup()

    def plan(self, stages):
        path = self.root / "plan.json"
        path.write_text(json.dumps({"schema_version": 1, "stages": stages}))
        return path


class SkillTests(TempTests):
    def test_discover_pin_and_detect_drift(self):
        path = self.root / "SKILL.md"
        path.write_text('---\nname: numerical-check\ndescription: Compare exact tensor contracts.\n---\n')
        items = inventory([str(self.root)])
        self.assertEqual(items[0]["name"], "numerical-check")
        verify(items)
        path.write_text(path.read_text() + "changed")
        with self.assertRaises(ValueError):
            verify(items)

    def test_duplicate_names_rejected(self):
        for name in ["one", "two"]:
            folder = self.root / name
            folder.mkdir()
            (folder / "SKILL.md").write_text('---\nname: same\ndescription: Compare tensors.\n---\n')
        with self.assertRaises(ValueError):
            inventory([str(self.root)])

    def test_escaped_symlink_rejected(self):
        folder = self.root / "declared"
        folder.mkdir()
        outside = self.root / "outside"
        outside.write_text('---\nname: outside\ndescription: Outside root.\n---\n')
        (folder / "SKILL.md").symlink_to(outside)
        with self.assertRaises(ValueError):
            inventory([str(folder)])


class ArtifactTests(TempTests):
    def test_dedup_content_preserves_new_lineage(self):
        source = self.root / "tensor"
        source.write_bytes(b"complete tensor bytes" * 10000)
        store = ArtifactStore(self.root / "cas")
        a = store.put(source, "run-a", {"execution": "new-a"})
        b = store.put(source, "run-b", {"execution": "new-b"})
        self.assertEqual(a["object_path"], b["object_path"])
        self.assertEqual(len(list((self.root / "cas/lineage").glob("*.json"))), 2)
        self.assertTrue(store.verify(a["sha256"])["verified"])
        self.assertEqual(store.put(source, "run-a", {"execution": "new-a"}), a)
        self.assertTrue(source.exists())

    def test_lineage_conflict_rejects(self):
        source = self.root / "tensor"
        source.write_bytes(b"a")
        store = ArtifactStore(self.root / "cas")
        store.put(source, "same-id", {"execution": "a"})
        source.write_bytes(b"b")
        with self.assertRaises(ValueError):
            store.put(source, "same-id", {"execution": "b"})

    def test_corrupt_blob_rejected(self):
        source = self.root / "tensor"
        source.write_bytes(b"a")
        store = ArtifactStore(self.root / "cas")
        artifact = store.put(source, "one", {})
        Path(artifact["object_path"]).write_bytes(b"corrupted")
        with self.assertRaises(ValueError):
            store.verify(artifact["sha256"])
        with self.assertRaises(ValueError):
            store.put(source, "two", {})


class PlanTests(TempTests):
    def test_cancelled_bootstrap_writes_bound_abort_receipt(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from oak_forge.runtime.kernel import execute, RuntimeErrorCode
        identity = {"pid": 100, "starttime": 200, "boot_id": "fixture-boot"}
        directory = self.root / "jobs" / "cancel-bootstrap"
        directory.mkdir(parents=True)
        (directory / "go.json").write_text(json.dumps({"spec_sha": "frozen-sha", "child": identity}))
        row = {"status": "running", "spec_sha": "frozen-sha", "current_revision": True,
               "current_attempt": "attempt", "spec": {"attempt_id": "attempt"},
               "data": {"cancel_requested": {"message_id": "cancel"}}}
        fake = SimpleNamespace(root=self.root, status=lambda _: row)
        with patch("oak_forge.runtime.kernel.Kernel", return_value=fake), patch("oak_forge.runtime.kernel.owner", return_value=identity):
            with self.assertRaises(RuntimeErrorCode) as raised:
                execute(str(self.root), "cancel-bootstrap")
        self.assertEqual(raised.exception.code, "cancelled_before_exec")
        aborted = json.loads((directory / "exec-aborted.json").read_text())
        self.assertEqual(aborted["spec_sha"], "frozen-sha")
        self.assertEqual(aborted["child"], identity)

    def test_unconfigured_template_rejected(self):
        with self.assertRaises(ValueError):
            validate({"schema_version": 1, "template": True, "stages": [{"id": "one", "argv": ["true"]}]})

    def test_cycle_rejected(self):
        with self.assertRaises(ValueError):
            validate({"schema_version": 1, "stages": [{"id": "a", "argv": ["true"], "needs": ["b"]},
                                                         {"id": "b", "argv": ["true"], "needs": ["a"]}]})

    def test_unknown_dependency_rejected(self):
        with self.assertRaises(ValueError):
            validate({"schema_version": 1, "stages": [{"id": "a", "argv": ["true"], "needs": ["missing"]}]})

    def test_dot_identifier_rejected(self):
        from oak_forge.runtime.kernel import RuntimeErrorCode
        with self.assertRaises(RuntimeErrorCode):
            validate({"schema_version": 1, "stages": [{"id": "..", "argv": ["true"]}]})

    def test_only_evaluator_can_have_acceptance(self):
        with self.assertRaises(ValueError):
            validate({"schema_version": 1, "stages": [{"id": "a", "argv": ["true"], "role": "worker", "acceptance": {}}]})

    def test_frozen_plan_cannot_silently_change(self):
        plan = self.plan([{"id": "one", "argv": ["true"]}])
        work = self.root / "work"
        Workflow.create(plan, work)
        with self.assertRaises(ValueError):
            Workflow.create(plan, work)
        (work / "workflow.json").write_text((work / "workflow.json").read_text() + " ")
        with self.assertRaises(ValueError):
            Workflow(work)

    def test_outputs_cannot_escape(self):
        plan = self.plan([{"id": "one", "argv": ["true"], "outputs": [{"id": "out", "path": str(self.root / "outside")}]}])
        with self.assertRaises(ValueError):
            Workflow.create(plan, self.root / "work")


class RouterTests(unittest.TestCase):
    ready = [{"id": "compile", "role": "compiler", "summary": "Compile the registered graph"}]

    @staticmethod
    def response(ids):
        return {"choices": [{"message": {"content": json.dumps({"stage_ids": ids})}}],
                "usage": {"total_tokens": 20}}

    def test_valid_subset_and_fresh_context(self):
        payloads = []
        def transport(body):
            payloads.append(copy.deepcopy(body))
            return self.response(["compile"])
        router = Router("configured-model", transport=transport)
        for _ in range(2):
            selected, receipt = router.choose(self.ready, {"export": "passed"})
            self.assertEqual(selected, ["compile"])
            self.assertEqual(receipt["usage"]["total_tokens"], 20)
        self.assertEqual(len(payloads[0]["messages"]), 2)
        self.assertEqual(payloads[0], payloads[1])

    def test_unregistered_or_duplicate_stage_rejected(self):
        for choice in [["upload-secret"], ["compile", "compile"], "compile"]:
            router = Router("configured-model", transport=lambda _: self.response(choice))
            with self.assertRaises(ValueError):
                router.choose(self.ready, {})

    def test_insecure_or_credential_url_rejected(self):
        for url in ["http://example.test", "https://user:password@example.test", "https://example.test/?key=x"]:
            with self.assertRaises(ValueError):
                Router("configured-model", url)


@unittest.skipUnless(sys.platform == "linux", "real process supervisor requires Linux")
class WorkflowTests(TempTests):
    def run_flow(self, stages):
        workflow = Workflow.create(self.plan(stages), self.root / "work")
        self.addCleanup(workflow.kernel.close if workflow.kernel else lambda: workflow.kernel and workflow.kernel.close())
        return workflow, workflow.run(timeout_s=20, interval=0.05)

    def test_end_to_end_resume_no_replay(self):
        from oak_forge import demo_worker
        template = Path(demo_worker.__file__).parent / "data/demo.json"
        workflow = Workflow.create(template, self.root / "work")
        result = workflow.run(timeout_s=20, interval=0.05)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["accepted"])
        events = workflow.kernel.events()
        count = sum(e["kind"] == "job.started" for e in events)
        self.assertEqual(count, 4)
        self.assertTrue(workflow.run(timeout_s=20)["accepted"])
        self.assertEqual(sum(e["kind"] == "job.started" for e in workflow.kernel.events()), 4)
        workflow.kernel.close()

    def test_failure_blocks_descendants(self):
        workflow, result = self.run_flow([
            {"id": "bad", "argv": [sys.executable, "-c", "raise SystemExit(9)"]},
            {"id": "after", "needs": ["bad"], "argv": [sys.executable, "-c", "raise AssertionError('must not execute')"]}])
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["stages"]["after"], "pending")
        self.assertEqual(len(workflow.kernel.status()), 1)

    def test_successful_exit_is_not_acceptance(self):
        _, result = self.run_flow([{"id": "evaluate", "role": "evaluator",
            "argv": [sys.executable, "-c", "from pathlib import Path; Path('m.json').write_text('{\"top1\": 844}')"],
            "outputs": [{"id": "measurements", "path": "{workspace}/m.json"}],
            "acceptance": {"measurements": "{workspace}/m.json", "contract": {"gates": {"top1": {"min": 922}}}}}])
        self.assertFalse(result["accepted"])
        self.assertEqual(result["stages"]["evaluate"], "rejected")

    def test_output_change_stops_resume(self):
        workflow, result = self.run_flow([{"id": "one", "argv": [sys.executable, "-c", "from pathlib import Path; Path('out').write_text('new')"],
                                          "outputs": [{"id": "out", "path": "{workspace}/out"}]}])
        self.assertEqual(result["status"], "completed")
        (workflow.workspace / "out").write_text("changed")
        self.assertEqual(workflow.run(timeout_s=10)["status"], "needs_review")

    def test_secret_not_in_worker_environment(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {"OAK_FORGE_API_KEY": "fixture-secret-value"}):
            _, result = self.run_flow([{"id": "check", "argv": [sys.executable, "-c", "import os; assert 'OAK_FORGE_API_KEY' not in os.environ"]}])
        self.assertEqual(result["status"], "completed")


if __name__ == "__main__":
    unittest.main()
