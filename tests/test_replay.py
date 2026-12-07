"""infra replay: a closed campaign's promotion decisions re-judged offline by other verdict rules.

The campaign is built the way the framework writes it (measurement, gate record computed by infra_gate.assess
with the incumbent, receipts, ledger, archived outcome), so records.check_gate accepts it and the replay reads
exactly what a real campaign leaves behind.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from oak_forge import infra, infra_gate, verdicts
from oak_forge.artifacts import ArtifactStore
from oak_forge.campaign import Campaign
from oak_forge.runtime.kernel import atomic_json, digest, sha
from sealed import _ledger, _receipt, tamper

SRC = Path(__file__).resolve().parents[1] / "src"


def rows(ratio, n=12, spread=0.01):
    return [{"baseline": 1.0, "candidate": ratio * (1 + spread * ((i % 5) - 2))} for i in range(n)]


def legacy(promotion, version):
    """The promotion record as an older release wrote it: v0.4.1 had no `basis`; v0.4.0 named no incumbent and
    stored only its value when it compared, and wrote every promotion as {"promoted": true, "value": v}."""
    record = {k: v for k, v in promotion.items() if k not in ("basis", "top_k_check")}
    if version == "v0.4.0":
        if record.get("promoted"):
            return {"metric": record["metric"], "promoted": True, "value": record["value"]}
        return {"incumbent": record.get("incumbent"), "metric": record["metric"],
                "min_relative_gain": record.get("min_relative_gain"), "rule": "beats_incumbent", "value": record["value"]}
    return record


def judged(campaign, cid, *, sequence, pairs, incumbent=None, accepted=False, version=None):
    """A closed candidate whose public_performance gate was judged with promotion, as a campaign does it."""
    root, task = campaign.root, campaign.frozen["task"]
    folder = root / "candidates" / cid
    for sub in ("receipts", "runtime"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    atomic_json(folder / "proposal.json", {"id": cid, "hypothesis": "h-" + cid, "technique": "t", "parameters": {}})
    measurement = folder / (infra.OUTPUTS["public_performance"] + ".json")
    atomic_json(measurement, {"measurement_source": task["scope"], "protocol_sha256": sha(task["measurement_protocol"]),
                              "latency_ms": 1.0, "memory_bytes": 10, "pairs": pairs})
    verdict = infra_gate.assess(task, "public_performance", json.loads(measurement.read_text()),
                                campaign_root=root, candidate_id=cid, incumbent_id=incumbent)
    if version is not None and "promotion" in verdict:
        verdict["promotion"] = legacy(verdict["promotion"], version)
    verdict.update(schema_version=1, phase="public_performance", task_sha256=digest(root / "task.json"),
                   measurements_sha256=digest(measurement), candidate_id=cid)
    gate = folder / "public_performance_gate.json"
    atomic_json(gate, verdict)
    _receipt(folder, "public_performance", measurement)
    written = [measurement]
    if verdict["passed"]:
        _receipt(folder, "public_performance_gate", gate)
        written.append(gate)
    _ledger(folder, written)
    outcome = {"candidate_id": cid, "sequence": sequence, "accepted": accepted, "closed_at": 0.0, "rounds": 1,
               "public": {"gates_passed": 1 if verdict["passed"] else 0}}
    if not accepted:
        outcome.update(category=verdict.get("category"), automatic_replan=True)
        if not verdict["passed"]:
            outcome["public_feedback"] = {"path": str(gate), "sha256": digest(gate)}
    atomic_json(folder / "outcome.json", outcome)
    ArtifactStore(root / "artifacts").put(folder / "outcome.json", cid, {"campaign_sha256": campaign.identity})
    return verdict


class ReplayCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        project = self.root / "project"
        infra.create_project(project, "operator_development", fixture=True)
        task = json.loads((project / "task.json").read_text())
        task["acceptance"]["gates"]["latency_ratio"] = {"max": 1.0}
        task["acceptance"]["paired"] = {"latency_ratio": {"statistic": "ratio_bound", "confidence": 0.95, "min_pairs": 3}}
        task["acceptance"]["public"] = {
            "public_quality": {"numeric_pass": {"category": "E_NUMERICAL"}, "state_exact": {"category": "E_STATE"}},
            "public_performance": {"latency_ratio": {"category": "E_PERFORMANCE"}}}
        task["acceptance"]["promote"] = {"public_performance": {
            "metric": "latency_ratio", "direction": "min", "beats_incumbent": True, "min_relative_gain": 0.02}}
        atomic_json(project / "task.json", task)
        tools = json.loads((project / "tools.json").read_text())
        tools["public_performance"]["argv"] += ["--incumbent", "{incumbent}"]
        atomic_json(project / "tools.json", tools)
        self.campaign = Campaign.create(project, self.root / "c")
        # 1: the first accepted candidate (nothing to beat); 2: an identical copy that looks 10% faster across jobs
        # (its job ran under lighter load) but not in the same job; 3: a real 20% gain.
        self.first = judged(self.campaign, "inc", sequence=1, pairs={"latency_ratio": rows(0.5)}, accepted=True)
        self.copy = judged(self.campaign, "copy", sequence=2, incumbent="inc",
                           pairs={"latency_ratio": rows(0.45), "latency_ratio@incumbent": rows(1.0)})
        self.real = judged(self.campaign, "real", sequence=3, incumbent="inc",
                           pairs={"latency_ratio": rows(0.4), "latency_ratio@incumbent": rows(0.8)})


class DecisionTests(ReplayCase):
    def test_the_campaign_decided_as_expected(self):
        self.assertEqual(self.first["promotion"]["basis"], "no_incumbent")
        self.assertEqual(self.copy["category"], infra.NOT_PROMOTED)
        self.assertTrue(self.real["passed"])

    def test_every_rule_answers_the_question_the_acting_rule_faced(self):
        report = verdicts.replay(self.campaign.root)
        by_id = {row["candidate"]: row for row in report["decisions"]}
        self.assertTrue(by_id["inc"]["judged"])                    # promoted with nothing to compare
        self.assertIsNone(by_id["inc"]["rules"]["stored_point"]["promoted"])
        copy = by_id["copy"]["rules"]
        self.assertEqual(by_id["copy"]["acting"]["promoted"], False)
        self.assertTrue(copy["stored_point"]["promoted"])          # 0.45 < 0.5 * 0.98 across jobs
        self.assertTrue(copy["stored_gate_values"]["promoted"])
        self.assertTrue(copy["self_report"]["promoted"])
        self.assertFalse(copy["same_job_median"]["promoted"])
        self.assertFalse(copy["oak_same_job"]["promoted"])
        real = by_id["real"]["rules"]
        self.assertTrue(all(real[name]["promoted"] for name in report["rules"]))
        self.assertEqual(report["fidelity"], {"oak_same_job": {"decisions": 2, "agrees": 2, "mismatches": []}})
        self.assertEqual(report["summary"]["stored_point"]["differs_from_acting"], 1)
        self.assertEqual(report["summary"]["oak_same_job"]["differs_from_acting"], 0)

    def test_the_transplanted_rules_answer_on_the_same_decisions(self):
        report = verdicts.replay(self.campaign.root, rules=["stored_absolute_mean", "same_round_mean", "sequential_z"])
        by_id = {row["candidate"]: row["rules"] for row in report["decisions"]}
        # the identical copy: 10% faster in absolute terms across jobs, not faster in the same job
        self.assertTrue(by_id["copy"]["stored_absolute_mean"]["promoted"])
        self.assertFalse(by_id["copy"]["same_round_mean"]["promoted"])
        self.assertFalse(by_id["copy"]["sequential_z"]["promoted"])
        self.assertTrue(all(by_id["real"][name]["promoted"] for name in by_id["real"]))
        self.assertIn("Fluidstack", by_id["real"]["sequential_z"]["source"])

    def test_a_contradicted_record_is_flagged_and_not_used_as_an_incumbent(self):
        tamper(self.campaign, "inc", "latency_ratio", 0.9)
        report = verdicts.replay(self.campaign.root, rules=["stored_point", "oak_same_job"])
        by_id = {row["candidate"]: row for row in report["decisions"]}
        self.assertFalse(by_id["inc"]["record_ok"])
        self.assertIn("differs from its stage receipt", by_id["inc"]["record_reason"])
        self.assertIsNone(by_id["copy"]["rules"]["stored_point"]["promoted"])
        self.assertIn("contradicted", by_id["copy"]["rules"]["stored_point"]["reason"])
        self.assertFalse(by_id["copy"]["rules"]["oak_same_job"]["promoted"])   # same-job pairs are its own

    def test_delivery_choices_name_what_each_rule_would_hand_over(self):
        report = verdicts.replay(self.campaign.root, rules=["oak_same_job"])
        delivery = report["delivery"]
        self.assertIsNone(delivery["oak_delivered"])                 # nothing was delivered in this campaign
        self.assertEqual(delivery["visible_best"]["candidate"], "real")
        self.assertEqual(delivery["visible_best"]["of"], 3)
        self.assertEqual(delivery["latest_submitted"]["candidate"], "real")
        atomic_json(self.campaign.root / "audit.json", {"events": [{"event": "deliver", "candidate_id": "inc"}]})
        delivery = verdicts.replay(self.campaign.root, rules=["oak_same_job"])["delivery"]
        self.assertEqual(delivery["oak_delivered"]["candidate"], "inc")
        self.assertIsNone(delivery["oak_delivered"]["final_acceptance"])   # no evaluate receipt in this fixture

    def test_replay_writes_nothing_into_the_campaign(self):
        before = {str(p): digest(p) for p in self.campaign.root.rglob("*") if p.is_file()}
        verdicts.replay(self.campaign.root)
        after = {str(p): digest(p) for p in self.campaign.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_unknown_rules_and_bad_plugins_are_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown replay rule"):
            verdicts.replay(self.campaign.root, rules=["nope"])
        bad = self.root / "bad.py"
        bad.write_text("RULES = ['x']\n")
        with self.assertRaisesRegex(ValueError, "RULES"):
            verdicts.replay(self.campaign.root, plugin=bad)

    def test_a_plugin_rule_is_judged_alongside(self):
        plugin = self.root / "plugin.py"
        plugin.write_text("def never(point, context):\n    return False, {'note': 'refuses everything'}\n"
                          "RULES = {'never': never}\n")
        report = verdicts.replay(self.campaign.root, rules=["never", "oak_same_job"], plugin=plugin)
        self.assertEqual(report["summary"]["never"]["promoted"], 0)
        self.assertEqual(report["summary"]["never"]["differs_from_acting"], 2)


class LegacyRecordTests(ReplayCase):
    """Campaigns judged by v0.4.0 (cross-job, gate values) and v0.4.1 (no `basis`), as in the earlier agent studies."""

    def setUp(self):
        super().setUp()
        task = json.loads((self.campaign.root / "task.json").read_text())
        self.task = task

    def fresh(self, name, opt_out):
        project = self.root / ("p-" + name)
        infra.create_project(project, "operator_development", fixture=True)
        task = json.loads(json.dumps(self.task))
        if opt_out:
            task["acceptance"]["promote"]["public_performance"]["paired_with_incumbent"] = False
        atomic_json(project / "task.json", task)
        tools = json.loads((project / "tools.json").read_text())
        tools["public_performance"]["argv"] += ["--incumbent", "{incumbent}"]
        atomic_json(project / "tools.json", tools)
        return Campaign.create(project, self.root / ("c-" + name))

    def test_a_v040_campaign_gets_its_incumbents_inferred_and_its_rule_reproduced(self):
        campaign = self.fresh("v040", opt_out=True)
        judged(campaign, "a", sequence=1, pairs={"latency_ratio": rows(0.5)}, accepted=True, version="v0.4.0")
        judged(campaign, "b", sequence=2, pairs={"latency_ratio": rows(0.45)}, version="v0.4.0")
        judged(campaign, "c", sequence=3, pairs={"latency_ratio": rows(0.6)}, version="v0.4.0")
        report = verdicts.replay(campaign.root)
        by_id = {row["candidate"]: row for row in report["decisions"]}
        self.assertIsNone(by_id["a"]["acting"]["against"])
        for cid in ("b", "c"):
            self.assertEqual((by_id[cid]["acting"]["against"], by_id[cid]["acting"]["against_inferred"]), ("a", True))
        self.assertEqual(report["fidelity"]["stored_gate_values"], {"decisions": 2, "agrees": 2, "mismatches": []})

    def test_a_v041_same_job_record_without_basis_is_compared(self):
        campaign = self.fresh("v041", opt_out=False)
        judged(campaign, "a", sequence=1, pairs={"latency_ratio": rows(0.5)}, accepted=True, version="v0.4.1")
        judged(campaign, "b", sequence=2, incumbent="a", version="v0.4.1",
               pairs={"latency_ratio": rows(0.45), "latency_ratio@incumbent": rows(1.0)})
        report = verdicts.replay(campaign.root)
        row = {r["candidate"]: r for r in report["decisions"]}["b"]
        self.assertEqual((row["acting"]["against"], row["acting"]["against_inferred"]), ("a", False))
        self.assertEqual(report["fidelity"]["oak_same_job"], {"decisions": 1, "agrees": 1, "mismatches": []})


class CommandTests(ReplayCase):
    def test_infra_replay_prints_and_writes_the_report(self):
        out = self.root / "replay.json"
        env = {**os.environ, "PYTHONPATH": str(SRC)}
        done = subprocess.run([sys.executable, "-m", "oak_forge.cli", "infra", "replay", "--campaign",
                               str(self.campaign.root), "--rules", "stored_point,oak_same_job", "--out", str(out)],
                              capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        printed = json.loads(done.stdout)
        self.assertEqual(printed["rules"], ["stored_point", "oak_same_job"])
        self.assertEqual(json.loads(out.read_text())["fidelity"]["oak_same_job"]["agrees"], 2)


if __name__ == "__main__":
    unittest.main()
