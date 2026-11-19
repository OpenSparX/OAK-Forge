"""Paired measurements with a noise floor, calibrated tolerances and the trajectory digest."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from oak_forge import infra
from oak_forge.campaign import Campaign
from oak_forge.infra_gate import assess
from oak_forge.runtime.kernel import Kernel, alive, atomic_json, sha

LINUX = unittest.skipUnless(sys.platform == "linux", "process execution requires Linux")

# Runs the fixture phase, then adds what a project's own tools would measure:
# the reference's error against itself, a project accuracy metric and same-job timing pairs.
PROJECT_TOOL = """import json, runpy, sys
from pathlib import Path
phase, workspace = sys.argv[1], Path(sys.argv[2])
sys.argv = ["fixture", phase, "--workspace", str(workspace)]
runpy.run_module("oak_forge.infra_fixture", run_name="__main__")
name = {"reference": "reference", "public_quality": "quality", "public_performance": "performance",
        "evaluate": "measurements"}[phase]
path = workspace / (name + ".json")
value = json.loads(path.read_text())
if phase == "reference":
    value["self_error"] = {"accuracy_drop": [0.004, 0.006, 0.005]}
else:
    params = json.loads((workspace / "proposal.json").read_text())["parameters"]
    if phase != "public_performance":
        value["accuracy_drop"] = params["drop"]
    if phase != "public_quality":
        value["pairs"] = {"latency_ratio": [{"baseline": 10.0, "candidate": 10.0 * params["ratio"] * (1 + shift)}
                                            for shift in (-0.005, 0.0, 0.005)]}
path.write_text(json.dumps(value))
"""


def contract(task):
    """The fixture task with a paired latency gate and a calibrated accuracy tolerance."""
    task = json.loads(json.dumps(task))
    acceptance = task["acceptance"]
    acceptance["gates"].update(accuracy_drop={"max": 0.05}, latency_ratio={"max": 0.9})
    acceptance["paired"] = {"latency_ratio": {"statistic": "ratio", "min_pairs": 3, "noise_floor": 0.015}}
    acceptance["public"] = {
        "public_quality": {"numeric_pass": {"category": "E_NUMERICAL"}, "state_exact": {"category": "E_STATE"},
                           "accuracy_drop": {"category": "E_NUMERICAL", "calibrate": {"factor": 2.0, "floor": 0.001}}},
        "public_performance": {"latency_ratio": {"category": "E_PERFORMANCE"},
                               "memory_bytes": {"category": "E_PERFORMANCE"}}}
    task["objective"] = {"metric": "latency_ratio", "direction": "min"}
    task["budget"]["max_candidates"] = 4
    return task


class TempCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "project"
        infra.create_project(self.project, fixture=True)
        self.task = contract(json.loads((self.project / "task.json").read_text()))
        self.base = {"measurement_source": self.task["scope"], "protocol_sha256": sha(self.task["measurement_protocol"])}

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
            print("Measurement test workspace retained: " + str(self.root), file=sys.stderr)
            return
        self.temp.cleanup()

    def edit(self, name, mutate):
        path = self.project / name
        value = json.loads(path.read_text())
        mutate(value)
        atomic_json(path, value)

    def pairs(self, *ratios):
        return {"latency_ratio": [{"baseline": 10.0, "candidate": 10.0 * ratio} for ratio in ratios]}

    def performance(self, pairs, **extra):
        return assess(self.task, "public_performance", {**self.base, "memory_bytes": 1, "pairs": pairs, **extra})


class PairedTests(TempCase):
    def test_ratio_and_noise_are_computed_by_the_framework(self):
        self.assertEqual(infra.validate_task(self.task), [])
        result = self.performance(self.pairs(0.80, 0.81, 0.79))
        detail = result["paired"]["latency_ratio"]
        self.assertTrue(result["passed"], result)
        self.assertAlmostEqual(detail["value"], (0.80 * 0.81 * 0.79) ** (1 / 3))
        self.assertAlmostEqual(detail["noise"], (0.81 - 0.79) / 0.79)
        self.assertAlmostEqual(detail["bound"], detail["value"] * (1 + detail["noise"]))
        self.assertEqual(result["gates"]["latency_ratio"]["value"], detail["bound"])  # judged at the pessimistic end
        steady = self.performance(self.pairs(0.8, 0.8, 0.8))["paired"]["latency_ratio"]
        self.assertEqual(steady["noise"], 0.015)  # identical samples still carry the declared floor

    def test_a_margin_inside_the_noise_does_not_pass(self):
        marginal = self.performance(self.pairs(0.875, 0.89, 0.905))
        self.assertLess(marginal["paired"]["latency_ratio"]["value"], 0.9)  # the nominal ratio meets the gate
        self.assertEqual((marginal["passed"], marginal["category"]), (False, "E_PERFORMANCE"))
        task = json.loads(json.dumps(self.task))
        task["acceptance"]["gates"]["latency_ratio"] = {"min": 1.1}  # a throughput-style gate: higher is better
        measured = {**self.base, "memory_bytes": 1}
        strong = assess(task, "public_performance", {**measured, "pairs": self.pairs(1.3, 1.3, 1.3)})
        weak = assess(task, "public_performance", {**measured, "pairs": self.pairs(1.11, 1.11, 1.11)})
        self.assertAlmostEqual(strong["paired"]["latency_ratio"]["bound"], 1.3 * (1 - 0.015))
        self.assertEqual((strong["passed"], weak["passed"]), (True, False))

    def test_pairs_fail_closed(self):
        for pairs, extra in [(self.pairs(0.8, 0.8), {}), (self.pairs(0.8, 0.8, 0.8), {"latency_ratio": 0.5}),
                             ({"latency_ratio": [{"baseline": 0, "candidate": 1}] * 3}, {}),
                             ({"latency_ratio": [{"baseline": 10}] * 3}, {}), ({}, {}), ("fast", {})]:
            result = self.performance(pairs, **extra)
            self.assertEqual((result["passed"], result["category"]), (False, "E_MEASUREMENT"), (pairs, extra))
        final = {**self.base, "numeric_pass": True, "state_exact": True, "accelerator_coverage": False, "latency_ms": 1,
                 "memory_bytes": 1, "accuracy_drop": 0.01}
        self.assertTrue(assess(self.task, "evaluate", {**final, "pairs": self.pairs(0.8, 0.8, 0.8)})["passed"])
        self.assertEqual(assess(self.task, "evaluate", {**final, "pairs": self.pairs(0.95, 0.95, 0.95)})["category"],
                         "E_FINAL_ACCEPTANCE")
        self.assertEqual(assess(self.task, "evaluate", final)["category"], "E_MEASUREMENT")

    def test_pairing_declarations_fail_closed(self):
        def issues(change):
            task = json.loads(json.dumps(self.task))
            change(task["acceptance"])
            return infra.validate_task(task)
        ratio = {"statistic": "ratio"}
        self.assertTrue(issues(lambda a: a["paired"].update(numeric_pass=dict(ratio))))  # a boolean gate is not a ratio
        self.assertTrue(issues(lambda a: a["paired"].update(unknown=dict(ratio))))
        self.assertTrue(issues(lambda a: a["paired"]["latency_ratio"].update(min_pairs=1)))
        self.assertTrue(issues(lambda a: a["paired"]["latency_ratio"].update(noise_floor=1)))
        self.assertTrue(issues(lambda a: a["gates"].update(latency_ratio={"min": 0.5, "max": 0.9})))

    def test_the_statistic_is_declared_and_never_inferred(self):
        """A pairing rule with no statistic used to be judged as a ratio, silently. The gate
        name and the pair shape cannot say which statistic is meant, so neither may guess."""
        def issues(change):
            task = json.loads(json.dumps(self.task))
            change(task["acceptance"])
            return infra.validate_task(task)
        unlabelled = issues(lambda a: a["paired"]["latency_ratio"].pop("statistic"))
        self.assertTrue(any("explicit statistic" in issue for issue in unlabelled), unlabelled)
        self.assertTrue(issues(lambda a: a["paired"]["latency_ratio"].update(statistic="mcnemar")))
        self.assertTrue(issues(lambda a: a["paired"]["latency_ratio"].update(statistic=None)))
        # noise_floor belongs to the ratio statistic; an exact test has no noise band to widen.
        self.assertTrue(issues(lambda a: a["paired"]["latency_ratio"].update(statistic="discordant_sign")))
        task = json.loads(json.dumps(self.task))
        task["acceptance"]["paired"]["latency_ratio"].pop("statistic")
        refused = assess(task, "public_performance",
                         {**self.base, "memory_bytes": 1, "pairs": self.pairs(0.8, 0.8, 0.8)})
        self.assertEqual((refused["passed"], refused["category"]), (False, "E_MEASUREMENT"))
        self.assertIn("explicit statistic", refused["reason"])


class DiscordantSignTests(TempCase):
    """The exact two-sided sign test on paired 0/1 outcomes (McNemar without the
    chi-square approximation), for accuracy gates that a ratio cannot express."""

    def task_with(self, rule, spec):
        task = json.loads(json.dumps(self.task))
        task["acceptance"]["gates"]["mcnemar_p_value"] = rule
        task["acceptance"]["paired"]["mcnemar_p_value"] = spec
        task["acceptance"]["public"]["public_performance"]["mcnemar_p_value"] = {"category": "E_PERFORMANCE"}
        return task

    def judge(self, task, wins, losses, agreed=0, **extra):
        rows = ([{"baseline": 0, "candidate": 1}] * wins + [{"baseline": 1, "candidate": 0}] * losses
                + [{"baseline": 1, "candidate": 1}] * agreed)
        pairs = {"latency_ratio": self.pairs(0.8, 0.8, 0.8)["latency_ratio"], "mcnemar_p_value": rows, **extra}
        return assess(task, "public_performance", {**self.base, "memory_bytes": 1, "pairs": pairs})

    def test_a_tie_reports_one_not_a_ratio_near_one(self):
        task = self.task_with({"max": 0.05}, {"statistic": "discordant_sign", "min_pairs": 3})
        self.assertEqual(infra.validate_task(task), [])
        # The case from the field report: 800 paired items, 5 losses against 4 wins.
        detail = self.judge(task, 4, 5, agreed=791)["paired"]["mcnemar_p_value"]
        self.assertEqual(detail["value"], 1.0)  # exactly a tie; the ratio statistic bounded it at 1.0082
        self.assertEqual((detail["candidate_wins"], detail["candidate_losses"]), (4, 5))
        self.assertEqual((detail["discordant"], detail["pairs"]), (9, 800))
        self.assertEqual(self.judge(task, 0, 0, agreed=800)["paired"]["mcnemar_p_value"]["value"], 1.0)

    def test_a_one_sided_split_is_significant_and_exact(self):
        task = self.task_with({"max": 0.05}, {"statistic": "discordant_sign", "min_pairs": 3})
        result = self.judge(task, 10, 0, agreed=90)
        self.assertEqual(result["paired"]["mcnemar_p_value"]["value"], 2 / 1024)  # 2 x C(10,0) / 2^10
        self.assertTrue(result["passed"], result)
        self.assertFalse(self.judge(task, 6, 4, agreed=90)["passed"])  # p = 0.7539

    def test_outcomes_that_are_not_zero_or_one_are_refused(self):
        task = self.task_with({"max": 0.05}, {"statistic": "discordant_sign", "min_pairs": 3})
        for wins, losses, extra in [(1, 1, {"mcnemar_p_value": [{"baseline": 0.5, "candidate": 1}] * 3}),
                                    (1, 1, {"mcnemar_p_value": [{"baseline": 1, "candidate": 2}] * 3}),
                                    (1, 1, {"mcnemar_p_value": [{"baseline": 1}] * 3}),
                                    (1, 1, {"mcnemar_p_value": "better"})]:
            result = self.judge(task, wins, losses, **extra)
            self.assertEqual((result["passed"], result["category"]), (False, "E_MEASUREMENT"), extra)
        self.assertEqual(self.judge(task, 1, 1)["category"], "E_MEASUREMENT")  # fewer pairs than min_pairs

    def test_a_p_value_cannot_be_declared_as_a_ratio_by_accident(self):
        """Declaring the gate at all now names its statistic, and the ratio statistic refuses
        0/1 outcomes instead of computing a geometric mean of zeros and ones."""
        task = self.task_with({"max": 0.05}, {"statistic": "ratio", "min_pairs": 3})
        self.assertEqual(infra.validate_task(task), [])
        result = self.judge(task, 4, 5, agreed=791)
        self.assertEqual((result["passed"], result["category"]), (False, "E_MEASUREMENT"))
        self.assertIn("positive baseline and candidate", result["reason"])
        self.assertTrue(infra.validate_task(self.task_with({"max": 0.05}, {"min_pairs": 3})))


class CalibrationTests(TempCase):
    def quality(self, drop, reference):
        return assess(self.task, "public_quality",
                      {**self.base, "numeric_pass": True, "state_exact": True, "accuracy_drop": drop}, reference)

    def test_tolerance_comes_from_the_reference_disagreeing_with_itself(self):
        reference = {"self_error": {"accuracy_drop": [0.004, 0.006, 0.005]}}
        passed = self.quality(0.011, reference)
        self.assertTrue(passed["passed"], passed)
        self.assertEqual(passed["calibrated"]["accuracy_drop"],
                         {"threshold": 0.012, "reference_max": 0.006, "samples": 3, "factor": 2.0, "floor": 0.001})
        failed = self.quality(0.02, reference)  # well inside the final gate of 0.05, outside the calibrated one
        self.assertEqual((failed["category"], failed["failed_gates"]), ("E_NUMERICAL", ["accuracy_drop"]))
        exact = self.quality(0.0005, {"self_error": {"accuracy_drop": [0.0, 0.0, 0.0]}})
        self.assertEqual(exact["calibrated"]["accuracy_drop"]["threshold"], 0.001)  # the floor

    def test_an_unreliable_or_missing_reference_stops_for_review(self):
        for reference in [{"self_error": {"accuracy_drop": [0.03, 0.03, 0.03]}},  # 2x would exceed the final 0.05
                          {"self_error": {"accuracy_drop": [0.004, 0.006]}}, {"self_error": {}}, {}, None,
                          {"self_error": {"accuracy_drop": [0.004, -1, 0.005]}}]:
            result = self.quality(0.001, reference)
            self.assertEqual((result["passed"], result["category"]), (False, "E_MEASUREMENT"), reference)
        self.assertIn("disagrees with itself", self.quality(0.001, {"self_error": {"accuracy_drop": [0.03] * 3}})["reason"])

    def test_calibration_declarations_fail_closed(self):
        def issues(change):
            task = json.loads(json.dumps(self.task))
            change(task["acceptance"])
            return infra.validate_task(task)
        spec = lambda a: a["public"]["public_quality"]["accuracy_drop"]
        self.assertTrue(issues(lambda a: spec(a).update(rule={"max": 0.02})))  # measured or chosen, not both
        self.assertTrue(issues(lambda a: spec(a)["calibrate"].update(factor=0.5)))
        self.assertTrue(issues(lambda a: spec(a)["calibrate"].update(min_samples=1)))
        self.assertTrue(issues(lambda a: a["gates"].update(accuracy_drop={"min": 0.0})))
        self.assertTrue(issues(lambda a: a["public"]["public_performance"]["latency_ratio"].update(calibrate={})))
        self.assertEqual(issues(lambda a: None), [])


class DigestTests(TempCase):
    def test_digest_before_any_run_lists_what_could_start(self):
        campaign = Campaign.create(self.project, self.root / "campaign")
        digest = campaign.digest()
        self.assertEqual((digest["candidates"], digest["curve"], digest["dead_ends"]), ([], [], []))
        self.assertEqual([(item["id"], item["triggered"]) for item in digest["not_run"]],
                         [("baseline", True), ("repair-numerics", False)])
        self.assertEqual(set(digest["target"]), {"final_gates", "public", "paired", "objective"})

    @LINUX
    def test_digest_records_each_round_of_a_repaired_candidate(self):
        self.edit("task.json", lambda t: t["budget"].update(candidate_retries=1))
        self.edit("hypotheses.json", lambda p: (p[0]["parameters"].update(method="repairable"), p.pop()))
        campaign = Campaign.create(self.project, self.root / "campaign")
        self.assertTrue(campaign.run(timeout_s=180)["accepted"])
        candidate = campaign.digest()["candidates"][0]
        first, second = candidate["rounds"]
        self.assertEqual((candidate["status"], first["gates"]["public_quality"]["category"]), ("accepted", "E_NUMERICAL"))
        self.assertEqual((first["ended_by"]["actor"], first["gates"]["public_quality"]["values"]["numeric_pass"]),
                         ("campaign", False))
        self.assertEqual({phase: view["passed"] for phase, view in second["gates"].items()},
                         {"public_quality": True, "public_performance": True})
        self.assertTrue(all(view["verified"] for item in (first, second) for view in item["gates"].values()))
        self.assertEqual([entry["round"] for entry in campaign.digest()["dead_ends"]], [1])

    @LINUX
    def test_calibrated_gate_noise_aware_best_and_digest_end_to_end(self):
        (self.project / "project_tool.py").write_text(PROJECT_TOOL)
        self.edit("tools.json", lambda t: t.update({phase: {
            "argv": ["{python}", "{project}/project_tool.py", phase, "{workspace}"],
            "inputs": [{"path": "project_tool.py"}]}
            for phase in ("reference", "public_quality", "public_performance", "evaluate")}))
        atomic_json(self.project / "task.json", self.task)
        hypothesis = lambda name, drop, ratio, **trigger: {
            "id": name, "hypothesis": name, "technique": "quantization", "parameters": {"method": "correct", "drop": drop, "ratio": ratio}, **trigger}
        atomic_json(self.project / "hypotheses.json", [
            hypothesis("baseline", 0.02, 0.80, on_failure=[]),               # accurate enough for the final 0.05 only
            hypothesis("tighter", 0.01, 0.85, on_failure=["E_NUMERICAL"]),
            hypothesis("marginal", 0.01, 0.845, on_accepted=True)])          # 0.6% faster: inside the noise
        campaign = Campaign.create(self.project, self.root / "campaign")
        result = campaign.run(timeout_s=240)
        outcome = lambda name: json.loads((campaign.root / "candidates" / name / "outcome.json").read_text())
        self.assertEqual((result["status"], result["accepted_candidate"]), ("completed", "tighter"), result)
        self.assertEqual(outcome("baseline")["category"], "E_NUMERICAL")
        self.assertTrue(outcome("marginal")["accepted"])  # it passed, it just did not measurably beat the incumbent
        self.assertAlmostEqual(outcome("tighter")["public"]["objective"]["noise"], 0.015)
        campaign.propose(hypothesis("faster", 0.01, 0.70, on_accepted=True))
        self.assertEqual(campaign.run(timeout_s=240)["accepted_candidate"], "faster")  # 17% is well outside it

        digest = campaign.digest()
        self.assertEqual([(c["candidate_id"], c["status"]) for c in digest["candidates"]],
                         [("baseline", "closed"), ("tighter", "accepted"), ("marginal", "accepted"), ("faster", "accepted")])
        dead = digest["dead_ends"]
        self.assertEqual([(d["candidate"], d["category"], d["failed_gates"], d["values"]["accuracy_drop"]) for d in dead],
                         [("baseline", "E_NUMERICAL", ["accuracy_drop"], 0.02)])
        quality = digest["candidates"][0]["rounds"][0]["gates"]["public_quality"]
        self.assertEqual(quality["calibrated"]["accuracy_drop"]["threshold"], 0.012)
        curve = {point["candidate"]: point for point in digest["curve"]}
        self.assertAlmostEqual(curve["tighter"]["objective"], 0.85, places=3)
        self.assertEqual((curve["baseline"]["gates_passed"], curve["faster"]["gates_passed"]), (0, 2))
        self.assertEqual(digest["not_run"], [])
        self.assertTrue(all(set(item["gates"]) <= {"public_quality", "public_performance"}
                            for c in digest["candidates"] for item in c["rounds"]))  # nothing from final evaluation
        self.assertEqual(campaign.context()["digest"]["dead_ends"], dead)
        cli = subprocess.run([sys.executable, "-m", "oak_forge", "infra", "digest", "--campaign", str(campaign.root)],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual((cli.returncode, json.loads(cli.stdout)["dead_ends"]), (0, dead), cli.stderr)
        gate = next(s for s in json.loads((campaign.root / "candidates/tighter/workflow.json").read_text())["stages"]
                    if s["id"] == "public_quality_gate")
        self.assertEqual(gate["argv"][-2:], ["--reference", str(campaign.root / "shared/reference.json")])


if __name__ == "__main__":
    unittest.main()
