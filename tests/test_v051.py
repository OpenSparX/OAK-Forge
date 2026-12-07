"""v0.5.1 candidate: every gate decision records what it spent on measurement.

The budget (pairs per side of every series the decision used, the other job's pairs a cross-job comparison read,
the tool's measurement_wall_s and the measuring job's execution seconds) is computed by infra_gate from the
measurement and re-derived by records.check_gate; records written before v0.5.1 have no budget and still count.
"""
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

from oak_forge import infra, infra_gate, records
from oak_forge.campaign import Campaign
from oak_forge.runtime.kernel import atomic_json, sha
from sealed import seal


def rows(ratio, n=12, spread=0.01):
    return [{"baseline": 1.0, "candidate": ratio * (1 + spread * ((i % 5) - 2))} for i in range(n)]


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.project = self.root / "project"
        infra.create_project(self.project, "operator_development", fixture=True)

    def paired_project(self, **promote):
        task = json.loads((self.project / "task.json").read_text())
        task["acceptance"]["gates"]["latency_ratio"] = {"max": 1.0}
        task["acceptance"]["paired"] = {"latency_ratio": {"statistic": "ratio_bound", "confidence": 0.95, "min_pairs": 3}}
        task["acceptance"]["public"] = {
            "public_quality": {"numeric_pass": {"category": "E_NUMERICAL"}, "state_exact": {"category": "E_STATE"}},
            "public_performance": {"latency_ratio": {"category": "E_PERFORMANCE"}}}
        task["acceptance"]["promote"] = {"public_performance": {
            "metric": "latency_ratio", "direction": "min", "beats_incumbent": True, "min_relative_gain": 0.02, **promote}}
        atomic_json(self.project / "task.json", task)
        tools = json.loads((self.project / "tools.json").read_text())
        tools["public_performance"]["argv"] += ["--incumbent", "{incumbent}"]
        atomic_json(self.project / "tools.json", tools)
        return Campaign.create(self.project, self.root / "c")

    def measured(self, task, **fields):
        return {"measurement_source": task["scope"], "protocol_sha256": sha(task["measurement_protocol"]),
                "latency_ms": 1.0, "memory_bytes": 10, **fields}


class BudgetTests(Case):
    def test_pairs_per_side_and_the_tools_wall_seconds(self):
        campaign = self.paired_project()
        task = campaign.frozen["task"]
        verdict = infra_gate.assess(task, "public_performance",
                                    self.measured(task, pairs={"latency_ratio": rows(0.5, n=9)}, measurement_wall_s=2.5),
                                    campaign_root=campaign.root, candidate_id="first")
        self.assertTrue(verdict["passed"])
        self.assertEqual(verdict["budget"], {"pairs": {"latency_ratio": {"baseline": 9, "candidate": 9}},
                                             "measurement_wall_s": 2.5})
        for wall in (float("nan"), -1.0, "3s", True):
            budget = infra_gate.assess(task, "public_performance",
                                       self.measured(task, pairs={"latency_ratio": rows(0.5)}, measurement_wall_s=wall),
                                       campaign_root=campaign.root, candidate_id="first")["budget"]
            self.assertNotIn("measurement_wall_s", budget, wall)

    def test_same_job_promotion_counts_the_incumbent_side(self):
        campaign = self.paired_project()
        seal(campaign, "inc", {"latency_ms": 1.0, "memory_bytes": 10}, sequence=1, accepted=True,
             pairs={"latency_ratio": rows(0.5)})
        task = campaign.frozen["task"]
        metrics = self.measured(task, pairs={"latency_ratio": rows(0.4, n=10), "latency_ratio@incumbent": rows(1.0, n=7)})
        verdict = infra_gate.assess(task, "public_performance", metrics, campaign_root=campaign.root,
                                    candidate_id="ch", incumbent_id="inc")
        self.assertEqual(verdict["category"], infra.NOT_PROMOTED)       # same speed as the incumbent in this job
        self.assertEqual(verdict["budget"]["pairs"], {"latency_ratio": {"baseline": 10, "candidate": 10},
                                                      "latency_ratio@incumbent": {"incumbent": 7, "candidate": 7}})
        self.assertNotIn("other_job", verdict["budget"])

    def test_a_cross_job_comparison_names_the_pairs_it_read_from_another_job(self):
        campaign = self.paired_project(paired_with_incumbent=False)
        seal(campaign, "inc", {"latency_ms": 1.0, "memory_bytes": 10}, sequence=1, accepted=True,
             pairs={"latency_ratio": rows(0.5, n=5)})
        task = campaign.frozen["task"]
        verdict = infra_gate.assess(task, "public_performance", self.measured(task, pairs={"latency_ratio": rows(0.3)}),
                                    campaign_root=campaign.root, candidate_id="ch")
        self.assertEqual(verdict["promotion"]["comparison"], "welch_log_ratio")
        self.assertEqual(verdict["budget"]["other_job"], {"candidate": "inc", "pairs": 5})
        self.assertEqual(verdict["budget"]["pairs"], {"latency_ratio": {"baseline": 12, "candidate": 12}})

    def test_a_gate_without_pairs_and_the_final_verdict_record_a_budget_too(self):
        task = json.loads((self.project / "task.json").read_text())
        self.assertEqual(infra_gate.assess(task, "public_performance", self.measured(task))["budget"], {"pairs": {}})
        self.assertNotIn("budget", infra_gate.assess(task, "inventory", self.measured(task)))
        self.assertNotIn("budget", infra_gate.assess({**task, "scope": "elsewhere"}, "public_performance",
                                                     self.measured(task)))


class RecordTests(Case):
    def test_a_record_with_a_budget_checks_out(self):
        campaign = self.paired_project()
        seal(campaign, "a", {"latency_ms": 1.0, "memory_bytes": 10, "measurement_wall_s": 1.25}, sequence=1,
             accepted=True, pairs={"latency_ratio": rows(0.5)})
        record = json.loads((campaign.root / "candidates/a/public_performance_gate.json").read_text())
        self.assertEqual(record["budget"]["measurement_wall_s"], 1.25)
        self.assertEqual(records.check_gate(campaign.root, "a", "public_performance_gate")["ok"], True)

    def test_a_record_written_before_v051_has_no_budget_and_still_counts(self):
        campaign = self.paired_project()
        original = infra_gate.assess

        def old(*args, **kwargs):
            verdict = original(*args, **kwargs)
            verdict.pop("budget", None)
            return verdict

        with mock.patch.object(infra_gate, "assess", old):
            seal(campaign, "a", {"latency_ms": 1.0, "memory_bytes": 10}, sequence=1, accepted=True,
                 pairs={"latency_ratio": rows(0.5)})
        record = json.loads((campaign.root / "candidates/a/public_performance_gate.json").read_text())
        self.assertNotIn("budget", record)
        self.assertEqual(records.check_gate(campaign.root, "a", "public_performance_gate")["ok"], True)

    def test_a_budget_that_does_not_follow_from_the_measurement_is_contradicted(self):
        campaign = self.paired_project()
        original = infra_gate.assess

        def inflated(*args, **kwargs):
            verdict = original(*args, **kwargs)
            verdict["budget"]["pairs"]["latency_ratio"]["candidate"] = 40
            return verdict

        with mock.patch.object(infra_gate, "assess", inflated):
            seal(campaign, "a", {"latency_ms": 1.0, "memory_bytes": 10}, sequence=1, accepted=True,
                 pairs={"latency_ratio": rows(0.5)})
        checked = records.check_gate(campaign.root, "a", "public_performance_gate")
        self.assertEqual(checked["ok"], False)
        self.assertIn("measurement budget", checked["reason"])

    def test_job_seconds_come_from_the_runtime_record(self):
        folder = self.root / "cand"
        (folder / "receipts").mkdir(parents=True)
        (folder / "runtime").mkdir()
        self.assertIsNone(records.job_seconds(folder, "public_performance"))           # no receipt
        atomic_json(folder / "receipts/public_performance.json", {"job_id": "j1", "outputs": []})
        self.assertIsNone(records.job_seconds(folder, "public_performance"))           # no runtime database
        db = sqlite3.connect(str(folder / "runtime/state.sqlite"))
        db.execute("CREATE TABLE jobs(id TEXT PRIMARY KEY, data TEXT)")
        db.execute("INSERT INTO jobs VALUES ('j1', ?)", (json.dumps({"execution_s": 3.5}),))
        db.commit()
        db.close()
        self.assertEqual(records.job_seconds(folder, "public_performance"), 3.5)
        measurement = folder / "measurement.json"
        atomic_json(measurement, {"pairs": {}})
        value = {"budget": {"pairs": {}, "job_s": 3.5}}
        self.assertIsNone(records._budget_reason(value, folder, "public_performance", measurement, {}))
        value["budget"]["job_s"] = 0.5
        self.assertIn("job time", records._budget_reason(value, folder, "public_performance", measurement, {}))


@unittest.skipUnless(sys.platform == "linux", "process execution requires Linux")
class CampaignTests(Case):
    def test_the_gate_stage_records_the_measuring_jobs_seconds(self):
        campaign = Campaign.create(self.project, self.root / "campaign")
        result = campaign.run(timeout_s=300)
        self.assertTrue(result["accepted"], result)
        folder = campaign.root / "candidates" / result["accepted_candidate"]
        record = json.loads((folder / "public_performance_gate.json").read_text())
        seconds = records.job_seconds(folder, "public_performance")
        self.assertTrue(seconds is not None and math.isfinite(seconds) and seconds > 0, seconds)
        self.assertEqual(record["budget"], {"pairs": {}, "job_s": seconds})
        self.assertEqual(records.check_gate(campaign.root, folder.name, "public_performance_gate")["ok"], True)
        verdict = json.loads((folder / "receipts/evaluate.json").read_text())["acceptance"]["measurement_contract"]
        self.assertEqual(verdict["budget"], {"pairs": {}})


if __name__ == "__main__":
    unittest.main()
