"""v0.4.2: four changes the multi-round agent study of v0.4.1 (oak-forge-report experiments/agent_v041) pointed to.

1  probes.triton_launches counted at JITFunction.run only, so a kernel that caches its compiled handle counted 0
   launches -> counted at the active driver's launcher class;
2  promotion compared challengers across jobs unless a task opted in to same-job timing -> same-job timing is the
   default wherever it is possible, `paired_with_incumbent: false` opts out, `infra plan` lists cross-job rules;
3  --past-patience given while patience was not exhausted changed nothing and said nothing -> the result and the
   audit log say so;
4  a promoted candidate's record did not say which rule decided it or whether anything was compared -> `rule`,
   `basis` (`compared`, `no_incumbent`, `fewer_than_top_k`) and `top_k_check`.
"""
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

from oak_forge import infra, infra_gate, probes
from oak_forge.campaign import Campaign
from oak_forge.runtime.kernel import atomic_json, sha
from sealed import register, seal


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.project = self.root / "project"
        infra.create_project(self.project, "operator_development", fixture=True)

    def edit(self, mutate):
        path = self.project / "task.json"
        task = json.loads(path.read_text())
        mutate(task)
        atomic_json(path, task)

    def tool_takes_incumbent(self):
        tools = json.loads((self.project / "tools.json").read_text())
        tools["public_performance"]["argv"] += ["--incumbent", "{incumbent}"]
        atomic_json(self.project / "tools.json", tools)

    @staticmethod
    def paired_task(task, **promote):
        """latency_ratio judged as a paired ratio_bound gate, promoted by beats_incumbent; no paired_with_incumbent."""
        task["acceptance"]["gates"]["latency_ratio"] = {"max": 1.0}
        task["acceptance"]["paired"] = {"latency_ratio": {"statistic": "ratio_bound", "confidence": 0.95, "min_pairs": 3}}
        task["acceptance"]["public"] = {
            "public_quality": {"numeric_pass": {"category": "E_NUMERICAL"}, "state_exact": {"category": "E_STATE"}},
            "public_performance": {"latency_ratio": {"category": "E_PERFORMANCE"}}}
        task["acceptance"]["promote"] = {"public_performance": {
            "metric": "latency_ratio", "direction": "min", "beats_incumbent": True, "min_relative_gain": 0.02,
            **promote}}

    @staticmethod
    def rows(ratio, n=20, spread=0.01):
        return [{"baseline": 1.0, "candidate": ratio * (1 + spread * ((i % 5) - 2))} for i in range(n)]


class LauncherProbeTests(unittest.TestCase):
    """A Triton stand-in shaped like Triton 3.x: JITFunction.run compiles, caches a CompiledKernel whose `run` is a
    launcher object of driver.active.launcher_cls, and launches through it unless warmup=True."""

    def fake_triton(self, launcher_cls=True, inherited=False):
        launched = {"n": 0}

        class Base:
            def __call__(self, *args):
                launched["n"] += 1

        if inherited:
            class Launcher(Base):
                pass
        else:
            class Launcher:
                def __call__(self, *args):
                    launched["n"] += 1

        class Compiled:
            def __init__(self):
                self.run = Launcher()

            def __getitem__(self, grid):
                return lambda *args: self.run(grid, *args)

        class JIT:
            def __init__(self):
                self.cache = None

            def run(self, *args, warmup=False):
                if self.cache is None:
                    self.cache = Compiled()
                if not warmup:
                    self.cache.run(*args)
                return self.cache

            def __getitem__(self, grid):
                return lambda *args: self.run(grid, *args)

        active = types.SimpleNamespace(launcher_cls=Launcher) if launcher_cls else types.SimpleNamespace()
        driver_module = types.ModuleType("triton.runtime.driver")
        driver_module.driver = types.SimpleNamespace(active=active)
        runtime = types.ModuleType("triton.runtime")
        runtime.driver = driver_module.driver           # as in Triton: the package attribute is the driver object
        triton = types.ModuleType("triton")
        triton.runtime = runtime
        patcher = mock.patch.dict(sys.modules, {"triton": triton, "triton.runtime": runtime,
                                                "triton.runtime.driver": driver_module})
        patcher.start()
        self.addCleanup(patcher.stop)
        return JIT, Launcher, launched

    def test_launches_through_a_cached_compiled_kernel_are_counted(self):
        JIT, Launcher, launched = self.fake_triton()
        kernel = JIT()
        compiled = kernel.run(0, warmup=True)          # compiled in a warm-up before the probe: launches nothing
        original = vars(Launcher)["__call__"]
        with probes.triton_launches() as counted:
            kernel[(4,)](1)                            # kernel[grid](...), through JITFunction.run
            compiled[(4,)](1)                          # a compiled kernel the candidate cached
            compiled.run((4,), 1)                      # its launcher, called as Triton's own runner does
            kernel.run(1, warmup=True)                 # a warm-up compiles and launches nothing
        self.assertEqual((counted.n, launched["n"]), (3, 3))    # v0.4.1's JITFunction.run wrapper counted 1
        self.assertIs(vars(Launcher)["__call__"], original)
        compiled.run((4,), 1)
        self.assertEqual(counted.n, 3)                 # nothing is counted after the block

    def test_an_inherited_launcher_call_is_restored_as_inherited(self):
        JIT, Launcher, launched = self.fake_triton(inherited=True)
        compiled = JIT().run(0, warmup=True)
        with probes.triton_launches() as counted:
            compiled[(1,)](0)
        self.assertEqual(counted.n, 1)
        self.assertNotIn("__call__", vars(Launcher))

    def test_no_launcher_class_raises_instead_of_counting_zero(self):
        self.fake_triton(launcher_cls=False)
        with self.assertRaisesRegex(RuntimeError, "cannot be counted"):
            with probes.triton_launches():
                pass


class SameJobDefaultTests(Case):
    def test_it_is_the_default_where_possible_and_false_opts_out(self):
        task = json.loads((self.project / "task.json").read_text())
        self.paired_task(task)
        self.assertTrue(infra.same_job(task, "public_performance"))
        self.assertEqual(infra.promote_issues(task), [])
        self.assertEqual(infra.cross_job_promotion(task), {})
        opted_out = json.loads(json.dumps(task))
        opted_out["acceptance"]["promote"]["public_performance"]["paired_with_incumbent"] = False
        self.assertFalse(infra.same_job(opted_out, "public_performance"))
        self.assertEqual(infra.promote_issues(opted_out), [])
        self.assertEqual(infra.cross_job_promotion(opted_out), {"public_performance": ["beats_incumbent"]})
        unpaired = json.loads(json.dumps(task))
        del unpaired["acceptance"]["paired"]          # values compared: same-job timing is not possible
        self.assertFalse(infra.same_job(unpaired, "public_performance"))
        with_top_k = json.loads(json.dumps(task))
        with_top_k["acceptance"]["promote"]["public_performance"]["top_k"] = 2
        self.assertEqual(infra.cross_job_promotion(with_top_k), {"public_performance": ["top_k"]})
        for bad in ("yes", 1, None):
            wrong = json.loads(json.dumps(task))
            wrong["acceptance"]["promote"]["public_performance"]["paired_with_incumbent"] = bad
            self.assertTrue(any("true or false" in issue for issue in infra.promote_issues(wrong)), bad)

    def test_the_plan_asks_for_the_incumbent_or_an_explicit_opt_out(self):
        self.edit(self.paired_task)
        report = infra.planning_report(self.project)
        self.assertTrue(any("{incumbent}" in issue and "paired_with_incumbent: false" in issue
                            for issue in report["configuration_issues"]), report["configuration_issues"])
        self.edit(lambda task: task["acceptance"]["promote"]["public_performance"].update(paired_with_incumbent=False))
        report = infra.planning_report(self.project)
        self.assertEqual(report["configuration_issues"], [])
        self.assertEqual(report["cross_job_promotion"]["rules"], {"public_performance": ["beats_incumbent"]})
        self.edit(lambda task: task["acceptance"]["promote"]["public_performance"].pop("paired_with_incumbent"))
        self.tool_takes_incumbent()
        report = infra.planning_report(self.project)
        self.assertEqual(report["configuration_issues"], [])
        self.assertNotIn("cross_job_promotion", report)

    def test_the_plan_binds_the_incumbent_by_default(self):
        def change(task):
            self.paired_task(task)
            task["objective"] = {"metric": "latency_ratio", "direction": "min"}
            task["budget"].update(holdout_uses=5, max_candidates=10)
        self.edit(change)
        self.tool_takes_incumbent()
        campaign = Campaign.create(self.project, self.root / "c")
        seal(campaign, "inc", {"latency_ms": 1.0, "memory_bytes": 10}, sequence=1, accepted=True,
             pairs={"latency_ratio": [{"baseline": 1.0, "candidate": 0.5}] * 3})
        link = campaign._incumbent_link()
        self.assertEqual(link["candidate_id"], "inc")
        folder = self.root / "c" / "candidates" / "ch"
        folder.mkdir(parents=True)
        proposal = {"id": "ch", "hypothesis": "h", "technique": "t", "parameters": {}}
        atomic_json(folder / "proposal.json", proposal)
        plan = infra.candidate_plan(campaign.frozen, proposal, folder, campaign.root, incumbent=link)
        gate = next(item for item in plan["stages"] if item["id"] == "public_performance_gate")
        self.assertEqual(gate["argv"][gate["argv"].index("--incumbent") + 1], "inc")

    def test_the_gate_times_against_the_incumbent_and_says_when_it_could_not(self):
        def change(task):
            self.paired_task(task)
        self.edit(change)
        self.tool_takes_incumbent()
        campaign = Campaign.create(self.project, self.root / "c")
        seal(campaign, "inc", {"latency_ms": 1.0, "memory_bytes": 10}, sequence=1, accepted=True,
             pairs={"latency_ratio": [{"baseline": 1.0, "candidate": 0.5}] * 3})
        task = campaign.frozen["task"]
        metrics = {"latency_ratio": 0.45, "pairs": {"latency_ratio": self.rows(0.45),
                                                    "latency_ratio@incumbent": self.rows(0.9)}}
        verdict = infra_gate.check_promotion(task, "public_performance", metrics, campaign.root, "ch", incumbent_id="inc")
        record = verdict["promotion"]
        self.assertTrue(verdict["passed"])
        self.assertEqual((record["rule"], record["basis"], record["comparison"], record["against"]),
                         ("beats_incumbent", "compared", "same_job", "inc"))
        same = {**metrics, "pairs": {**metrics["pairs"], "latency_ratio@incumbent": self.rows(1.0)}}
        verdict = infra_gate.check_promotion(task, "public_performance", same, campaign.root, "ch", incumbent_id="inc")
        self.assertEqual(verdict["category"], infra.NOT_PROMOTED)
        # An incumbent accepted after this candidate's stages were planned: compared across jobs, and said so.
        verdict = infra_gate.check_promotion(task, "public_performance", metrics, campaign.root, "ch")
        self.assertEqual(verdict["promotion"]["comparison"], "welch_log_ratio")
        self.assertIn("across jobs", verdict["promotion"]["same_job_unavailable"])


class PromotionRecordTests(Case):
    def metrics(self, task, latency):
        return {"measurement_source": task["scope"], "protocol_sha256": sha(task["measurement_protocol"]),
                "latency_ms": latency, "memory_bytes": 10}

    def promote(self, **spec):
        self.edit(lambda t: t["acceptance"].update(promote={"public_performance": {
            "metric": "latency_ms", "direction": "min", "min_relative_gain": 0.05, **spec}}))
        return Campaign.create(self.project, self.root / "c")

    def judge(self, campaign, latency):
        task = campaign.frozen["task"]
        return infra_gate.assess(task, "public_performance", self.metrics(task, latency),
                                 campaign_root=campaign.root, candidate_id="ch")

    def test_nothing_to_beat_is_not_a_comparison_won(self):
        campaign = self.promote(beats_incumbent=True)
        record = self.judge(campaign, 4.0)["promotion"]
        self.assertEqual((record["promoted"], record["rule"], record["basis"], record["incumbent"]),
                         (True, "beats_incumbent", "no_incumbent", None))
        self.assertNotIn("comparison", record)

    def test_fewer_than_top_k_says_so(self):
        campaign = self.promote(top_k=2)
        seal(campaign, "a", {"latency_ms": 5.0, "memory_bytes": 10}, sequence=1)
        record = self.judge(campaign, 4.0)["promotion"]
        self.assertEqual((record["rule"], record["basis"], record["top_k"], record["passed_before"]),
                         ("top_k", "fewer_than_top_k", 2, 1))

    def test_both_rules_keep_both_results(self):
        campaign = self.promote(top_k=1, beats_incumbent=True)
        seal(campaign, "inc", {"latency_ms": 5.0, "memory_bytes": 10}, sequence=1, accepted=True)
        record = self.judge(campaign, 4.0)["promotion"]
        self.assertEqual((record["rule"], record["basis"], record["comparison"], record["against"]),
                         ("beats_incumbent", "compared", "values", "inc"))
        self.assertEqual((record["top_k_check"]["rule"], record["top_k_check"]["basis"], record["top_k_check"]["cutoff"]),
                         ("top_k", "compared", 5.0))
        verdict = self.judge(campaign, 4.9)                       # not 5% better than the top-1 cutoff
        self.assertEqual((verdict["category"], verdict["promotion"]["rule"], verdict["promotion"]["basis"]),
                         (infra.NOT_PROMOTED, "top_k", "compared"))


class PastPatienceTests(Case):
    def campaign(self, patience):
        def change(task):
            task["objective"] = {"metric": "latency_ms", "direction": "min"}
            task["budget"].update(holdout_uses=5, max_candidates=10, patience_candidates=patience, min_relative_gain=0.05)
        self.edit(change)
        campaign = Campaign.create(self.project, self.root / "c")
        for idx, (cid, lat, acc) in enumerate([("a", 5.0, True), ("b", 4.9, False), ("d", 4.95, False)], 1):
            seal(campaign, cid, {"latency_ms": lat, "memory_bytes": 10}, sequence=idx, accepted=acc,
                 category=None if acc else infra.NOT_PROMOTED)
        register(campaign, [{"id": cid, "hypothesis": "h", "technique": "t", "parameters": {}} for cid in ("a", "b", "d")])
        campaign.propose({"id": "late", "hypothesis": "another try", "technique": "t", "parameters": {},
                          "on_accepted": True})
        campaign._until_stop = lambda *args: {"status": "stub"}      # the coordinator itself is not under test
        return campaign

    def audit(self, campaign):
        return [event for event in json.loads((campaign.root / "audit.json").read_text())["events"]
                if event["event"].startswith("past_patience")]

    def test_a_reason_given_ahead_of_time_is_reported_as_unused(self):
        campaign = self.campaign(patience=3)                          # three judged: patience 3 is not exhausted
        self.assertIsNone(campaign._diminishing_returns())
        result = campaign.run(timeout_s=5, only="late", past_patience="ahead of time")
        self.assertEqual(result["status"], "stub")
        self.assertFalse(result["past_patience"]["applied"])
        self.assertIn("no effect", result["past_patience"]["reason"])
        self.assertEqual([(e["event"], e["candidate_id"], e["reason"]) for e in self.audit(campaign)],
                         [("past_patience_unused", "late", "ahead of time")])
        self.assertNotIn("past_patience", campaign.run(timeout_s=5, only="late"))

    def test_a_reason_given_after_an_early_stop_is_applied(self):
        campaign = self.campaign(patience=2)
        result = campaign.run(timeout_s=5, only="late", past_patience="a tiling not tried")
        self.assertTrue(result["past_patience"]["applied"])
        self.assertIn("did not improve", result["past_patience"]["early_stop_reason"])
        self.assertEqual([e["event"] for e in self.audit(campaign)], ["past_patience"])


if __name__ == "__main__":
    unittest.main()
