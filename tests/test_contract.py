"""Configurable platform adapters and public gates, job environment and evaluator isolation."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from oak_forge import infra
from oak_forge.campaign import Campaign
from oak_forge.infra_gate import assess, verify_evidence
from oak_forge.runtime.kernel import ENV_BASE, Kernel, RuntimeErrorCode, alive, atomic_json, inherited, sha
from oak_forge.workflow import Workflow, validate

LINUX = unittest.skipUnless(sys.platform == "linux", "process execution requires Linux")

# Runs the fixture phase, then adds a project metric taken from the hypothesis parameters.
WITH_PROJECT_METRIC = """import json, runpy, sys
from pathlib import Path
phase, workspace = sys.argv[1], Path(sys.argv[2])
sys.argv = ["fixture", phase, "--workspace", str(workspace)]
runpy.run_module("oak_forge.infra_fixture", run_name="__main__")
path = workspace / ({"public_quality": "quality", "evaluate": "measurements"}[phase] + ".json")
value = json.loads(path.read_text())
value["accuracy_drop"] = json.loads((workspace / "proposal.json").read_text())["parameters"]["drop"]
path.write_text(json.dumps(value))
"""

# An evaluator with no framework access: it reads frozen files, prints its measurement and writes nothing.
PRINTING_EVALUATOR = """import hashlib, json, os, sys
task = json.loads(open(sys.argv[1]).read())
performance = json.loads(open(os.path.join(sys.argv[2], "performance.json")).read())
protocol = json.dumps(task["measurement_protocol"], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
print("evaluator diagnostics are not the measurement")
print(json.dumps({**task["target"], "numeric_pass": True, "state_exact": True, "accelerator_coverage": False,
                  "latency_ms": performance["latency_ms"], "memory_bytes": performance["memory_bytes"],
                  "measurement_source": task["scope"], "protocol_sha256": hashlib.sha256(protocol.encode()).hexdigest(),
                  "saw_undeclared": "OAK_PRIVATE_TOKEN" in os.environ, "saw_declared": os.environ.get("OAK_DECLARED")}))
"""


class TempCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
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
            print("Contract test workspace retained: " + str(self.root), file=sys.stderr)
            return
        self.temp.cleanup()

    def task(self):
        return json.loads((self.project / "task.json").read_text())

    def edit(self, name, mutate):
        path = self.project / name
        value = json.loads(path.read_text())
        mutate(value)
        atomic_json(path, value)

    def tool(self, phases, source, argv, **options):
        (self.project / "project_tool.py").write_text(source)
        self.edit("tools.json", lambda t: t.update({phase: {
            "argv": ["{python}", "{project}/project_tool.py"] + [a.replace("{phase}", phase) for a in argv],
            "inputs": [{"path": "project_tool.py"}], **options} for phase in phases}))


def device_task(task):
    """The fixture task re-declared for a project-registered hardware backend."""
    task = json.loads(json.dumps(task))
    task["adapters"] = {"tflite-gpu": {"identity": ["backend", "soc_model", "sdk_version", "delegate"],
                                       "equal": {"runtime_version": "sdk_version"}, "allowed": {"delegate": ["gpu"]}}}
    task["target"] = {"backend": "tflite-gpu", "soc_model": "SM8650", "sdk_version": "2.16", "delegate": "gpu"}
    task["scope"] = "target_device"
    task["acceptance"]["gates"]["accelerator_coverage"] = {"equals": True}
    task["assets"] = [{"kind": kind, "path": kind + ".json"} for kind in ("workload", "reference", "io_contract")]
    return task


def project_gates(task):
    """Tolerances and a throughput target frozen in the contract instead of a Worker's boolean."""
    task = json.loads(json.dumps(task))
    gates = task["acceptance"]["gates"]
    del gates["numeric_pass"], gates["state_exact"]
    gates.update(accuracy_drop={"max": 0.05}, kv_mismatch_rate={"max": 0.0}, tokens_per_second={"min": 5})
    task["acceptance"]["public"] = {
        "public_quality": {"accuracy_drop": {"category": "E_NUMERICAL", "rule": {"max": 0.02}},
                           "kv_mismatch_rate": {"category": "E_STATE"}},
        "public_performance": {"tokens_per_second": {"category": "E_PERFORMANCE"},
                               "latency_ms": {"category": "E_PERFORMANCE"}}}
    return task


class AdapterTests(TempCase):
    def test_project_adapter_is_validated_and_drives_the_inventory_gate(self):
        task = device_task(self.task())
        self.assertEqual(infra.validate_task(task), [])
        seen = {**task["target"], "runtime_version": "2.16", "measurement_source": "target_device",
                "protocol_sha256": sha(task["measurement_protocol"])}
        self.assertTrue(assess(task, "inventory", seen)["passed"])
        wrong = assess(task, "inventory", {**seen, "delegate": "cpu", "runtime_version": "2.15"})
        self.assertEqual((wrong["category"], wrong["mismatches"]), ("E_PLATFORM", ["delegate", "runtime_version"]))

    def test_unregistered_or_unsafe_adapters_fail_closed(self):
        task = device_task(self.task())
        def issues(change):
            return " | ".join(infra.validate_task(change(json.loads(json.dumps(task)))))
        self.assertIn("unregistered platform backend", issues(lambda t: t.pop("adapters") and t))
        self.assertIn("supports target.delegate", issues(lambda t: t["target"].update(delegate="npu") or t))
        self.assertIn("configure target.delegate", issues(lambda t: t["target"].pop("delegate") and t))
        self.assertIn("requires measurement scope target_device", issues(lambda t: t.update(scope="cpu_protocol_fixture") or t))
        self.assertIn("accelerator coverage", issues(
            lambda t: t["acceptance"]["gates"].update(accelerator_coverage={"equals": False}) or t))
        self.assertIn("cannot be redefined", issues(lambda t: t["adapters"].update({"cpu-fixture": {"identity": []}}) or t))
        self.assertIn("adapter needs identity", issues(lambda t: t["adapters"]["tflite-gpu"].update(identity=["backend"]) or t))
        self.assertIn("adapter needs identity", issues(lambda t: t["adapters"]["tflite-gpu"].update(scope="cpu_protocol_fixture") or t))

    def test_a_cpu_measurement_keeps_evidence_verification(self):
        """Honest "no accelerator" without also switching evidence verification off.

        cpu-fixture means synthetic numbers and skips evidence; a project adapter always
        means real hardware. A real measurement taken on a CPU host was neither, so the only
        way to declare it truthfully also silenced the evidence check.
        """
        task = self.task()
        task["target"] = {"backend": "cpu-measured", "soc_model": "x86_64", "sdk_version": "numpy-2.3.3"}
        task["scope"] = "cpu_measured"
        task["acceptance"]["gates"]["accelerator_coverage"] = {"equals": False}
        self.assertTrue(any("manifests required" in issue for issue in infra.validate_task(task)))
        task["assets"] = [{"kind": kind, "path": kind + ".json"} for kind in ("workload", "reference", "io_contract")]
        self.assertEqual(infra.validate_task(task), [])
        metrics = {"measurement_source": "cpu_measured", "protocol_sha256": sha(task["measurement_protocol"])}
        self.assertTrue(assess(task, "inventory", {**metrics, **task["target"]})["passed"])
        with self.assertRaises(ValueError):
            verify_evidence(task, metrics, self.root)
        verify_evidence({**task, "scope": "cpu_protocol_fixture"}, metrics, self.root)  # only the fixture skips it
        evidence = self.root / "measured.json"
        evidence.write_text("{}")
        verify_evidence(task, {**metrics, "evidence": [{"path": str(evidence)}]}, self.root)
        with self.assertRaises(ValueError):
            verify_evidence(task, {**metrics, "evidence": [{"path": str(evidence), "sha256": "0" * 64}]}, self.root)

    def test_builtin_adapters_keep_their_contract(self):
        task = self.task()
        self.assertEqual(infra.validate_task(task), [])
        qairt = {**task, "scope": "target_device",
                 "target": {"backend": "qairt-htp", "htp_arch": "V68", "soc_model": "x", "sdk_version": "1"}}
        self.assertTrue(any("supports target.htp_arch" in issue for issue in infra.validate_task(qairt)))
        qairt["target"]["htp_arch"] = "V81"
        seen = {**qairt["target"], "backend_version": "2", "measurement_source": "target_device",
                "protocol_sha256": sha(task["measurement_protocol"])}
        self.assertEqual(assess(qairt, "inventory", seen)["mismatches"], ["backend_version"])


class ProjectConfigTests(TempCase):
    def test_a_missing_skill_root_is_a_configuration_issue(self):
        """plan exists to list what is wrong before anything runs, so a misconfigured Skill
        root belongs in its issue list rather than as a traceback out of plan."""
        self.edit("project.json", lambda p: p.update(skill_roots=["skills", "absent"]))
        value = infra.load_project(self.project)
        self.assertIn("missing skill_roots entry: absent", value["issues"])
        self.assertTrue(value["selection"]["selected"])  # the roots that do exist still load
        self.edit("project.json", lambda p: p.update(skill_roots=["absent"]))
        self.assertIn("no applicable domain Skills selected", infra.load_project(self.project)["issues"])
        self.edit("project.json", lambda p: p.update(skill_roots=["skills"]))
        sorted((self.project / "skills").rglob("oak-skill.json"))[0].write_text("{}")  # root present, catalog broken
        self.assertTrue(any("Skill catalog unreadable" in issue for issue in infra.load_project(self.project)["issues"]))


class PublicGateTests(TempCase):
    def measured(self, task, **values):
        return {"measurement_source": task["scope"], "protocol_sha256": sha(task["measurement_protocol"]), **values}

    def test_project_metrics_thresholds_and_categories(self):
        task = project_gates(self.task())
        self.assertEqual(infra.validate_task(task), [])
        quality = lambda **v: assess(task, "public_quality", self.measured(task, **v))
        self.assertTrue(quality(accuracy_drop=-0.01, kv_mismatch_rate=0)["passed"])  # a signed delta is a valid number
        drop = quality(accuracy_drop=0.03, kv_mismatch_rate=0.5)  # the stricter public threshold, first gate wins
        self.assertEqual((drop["category"], drop["failed_gates"]), ("E_NUMERICAL", ["accuracy_drop", "kv_mismatch_rate"]))
        self.assertEqual(quality(accuracy_drop=0.01, kv_mismatch_rate=0.5)["category"], "E_STATE")
        self.assertEqual(quality(accuracy_drop=0.01)["category"], "E_MEASUREMENT")
        self.assertEqual(quality(accuracy_drop=True, kv_mismatch_rate=0)["category"], "E_MEASUREMENT")
        slow = assess(task, "public_performance", self.measured(task, tokens_per_second=3, latency_ms=1))
        self.assertEqual(slow["category"], "E_PERFORMANCE")
        final = {"accuracy_drop": 0.03, "kv_mismatch_rate": 0, "tokens_per_second": 9, "latency_ms": 1,
                 "memory_bytes": 1, "accelerator_coverage": False}
        self.assertTrue(assess(task, "evaluate", self.measured(task, **final))["passed"])  # final keeps its own 0.05
        self.assertEqual(assess(task, "evaluate", self.measured(task, **{**final, "accuracy_drop": 0.06}))["category"],
                         "E_FINAL_ACCEPTANCE")
        final.pop("tokens_per_second")
        self.assertEqual(assess(task, "evaluate", self.measured(task, **final))["category"], "E_MEASUREMENT")

    def test_public_gate_declarations_fail_closed(self):
        task = project_gates(self.task())
        def issues(change):
            value = json.loads(json.dumps(task))
            change(value["acceptance"])
            return infra.validate_task(value)
        public = lambda a: a["public"]
        self.assertTrue(issues(lambda a: public(a)["public_quality"].update(unknown={"category": "E_STATE"})))
        self.assertTrue(issues(lambda a: public(a)["public_quality"]["accuracy_drop"].update(category="E_PERFORMANCE")))
        self.assertTrue(issues(lambda a: public(a)["public_quality"].pop("kv_mismatch_rate")))  # no state gate left
        self.assertTrue(issues(lambda a: public(a)["public_performance"].update(accuracy_drop={"category": "E_PERFORMANCE"})))
        self.assertTrue(issues(lambda a: public(a)["public_quality"].update(accelerator_coverage={"category": "E_STATE"})))
        self.assertTrue(issues(lambda a: public(a)["public_quality"]["accuracy_drop"].update(rule={"max": "small"})))
        self.assertTrue(issues(lambda a: a.pop("public")))  # the built-in gates are required again
        self.assertEqual(issues(lambda a: None), [])

    def test_objective_may_use_a_project_performance_metric(self):
        task = project_gates(self.task())
        budget = {"budget": {**task["budget"], "holdout_uses": 2}}
        self.assertEqual(infra.validate_task({**task, **budget, "objective": {"metric": "tokens_per_second", "direction": "max"}}), [])
        self.assertTrue(infra.validate_task({**task, **budget, "objective": {"metric": "memory_bytes", "direction": "min"}}))

    @LINUX
    def test_project_public_gate_drives_replanning_and_tool_timeouts_apply(self):
        self.tool(["public_quality", "evaluate"], WITH_PROJECT_METRIC, ["{phase}", "{workspace}"])
        self.edit("tools.json", lambda t: t["compile"].update(timeout_s=45))

        def configure(task):
            task["acceptance"]["gates"]["accuracy_drop"] = {"max": 0.05}
            task["acceptance"]["public"] = {
                "public_quality": {"numeric_pass": {"category": "E_NUMERICAL"}, "state_exact": {"category": "E_STATE"},
                                   "accuracy_drop": {"category": "E_NUMERICAL", "rule": {"max": 0.02}}},
                "public_performance": {"latency_ms": {"category": "E_PERFORMANCE"},
                                       "memory_bytes": {"category": "E_PERFORMANCE"}}}
        self.edit("task.json", configure)
        self.edit("hypotheses.json", lambda p: (
            p[0]["parameters"].update(method="correct", drop=0.03),
            p[1].update(id="tighter", on_failure=["E_NUMERICAL"], parameters={"method": "correct", "drop": 0.01})))
        campaign = Campaign.create(self.project, self.root / "campaign")
        result = campaign.run(timeout_s=180)
        self.assertEqual(result["accepted_candidate"], "tighter", result)
        baseline = json.loads((campaign.root / "candidates/baseline/outcome.json").read_text())
        self.assertEqual(baseline["category"], "E_NUMERICAL")
        self.assertEqual(json.loads(Path(baseline["public_feedback"]["path"]).read_text())["failed_gates"], ["accuracy_drop"])
        stages = {stage["id"]: stage for stage in
                  json.loads((campaign.root / "candidates/tighter/workflow.json").read_text())["stages"]}
        self.assertEqual((stages["compile"]["timeout_s"], stages["deploy"]["timeout_s"]), (45, 600))
        self.edit("tools.json", lambda t: t["compile"].update(timeout_s=0))
        self.assertIn("tool timeout_s must be a positive number of seconds: compile",
                      infra.planning_report(self.project)["configuration_issues"])


class EnvironmentTests(TempCase):
    def test_allowlist_patterns_and_secrets(self):
        self.assertTrue(inherited("PATH", list(ENV_BASE)))
        self.assertTrue(inherited("LC_CTYPE", list(ENV_BASE)))
        self.assertFalse(inherited("AWS_SECRET_ACCESS_KEY", list(ENV_BASE)))
        self.assertTrue(inherited("AWS_SECRET_ACCESS_KEY", ["*"]))
        self.assertTrue(inherited("AWS_SECRET_ACCESS_KEY", None))  # a raw kernel job without env_inherit is unchanged
        for patterns in (None, ["*"], ["OAK_FORGE_API_KEY", "NPU_RUNTIME_ROOT"]):
            self.assertFalse(inherited("OAK_FORGE_API_KEY", patterns))
            self.assertFalse(inherited("NPU_RUNTIME_ROOT", patterns))

    def test_passthrough_declarations_are_validated(self):
        stage = {"id": "one", "argv": ["true"]}
        validate({"schema_version": 1, "env_passthrough": ["QNN_SDK_ROOT"], "stages": [{**stage, "env_passthrough": ["A*"]}]})
        for plan in [{"env_passthrough": "PATH", "stages": [stage]}, {"stages": [{**stage, "env_passthrough": ["A=b"]}]},
                     {"stages": [{**stage, "stdout_output": "missing"}]}]:
            with self.assertRaises(ValueError):
                validate({"schema_version": 1, **plan})
        self.edit("project.json", lambda p: p.update(env_passthrough=[""]))
        self.edit("tools.json", lambda t: t["deploy"].update(env_passthrough="ANDROID_SERIAL", capture="file"))
        issues = infra.planning_report(self.project)["configuration_issues"]
        for expected in ("env_passthrough must list environment variable names: project.json",
                         "env_passthrough must list environment variable names: deploy", "tool capture may only be stdout: deploy"):
            self.assertIn(expected, issues)

    @LINUX
    def test_jobs_inherit_only_declared_variables(self):
        check = ("import os; e = os.environ; "
                 "assert 'OAK_PRIVATE_TOKEN' not in e and e['OAK_PLAN'] == 'p' and 'PATH' in e and 'TMPDIR' in e; "
                 "assert ('OAK_STAGE' in e) == {}")
        path = self.root / "plan.json"
        path.write_text(json.dumps({"schema_version": 1, "env_passthrough": ["OAK_PLAN"], "stages": [
            {"id": "declared", "env_passthrough": ["OAK_ST*"], "argv": [sys.executable, "-c", check.format(True)]},
            {"id": "other", "argv": [sys.executable, "-c", check.format(False)]}]}))
        workflow = Workflow.create(path, self.root / "work")
        self.addCleanup(lambda: workflow.kernel and workflow.kernel.close())
        with patch.dict(os.environ, {"OAK_PRIVATE_TOKEN": "x", "OAK_PLAN": "p", "OAK_STAGE": "s"}):
            result = workflow.run(timeout_s=60, interval=.05)
        self.assertEqual(result["stages"], {"declared": "passed", "other": "passed"}, result)
        with self.assertRaises(RuntimeErrorCode):
            workflow.kernel.normalize({"job_id": "j", "task_id": "t", "argv": ["true"], "cwd": "/", "env_inherit": ["A=b"]})


@LINUX
class IsolationTests(TempCase):
    def test_stdout_capture_publishes_the_last_json_line(self):
        path = self.root / "plan.json"
        tool = lambda text: [sys.executable, "-c", "print('log line'); print(%r)" % text]
        stage = lambda name, text: {"id": name, "argv": tool(text), "stdout_output": "result",
                                    "outputs": [{"id": "result", "path": "{workspace}/" + name + ".json"}]}
        path.write_text(json.dumps({"schema_version": 1, "max_parallel": 2, "stages": [
            stage("good", '{"score": 7}'), stage("bad", "not json")]}))
        workflow = Workflow.create(path, self.root / "work")
        self.addCleanup(lambda: workflow.kernel and workflow.kernel.close())
        result = workflow.run(timeout_s=60, interval=.05)
        self.assertEqual(result["stages"], {"good": "passed", "bad": "invalid_output"}, result)
        self.assertEqual(json.loads((workflow.workspace / "good.json").read_text()), {"score": 7})
        self.assertFalse((workflow.workspace / "bad.json").exists())

    def test_evaluator_without_workspace_access_and_scoped_inputs(self):
        self.edit("hypotheses.json", lambda p: p[0]["parameters"].update(method="correct"))
        self.edit("project.json", lambda p: p.update(env_passthrough=["OAK_DECLARED"]))
        self.tool(["evaluate"], PRINTING_EVALUATOR, ["{task}", "{workspace}"], capture="stdout")
        campaign = Campaign.create(self.project, self.root / "campaign")
        with patch.dict(os.environ, {"OAK_PRIVATE_TOKEN": "x", "OAK_DECLARED": "yes"}):
            result = campaign.run(timeout_s=180)
        self.assertTrue(result["accepted"], result)
        folder = campaign.root / "candidates/baseline"
        measured = json.loads((folder / "measurements.json").read_text())  # written by the coordinator
        self.assertEqual((measured["saw_undeclared"], measured["saw_declared"]), (False, "yes"))
        stages = {stage["id"]: stage for stage in json.loads((folder / "workflow.json").read_text())["stages"]}
        evaluator = str((self.project / "project_tool.py").resolve())
        self.assertIn(evaluator, {item["path"] for item in stages["evaluate"]["inputs"]})
        for name in ("implement", "public_quality", "public_quality_gate"):  # development stages are not handed it
            self.assertNotIn(evaluator, {item["path"] for item in stages[name]["inputs"]})
        self.assertNotIn(evaluator, json.dumps(Workflow(folder).context("implement")))


if __name__ == "__main__":
    unittest.main()
