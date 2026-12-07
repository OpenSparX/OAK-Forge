"""v0.5.0: the P0 changes drawn from two business-side reviews of v0.4.0 (8B and 27B QAT deliveries).

- E_NO_OP: produced bytes that already have a verdict are not measured again (artifact_gate).
- infra hotfix: producer tool files may be re-pinned with a reason; what judges candidates may not.
- cuda-gpu: a built-in adapter, `oak-forge probe --cuda`, and external lease hooks in the job runtime.
- The framework's own source passes its own coding-discipline review.
"""
import json
import os
from pathlib import Path
import stat
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent))
from test_recovery import LINUX, CampaignCase, TempCase  # noqa: E402

from oak_forge import discipline, infra, noop, platform  # noqa: E402
from oak_forge.infra_gate import assess, final_verdict  # noqa: E402
from oak_forge.runtime.kernel import Kernel, RuntimeErrorCode, checked_hooks, digest, sha  # noqa: E402

SRC = Path(__file__).resolve().parents[1] / "src" / "oak_forge"

# A compile tool that writes a model file from the proposal's parameters, then the fixture's build record.
COMPILE = """import json, runpy, sys
from pathlib import Path
workspace = Path(sys.argv[1])
proposal = json.loads((workspace / "proposal.json").read_text())
(workspace / "model.bin").write_text(proposal["parameters"].get("weights", "w0"))
sys.argv = ["fixture", "compile", "--workspace", str(workspace)]
runpy.run_module("oak_forge.infra_fixture", run_name="__main__")
"""


class ModelCase(CampaignCase):
    def compile_writes_a_model(self):
        self.tool("compile", COMPILE)
        self.edit("tools.json", lambda t: t["compile"].update(outputs=[{"id": "model", "path": "{workspace}/model.bin"}]))

    def plan_for(self, campaign, index=0, frozen=None):
        folder = self.root / ("plan-%d" % index)
        folder.mkdir(exist_ok=True)
        proposal = campaign.proposals()[index]
        (folder / "proposal.json").write_text(json.dumps(proposal))
        return infra.candidate_plan(frozen or campaign.frozen, proposal, folder, campaign.root), proposal, folder


class NoOpPlanTests(ModelCase):
    def test_the_check_sits_before_the_first_measurement_and_not_in_explorations(self):
        self.compile_writes_a_model()
        campaign = self.campaign()
        plan, proposal, folder = self.plan_for(campaign)
        ids = [stage["id"] for stage in plan["stages"]]
        at = ids.index(infra.NO_OP_GATE)
        self.assertEqual(ids[at - 1:at + 2], ["deploy", infra.NO_OP_GATE, "public_quality"])
        self.assertEqual(plan["stages"][at]["argv"][-2:], ["--artifact", "model.bin"])
        self.assertEqual(plan["stages"][at + 1]["needs"], [infra.NO_OP_GATE])
        self.assertEqual(plan["infra"]["no_op_check"], {"state": "on", "artifacts": ["model.bin"]})
        explored = infra.explore_plan(campaign.frozen, proposal, folder, campaign.root)
        self.assertNotIn(infra.NO_OP_GATE, [stage["id"] for stage in explored["stages"]])

    def test_what_the_task_may_say_about_it(self):
        self.compile_writes_a_model()
        task, tools = (json.loads((self.project / name).read_text()) for name in ("task.json", "tools.json"))
        phases = infra.candidate_phases(task)
        self.assertEqual(infra.judged_artifacts(task, tools, phases), ["model.bin"])
        self.assertEqual(infra.judged_artifacts({**task, "no_op": False}, tools, phases), [])
        self.assertEqual(infra.judged_artifacts(task, {}, phases), [])  # nothing declared, nothing compared
        self.assertEqual(infra.no_op_issues({**task, "no_op": {"artifacts": ["model.bin"]}}, tools), [])
        self.assertIn("other.bin", infra.no_op_issues({**task, "no_op": {"artifacts": ["other.bin"]}}, tools)[0])
        self.assertTrue(infra.no_op_issues({**task, "no_op": "yes"}, tools))
        self.edit("task.json", lambda t: t.update(no_op={"artifacts": ["missing.bin"]}))
        self.assertTrue(any("no_op names files" in issue for issue in infra.load_project(self.project)["issues"]))

    def test_compare_uses_the_bytes_and_the_judged_candidates_receipts(self):
        root = self.root / "camp"

        def candidate(name, content, outcome):
            folder = root / "candidates" / name
            (folder / "receipts").mkdir(parents=True)
            (folder / "model.bin").write_text(content)
            (folder / "receipts" / "compile.json").write_text(json.dumps(
                {"outputs": [{"path": str(folder / "model.bin"), "sha256": digest(folder / "model.bin")}]}))
            if outcome is not None:
                (folder / "outcome.json").write_text(json.dumps({"candidate_id": name, **outcome}))
            return folder
        candidate("a", "same", {"sequence": 1})
        candidate("b", "other", {"sequence": 2})
        candidate("dropped", "dropped", {"sequence": 3, "resolution": {"action": "abandoned"}})
        mine = candidate("c", "same", None)
        found = noop.compare(root, "c", mine, ["model.bin"])
        self.assertEqual((found["same_as"], found["compared"]), ("a", ["a"]))
        (mine / "model.bin").write_text("dropped")             # equal only to an abandoned candidate: not judged
        self.assertIsNone(noop.compare(root, "c", mine, ["model.bin"])["same_as"])
        missing = noop.compare(root, "c", mine, ["model.bin", "absent.bin"])
        self.assertEqual((missing["same_as"], missing["missing"]), (None, ["absent.bin"]))


@LINUX
class NoOpRunTests(ModelCase):
    def test_identical_bytes_are_closed_without_a_measurement_or_a_held_out_read(self):
        """The repair changes the arithmetic but writes the same model file as the wrong baseline: it is closed
        as E_NO_OP before anything is measured, and the baseline's public failure still triggers the next repair."""
        self.compile_writes_a_model()
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=2))
        self.edit("hypotheses.json", lambda p: (
            p[0]["parameters"].update(weights="same"), p[1]["parameters"].update(weights="same"),
            p.append({"id": "repair-weights", "hypothesis": "Restore the arithmetic and write new weights",
                      "technique": "restore_equivalence", "parameters": {"method": "correct", "weights": "new"},
                      "on_failure": ["E_NUMERICAL", "E_STATE"]})))
        campaign = self.campaign()
        result = campaign.run(timeout_s=240)
        self.assertEqual(result["accepted_candidate"], "repair-weights", result)
        repair = self.outcome(campaign, "repair-numerics")
        self.assertEqual((repair["accepted"], repair["category"], repair["same_as"]), (False, infra.NO_OP, "baseline"))
        self.assertFalse((campaign.root / "candidates/repair-numerics/quality.json").exists())  # never measured
        self.assertEqual(campaign.budget()["holdout_used"], 1)
        ledger = [json.loads(path.read_text())["candidate_id"]
                  for path in (self.project / ".oak-forge/holdout-ledger").glob("*.json")]
        self.assertEqual(ledger, ["repair-weights"])


class HotfixTests(ModelCase):
    def setUp(self):
        super().setUp()
        self.tool("compile", COMPILE)  # compile_tool.py is an input of the compile tool only

    def test_only_producer_tool_files_can_be_hotfixed(self):
        campaign = self.campaign()
        tool = str((self.project / "compile_tool.py").resolve())
        self.assertEqual(campaign._hotfixable("compile"), [tool])
        with self.assertRaisesRegex(ValueError, "producer phase"):
            campaign.hotfix("evaluate", reason="x")
        with self.assertRaisesRegex(ValueError, "declares no input files"):
            campaign.hotfix("implement", reason="x")
        with self.assertRaisesRegex(ValueError, "nothing to hotfix"):
            campaign.hotfix("compile", reason="x")
        with self.assertRaisesRegex(ValueError, "reason required"):
            campaign.hotfix("compile", reason=" ")

    def test_a_file_the_judging_side_also_reads_is_refused(self):
        self.edit("tools.json", lambda t: t["evaluate"].update(inputs=[{"path": "compile_tool.py"}]))
        campaign = self.campaign()
        with self.assertRaisesRegex(ValueError, "pinned for more than the producer tools"):
            campaign._hotfixable("compile")

    def test_a_hotfix_re_pins_the_file_and_new_plans_pin_the_fixed_bytes(self):
        campaign = self.campaign()
        tool = self.project / "compile_tool.py"
        tool.write_text(COMPILE + "\n# fixed after the freeze\n")
        with self.assertRaisesRegex(ValueError, "infra hotfix --campaign .* --stage compile"):
            campaign.verify()
        self.assertIn("infra hotfix", campaign.resume()["next"]["commands"][0])
        result = campaign.hotfix("compile", reason="the export wrote its record before the model", actor="agent")
        self.assertEqual((result["hotfix"], result["stage"], result["files"][0]["to"]), (1, "compile", digest(tool)))
        self.assertEqual(campaign.drift(), [])
        plan, _, _ = self.plan_for(campaign, frozen=campaign._effective())
        pinned = {item["path"]: item["sha256"] for stage in plan["stages"] for item in stage.get("inputs", [])}
        self.assertEqual(pinned[str(tool.resolve())], digest(tool))
        audit = json.loads((campaign.root / "audit.json").read_text())["events"]
        self.assertEqual((audit[-1]["action"], audit[-1]["actor"]), ("hotfix", "agent"))
        # The record is checked again on every read: re-pointing it at another file is drift, not a hotfix.
        record = json.loads((campaign.root / "hotfixes.json").read_text())
        record["hotfixes"][0]["files"][0]["path"] = str((self.project / "task.json").resolve())
        (campaign.root / "hotfixes.json").write_text(json.dumps(record))
        (campaign.root / "hotfixes-freeze.json").write_text(json.dumps({"sha256": digest(campaign.root / "hotfixes.json")}))
        self.assertIn("hotfix record drift; hotfixes are recorded with infra hotfix", campaign.drift())

    def test_other_drift_blocks_a_hotfix(self):
        campaign = self.campaign()
        (self.project / "compile_tool.py").write_text(COMPILE + "\n# fixed\n")
        skill = self.project / "skills/operator-engineering/SKILL.md"
        skill.write_text(skill.read_text() + "\nedited\n")
        with self.assertRaisesRegex(ValueError, "other frozen inputs changed too"):
            campaign.hotfix("compile", reason="x")


@LINUX
class HotfixRunTests(ModelCase):
    def test_a_broken_export_is_fixed_and_its_candidate_runs_again(self):
        self.tool("compile", "raise SystemExit('export bug: wrote nothing')\n")
        self.correct_baseline()
        campaign = self.campaign()
        stopped = campaign.run(timeout_s=180)
        self.assertEqual((stopped["status"], stopped["failure_class"], stopped["active_candidate"]),
                         ("needs_review", "infrastructure", "baseline"), stopped)
        (self.project / "compile_tool.py").write_text(COMPILE)
        with self.assertRaisesRegex(ValueError, "--rerun"):
            campaign.hotfix("compile", reason="the export crashed before writing anything")
        result = campaign.hotfix("compile", reason="the export crashed before writing anything", rerun=True, actor="agent")
        self.assertEqual((result["abandoned"], result["registered"]), ("baseline", "baseline-hf1"))
        self.assertEqual(self.outcome(campaign, "baseline")["resolution"]["action"], "abandoned")
        done = campaign.run(timeout_s=180)
        self.assertEqual(done["accepted_candidate"], "baseline-hf1", done)
        self.assertEqual(self.outcome(campaign, "baseline-hf1")["hotfixes"][0]["phase"], "compile")
        record = campaign.deliver(self.root / "DELIVERY.json", {"build": "build.json"}, actor="agent")
        self.assertEqual((record["oak_forge"]["hotfixes"][0]["n"], record["oak_forge"]["hotfixes"][0]["actor"]), (1, "agent"))


FAKE_SMI = """#!/usr/bin/env python3
import sys
args = " ".join(sys.argv[1:])
if "--query-gpu" in args:
    print("0, GPU-aaaa, NVIDIA H20, 550.54.15, 9.0, 97871, 1200, 96671")
    print("1, GPU-bbbb, NVIDIA H20, 550.54.15, 9.0, 97871, 0, 97871")
elif "--query-compute-apps" in args:
    print("GPU-aaaa, 4242, 1180")
else:
    print("| NVIDIA-SMI 550.54.15     Driver Version: 550.54.15     CUDA Version: 12.4 |")
"""
CUDA_TARGET = {"backend": "cuda-gpu", "soc_model": "NVIDIA H20", "sdk_version": "12.4", "compute_capability": "9.0"}
PROTOCOL = {"latency_scope": "x", "memory_scope": "x", "workload_identity": "x"}


class CudaAdapterTests(TempCase):
    def setUp(self):
        super().setUp()
        self.smi = self.root / "nvidia-smi"
        self.smi.write_text(FAKE_SMI)
        self.smi.chmod(self.smi.stat().st_mode | stat.S_IXUSR)
        self.task = {"scope": "target_device", "measurement_protocol": PROTOCOL, "target": dict(CUDA_TARGET),
                     "acceptance": {"gates": {"numeric_pass": {"equals": True}, "accelerator_coverage": {"equals": True}}}}
        self.task_path = self.root / "task.json"
        self.task_path.write_text(json.dumps(self.task))
        self.addCleanup(os.environ.pop, "CUDA_VISIBLE_DEVICES", None)

    def probe(self, gpu=None, name="inventory.json"):
        return platform.cuda(self.root / name, gpu, self.task_path, str(self.smi))

    def test_the_probe_reports_identity_memory_and_other_processes(self):
        clean = self.probe("1")
        self.assertEqual({key: clean[key] for key in CUDA_TARGET}, CUDA_TARGET)
        self.assertEqual((clean["gpu_uuid"], clean["driver_version"], clean["memory_free_mib"], clean["foreign_processes"]),
                         ("GPU-bbbb", "550.54.15", 97871, []))
        self.assertEqual((clean["measurement_source"], clean["protocol_sha256"]), ("target_device", sha(PROTOCOL)))
        evidence = json.loads(Path(clean["evidence"][0]["path"]).read_text())
        self.assertEqual(len(evidence["commands"]), 3)
        busy = self.probe("GPU-aaaa", "busy.json")
        self.assertEqual(busy["foreign_processes"], [{"pid": 4242, "used_memory_mib": 1180}])
        with self.assertRaisesRegex(ValueError, "2 GPUs are visible"):
            self.probe()
        os.environ["CUDA_VISIBLE_DEVICES"] = "GPU-bbbb,GPU-aaaa"
        self.assertEqual(self.probe()["gpu_index"], 1)
        with self.assertRaisesRegex(ValueError, "no GPU with index or UUID 7"):
            self.probe("7")

    def test_the_inventory_gate_checks_identity_and_a_clean_device(self):
        self.assertTrue(assess(self.task, "inventory", self.probe("1"))["passed"])
        busy = assess(self.task, "inventory", self.probe("0", "busy.json"))
        self.assertEqual((busy["category"], busy["mismatches"]), ("E_PLATFORM", ["foreign_processes"]))
        self.assertEqual(busy["unclean"]["foreign_processes"][0]["pid"], 4242)
        pinned = {**self.task, "target": {**CUDA_TARGET, "gpu_uuid": "GPU-aaaa"}}
        self.assertEqual(assess(pinned, "inventory", self.probe("1"))["mismatches"], ["gpu_uuid"])
        other = {**self.task, "target": {**CUDA_TARGET, "compute_capability": "8.0"}}
        self.assertEqual(assess(other, "inventory", self.probe("1"))["mismatches"], ["compute_capability"])

    def test_a_target_that_fixes_tf32_needs_the_evaluation_to_report_it(self):
        task = {**self.task, "target": {**CUDA_TARGET, "allow_tf32": False}}
        reported = {**CUDA_TARGET, "measurement_source": "target_device", "protocol_sha256": sha(PROTOCOL),
                    "numeric_pass": True, "accelerator_coverage": True}
        self.assertEqual(final_verdict(task, {**reported, "allow_tf32": False})["passed"], True)
        verdict = final_verdict(task, {**reported, "allow_tf32": True})
        self.assertEqual(verdict["category"], "E_MEASUREMENT")
        self.assertIn("allow_tf32", verdict["reason"])
        self.assertTrue(final_verdict(self.task, reported)["passed"])  # not named by the target: not required

    def test_a_cuda_task_must_name_the_compute_capability(self):
        project = self.root / "project"
        infra.create_project(project)
        task = json.loads((project / "task.json").read_text())
        task["target"] = {**CUDA_TARGET}
        task["acceptance"]["gates"]["accelerator_coverage"] = {"equals": True}
        self.assertFalse([issue for issue in infra.validate_task(task) if "target." in issue or "adapter" in issue])
        task["target"].pop("compute_capability")
        self.assertIn("configure target.compute_capability", infra.validate_task(task))


class LeaseHookConfigTests(TempCase):
    def test_hooks_are_validated(self):
        ok = {"gpu": {"acquire": ["a"], "release": ["r"], "renew": ["n"], "renew_every_s": 30, "timeout_s": 10}}
        self.assertEqual(checked_hooks(ok, {"gpu": "/x"}), ok)
        for bad in ({"gpu": {"acquire": ["a"]}}, {"gpu": {"acquire": ["a"], "release": ["r"], "renew": ["n"]}},
                    {"gpu": {"acquire": ["a"], "release": ["r"], "timeout_s": 0}}, {"gpu": {"acquire": [], "release": ["r"]}},
                    {"gpu": {"acquire": ["a"], "release": ["r"], "extra": 1}}):
            with self.assertRaises(RuntimeErrorCode, msg=bad):
                checked_hooks(bad, {"gpu": "/x"})
        with self.assertRaisesRegex(RuntimeErrorCode, "unconfigured resource"):
            checked_hooks(ok, {"board": "/x"})


HOOK = """import json, os, sys
log, action = sys.argv[1], sys.argv[2]
if action == "acquire":
    counter = sys.argv[3]
    n = int(open(counter).read()) if os.path.exists(counter) else 0
    open(counter, "w").write(str(n + 1))
    with open(log, "a") as out:
        out.write("acquire %d\\n" % n)
    if n == 0:
        sys.exit(75)
    if sys.argv[4] == "fail":
        sys.exit(2)
    print(json.dumps({"lease_id": "L-%d" % n, "env": {"OAK_TEST_GPU": "GPU-bbbb"}}))
else:
    with open(log, "a") as out:
        out.write("%s %s\\n" % (action, os.environ["OAK_LEASE_ID"]))
"""


@LINUX
class LeaseHookRunTests(TempCase):
    def kernel(self, mode="ok"):
        hook = self.root / "hook.py"
        hook.write_text(HOOK)
        self.log, counter = self.root / "hooks.log", self.root / "counter"
        call = lambda action, *extra: [sys.executable, str(hook), str(self.log), action, *extra]
        hooks = {"gpu": {"acquire": call("acquire", str(counter), mode), "release": call("release"),
                         "renew": call("renew"), "renew_every_s": 1, "retry_s": 0.2, "timeout_s": 20}}
        kernel = Kernel.initialize(str(self.root / "state"), {"gpu": str(self.root / "gpu.lock")}, lease_hooks=hooks)
        self.addCleanup(kernel.close)
        return kernel

    def run_job(self, kernel, argv):
        kernel.submit({"job_id": "j", "task_id": "t", "argv": argv, "cwd": str(self.root), "resources": ["gpu"],
                       "queue_timeout_s": 60, "timeout_s": 60}, launch=False)
        kernel.run("j")
        return kernel.status("j")

    def test_a_job_waits_for_a_free_lease_runs_on_it_renews_it_and_gives_it_back(self):
        kernel = self.kernel()
        seen = self.root / "seen.txt"
        job = self.run_job(kernel, [sys.executable, "-c", "import os, time; open(%r, 'w').write(os.environ['OAK_TEST_GPU']); "
                                                           "time.sleep(2.5)" % str(seen)])
        self.assertEqual(job["status"], "succeeded", job)
        self.assertEqual(seen.read_text(), "GPU-bbbb")                       # the lease's environment reached the job
        self.assertEqual(job["data"]["external_leases"]["gpu"]["lease_id"], "L-1")
        self.assertEqual(job["data"]["external_released"]["ok"], {"gpu": True})
        lines = self.log.read_text().splitlines()
        self.assertEqual(lines[:2], ["acquire 0", "acquire 1"])               # busy once, then granted
        self.assertIn("renew L-1", lines)
        self.assertEqual(lines[-1], "release L-1")
        self.assertIn("job.lease_busy", [event["kind"] for event in kernel.events(job_id="j")])

    def test_a_failing_acquire_fails_the_job_and_releases_nothing(self):
        kernel = self.kernel("fail")
        job = self.run_job(kernel, [sys.executable, "-c", "pass"])
        self.assertEqual((job["status"], job["data"]["error_code"]), ("failed", "lease_hook_failed"), job)
        self.assertNotIn("release", self.log.read_text())


class FrameworkReviewTests(unittest.TestCase):
    def test_the_framework_passes_its_own_coding_discipline_review(self):
        reviewed = discipline.review([SRC], discipline.FRAMEWORK_FALLBACKS, SRC.parents[1])
        self.assertEqual(reviewed["violations"], [])
        self.assertEqual({item["fallback"] for item in reviewed["fallbacks"]}, set(discipline.FRAMEWORK_FALLBACKS))


if __name__ == "__main__":
    unittest.main()
