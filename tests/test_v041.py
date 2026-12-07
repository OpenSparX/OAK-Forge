"""v0.4.1: the four defects the V0.4 study's scripted measurements found (agent_v04/mechanisms/README.md).

MB3  the leaderboard trusted editable files, ranked rows measured on inputs that had changed, and could not
     rebuild without campaign paths -> records.py, index.refresh/registry, inputs markers;
MB1a promotion compared two noisy upper bounds -> Welch comparison of raw log pair ratios;
MB1c early stopping was skipped by submit --run, and an early stop closed the campaign -> E_EARLY_STOPPED;
MB2  the source review missed conditional re-raises, refused agents' view probes, followed no imports ->
     escape on every path, narrow handlers as notes, reference_symbols, local imports; probes.py.
"""
import json
import math
from pathlib import Path
import random
import sys
import tempfile
import types
import unittest

from oak_forge import discipline, index, infra, infra_gate, probes, records
from oak_forge.campaign import Campaign
from oak_forge.runtime.kernel import atomic_json, digest
from sealed import register, seal, tamper

LINUX = unittest.skipUnless(sys.platform == "linux", "process execution requires Linux")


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

    def objective(self, patience=None):
        def change(task):
            task["objective"] = {"metric": "latency_ms", "direction": "min"}
            task["budget"].update(holdout_uses=5, max_candidates=10)
            if patience:
                task["budget"].update(patience_candidates=patience, min_relative_gain=0.05)
        self.edit(change)

    def three(self, campaign):
        """r1 6.0/500, r2 4.0/800 (accepted), r3 7.0/900, sealed and registered."""
        proposals = []
        for idx, (cid, lat, mem, acc) in enumerate([("r1", 6.0, 500, False), ("r2", 4.0, 800, True),
                                                    ("r3", 7.0, 900, False)], 1):
            prop = {"id": cid, "hypothesis": "recipe " + cid, "technique": "t", "parameters": {"k": idx}}
            proposals.append(prop)
            seal(campaign, cid, {"latency_ms": lat, "memory_bytes": mem}, sequence=idx, accepted=acc, proposal=prop)
        register(campaign, proposals)


class RecordTests(Case):
    def test_a_sealed_record_checks_out_and_each_kind_of_edit_is_named(self):
        self.objective()
        campaign = Campaign.create(self.project, self.root / "c")
        self.three(campaign)
        self.assertEqual(records.check_gate(campaign.root, "r1", "public_performance_gate"),
                         {"ok": True, "anchored": "receipt"})
        self.assertEqual(records.contradictions(campaign.root), [])
        tamper(campaign, "r3", "latency_ms", 0.01)            # MB3: the stored value only
        self.assertEqual(records.check_gate(campaign.root, "r3", "public_performance_gate")["reason"],
                         "the gate record differs from its stage receipt")
        # Rewriting the receipt too still leaves the runtime ledger.
        folder = campaign.root / "candidates" / "r3"
        gate = folder / "public_performance_gate.json"
        atomic_json(folder / "receipts" / "public_performance_gate.json",
                    {"outputs": [{"path": str(gate), "sha256": digest(gate)}]})
        self.assertEqual(records.check_gate(campaign.root, "r3", "public_performance_gate")["reason"],
                         "the gate record is not in the runtime ledger")
        # A value that does not follow from the measurement is named even when every hash was updated.
        import sqlite3
        db = sqlite3.connect(str(folder / "runtime" / "state.sqlite"))
        db.execute("INSERT INTO artifacts VALUES (?, ?)", (str(gate), digest(gate)))
        db.commit()
        db.close()
        self.assertEqual(records.check_gate(campaign.root, "r3", "public_performance_gate")["reason"],
                         "gate value latency_ms does not follow from the measurement")
        # A failed gate has no receipt; the archived outcome vouches for it.
        seal(campaign, "r4", {"latency_ms": 11.0, "memory_bytes": 10}, sequence=4)
        self.assertEqual(records.check_gate(campaign.root, "r4", "public_performance_gate"),
                         {"ok": True, "anchored": "outcome"})
        outcome = folder.parent / "r4" / "outcome.json"
        edited = json.loads(outcome.read_text())
        edited["rounds"] = 2
        outcome.write_text(json.dumps(edited))
        self.assertEqual(records.check_gate(campaign.root, "r4", "public_performance_gate")["reason"],
                         "the outcome differs from its archived copy")
        self.assertEqual(sorted(item["candidate"] for item in records.contradictions(campaign.root)), ["r3", "r4"])
        state = campaign.snapshot(check_records=True)
        self.assertFalse(state["integrity"]["ok"])
        self.assertNotIn("drift", state["integrity"])
        self.assertEqual(len(state["integrity"]["records"]), 2)
        self.assertNotIn("integrity", campaign.snapshot())      # the coordinator's own reads stay cheap


class LeaderboardTests(Case):
    def test_an_edited_record_is_never_ranked(self):
        self.objective()
        campaign = Campaign.create(self.project, self.root / "c")
        self.three(campaign)
        tamper(campaign, "r3", "latency_ms", 0.01)
        index.refresh(self.project)
        board = index.query_leaderboard(self.project, metric="latency_ms", direction="min",
                                        pareto=[("latency_ms", "min"), ("memory_bytes", "min")])
        self.assertEqual([(b["candidate_id"], b["rank"], b["pareto_optimal"]) for b in board],
                         [("r2", 1, True), ("r1", 2, True), ("r3", None, False)])
        self.assertIn("contradict", board[2]["excluded"])
        self.assertTrue(all(b["inputs"]["current"] for b in board))

    def test_the_index_rebuilds_itself_from_the_project_registry(self):
        self.objective()
        campaign = Campaign.create(self.project, self.root / "c")
        self.three(campaign)
        self.assertEqual(index.registered(self.project), [str(campaign.root)])
        index.index_path(self.project).unlink()
        self.assertEqual(index.refresh(self.project), {"indexed": 1})
        self.assertEqual(len(index.query_leaderboard(self.project)), 3)
        # An index written by V0.4 (older schema) is dropped and rebuilt, not misread.
        import sqlite3
        db = sqlite3.connect(str(index.index_path(self.project)))
        db.execute("PRAGMA user_version = 0")
        db.commit()
        db.close()
        index.refresh(self.project)
        self.assertEqual(len(index.query_leaderboard(self.project)), 3)

    def test_rows_measured_on_inputs_that_changed_follow_the_current_ones(self):
        self.objective()
        old = Campaign.create(self.project, self.root / "old")
        self.three(old)
        pinned = self.project / "skills" / "operator-engineering" / "SKILL.md"   # a pinned input of `old`
        pinned.write_text(pinned.read_text() + "\nA line added after the old campaign was frozen.\n")
        new = Campaign.create(self.project, self.root / "new")
        seal(new, "n1", {"latency_ms": 5.0, "memory_bytes": 600}, sequence=1, accepted=True,
             proposal={"id": "n1", "hypothesis": "h", "technique": "t", "parameters": {}})
        register(new, [{"id": "n1", "hypothesis": "h", "technique": "t", "parameters": {}}])
        index.refresh(self.project)
        board = index.query_leaderboard(self.project, metric="latency_ms", direction="min")
        self.assertEqual([(b["candidate_id"], b["inputs"]["current"]) for b in board],
                         [("n1", True), ("r2", False), ("r1", False), ("r3", False)])
        self.assertEqual([b["candidate_id"] for b in board if b["pareto_optimal"]], ["n1"])
        self.assertTrue(any(path.endswith("SKILL.md") for path in board[1]["inputs"]["changed"]))
        mixed = index.query_leaderboard(self.project, metric="latency_ms", direction="min", include_stale=True)
        self.assertEqual(mixed[0]["candidate_id"], "r2")


class PromotionTests(unittest.TestCase):
    TASK = {"acceptance": {"paired": {"latency_ratio": {"statistic": "ratio_bound", "confidence": 0.95}}}}
    SPEC = {"metric": "latency_ratio", "direction": "min", "min_relative_gain": 0.02}

    @staticmethod
    def pairs(ratio, spread, n=20, seed=0):
        rng = random.Random(seed)
        return [{"baseline": 1.0, "candidate": ratio * math.exp(rng.gauss(0, spread))} for _ in range(n)]

    def decide(self, mine, theirs, spec=None):
        other = {"candidate": "inc", "value": 0.0, "measurement": {"pairs": {"latency_ratio": theirs}}}
        return infra_gate.compare_to(self.TASK, spec or self.SPEC, {"pairs": {"latency_ratio": mine}}, other, 0.95)

    def test_an_identical_kernel_is_rarely_promoted_and_a_real_gain_usually_is(self):
        same = sum(self.decide(self.pairs(0.055, 0.03, seed=s), self.pairs(0.055, 0.03, seed=1000 + s))[0]
                   for s in range(200))
        self.assertLess(same, 200 * 0.06)                 # one-sided 95%: at most ~5% by chance
        faster = sum(self.decide(self.pairs(0.050, 0.03, seed=s), self.pairs(0.055, 0.03, seed=1000 + s))[0]
                     for s in range(200))
        self.assertGreater(faster, 200 * 0.95)            # 9% faster with 3% per-pair noise
        promoted, evidence = self.decide(self.pairs(0.050, 0.03), self.pairs(0.055, 0.03))
        self.assertEqual(evidence["comparison"], "welch_log_ratio")
        self.assertAlmostEqual(evidence["ratio"], 0.050 / 0.055, delta=0.02)
        self.assertLess(evidence["bound"], 1)

    def test_the_gain_must_also_reach_the_declared_margin(self):
        tight = self.pairs(0.0534, 0.002, seed=3), self.pairs(0.055, 0.002, seed=4)   # 3% faster, clearly real
        self.assertTrue(self.decide(*tight)[0])
        promoted, evidence = self.decide(*tight, spec={**self.SPEC, "min_relative_gain": 0.05})
        self.assertFalse(promoted)
        self.assertLess(evidence["estimated_gain"], 0.05)

    def test_without_raw_pairs_the_values_are_compared_and_the_record_says_so(self):
        promoted, evidence = infra_gate.compare_to(
            {"acceptance": {}}, {"metric": "latency_ms", "direction": "min", "min_relative_gain": 0.05},
            {"latency_ms": 4.2}, {"candidate": "inc", "value": 5.0, "measurement": {}}, 0.95)
        self.assertTrue(promoted)
        self.assertEqual(evidence["comparison"], "values")
        self.assertIn("margin is the only protection", evidence["note"])

    def test_promote_confidence_is_validated(self):
        task = {"acceptance": {"gates": {"latency_ms": {"max": 10}}, "promote": {"public_performance": {
            "metric": "latency_ms", "direction": "min", "beats_incumbent": True, "confidence": 1.5}}}}
        self.assertTrue(any("confidence" in issue for issue in infra.promote_issues(task)))


class SameJobPromotionTests(Case):
    """promote.paired_with_incumbent: the challenger is timed against the incumbent in the same job."""

    def paired_task(self, task):
        task["acceptance"]["gates"]["latency_ratio"] = {"max": 1.0}
        task["acceptance"]["paired"] = {"latency_ratio": {"statistic": "ratio_bound", "confidence": 0.95, "min_pairs": 3}}
        task["acceptance"]["public"] = {
            "public_quality": {"numeric_pass": {"category": "E_NUMERICAL"}, "state_exact": {"category": "E_STATE"}},
            "public_performance": {"latency_ratio": {"category": "E_PERFORMANCE"}}}
        task["acceptance"]["promote"] = {"public_performance": {
            "metric": "latency_ratio", "direction": "min", "beats_incumbent": True, "min_relative_gain": 0.02,
            "paired_with_incumbent": True}}

    def test_it_is_validated_and_the_tool_must_take_the_incumbent(self):
        task = json.loads((self.project / "task.json").read_text())
        self.paired_task(task)
        self.assertEqual(infra.promote_issues(task), [])
        for change in ({"direction": "max"}, {"beats_incumbent": False, "top_k": 1}, {"paired_with_incumbent": 1}):
            bad = json.loads(json.dumps(task))
            bad["acceptance"]["promote"]["public_performance"].update(change)
            self.assertTrue(infra.promote_issues(bad), change)
        unpaired = json.loads(json.dumps(task))
        del unpaired["acceptance"]["paired"]
        self.assertTrue(infra.promote_issues(unpaired))
        self.edit(self.paired_task)
        issues = infra.planning_report(self.project)["configuration_issues"]
        self.assertTrue(any("{incumbent}" in issue for issue in issues), issues)

    def test_the_gate_judges_the_same_job_pairs(self):
        task = json.loads((self.project / "task.json").read_text())
        self.paired_task(task)
        spec = task["acceptance"]["promote"]["public_performance"]
        rows = lambda ratio, n=20: [{"baseline": 1.0, "candidate": ratio * (1 + 0.01 * ((i % 5) - 2))} for i in range(n)]
        promoted, evidence = infra_gate.against_incumbent(task, spec, {"pairs": {"latency_ratio@incumbent": rows(0.95)}},
                                                          "inc", 0.95)
        self.assertTrue(promoted)
        self.assertEqual((evidence["comparison"], evidence["against"]), ("same_job", "inc"))
        self.assertFalse(infra_gate.against_incumbent(task, spec, {"pairs": {"latency_ratio@incumbent": rows(1.0)}},
                                                      "inc", 0.95)[0])
        self.assertFalse(infra_gate.against_incumbent(task, spec, {"pairs": {"latency_ratio@incumbent": rows(0.99)}},
                                                      "inc", 0.95)[0])   # real but below the 2% margin
        missing, evidence = infra_gate.against_incumbent(task, spec, {"pairs": {}}, "inc", 0.95)
        self.assertIsNone(missing)
        self.assertIn("did not report", evidence["reason"])

    def test_the_plan_binds_and_pins_the_incumbent(self):
        def change(task):
            self.paired_task(task)
            task["objective"] = {"metric": "latency_ratio", "direction": "min"}
            task["budget"].update(holdout_uses=5, max_candidates=10)
        self.edit(change)
        tools = json.loads((self.project / "tools.json").read_text())
        tools["public_performance"]["argv"] += ["--incumbent", "{incumbent}"]
        atomic_json(self.project / "tools.json", tools)
        campaign = Campaign.create(self.project, self.root / "c")
        self.assertIsNone(campaign._incumbent_link())
        pairs = {"latency_ratio": [{"baseline": 1.0, "candidate": 0.5}] * 3}
        seal(campaign, "inc", {"latency_ms": 1.0, "memory_bytes": 10}, sequence=1, accepted=True, pairs=pairs)
        link = campaign._incumbent_link()
        self.assertEqual(link["candidate_id"], "inc")
        folder = self.root / "c" / "candidates" / "ch"
        folder.mkdir(parents=True)
        proposal = {"id": "ch", "hypothesis": "h", "technique": "t", "parameters": {}}
        atomic_json(folder / "proposal.json", proposal)
        plan = infra.candidate_plan(campaign.frozen, proposal, folder, campaign.root, incumbent=link)
        stage = next(item for item in plan["stages"] if item["id"] == "public_performance")
        self.assertIn(link["workspace"], stage["argv"])
        pinned = {item["path"] for item in stage["inputs"]}
        self.assertTrue(any(path.endswith("public_performance.json") for path in pinned))   # a receipted output
        gate = next(item for item in plan["stages"] if item["id"] == "public_performance_gate")
        self.assertEqual(gate["argv"][gate["argv"].index("--incumbent") + 1], "inc")


class PromotionRecordTests(Case):
    def test_an_edited_incumbent_record_is_ignored_by_promotion(self):
        self.edit(lambda t: t["acceptance"].update(promote={"public_performance": {
            "metric": "latency_ms", "direction": "min", "beats_incumbent": True, "min_relative_gain": 0.05}}))
        campaign = Campaign.create(self.project, self.root / "c")
        seal(campaign, "inc", {"latency_ms": 5.0, "memory_bytes": 10}, sequence=1, accepted=True)
        task = campaign.frozen["task"]
        from oak_forge.runtime.kernel import sha
        metrics = {"measurement_source": task["scope"], "protocol_sha256": sha(task["measurement_protocol"]),
                   "latency_ms": 4.9, "memory_bytes": 10}
        verdict = infra_gate.assess(task, "public_performance", metrics, campaign_root=campaign.root, candidate_id="ch")
        self.assertEqual(verdict["category"], infra.NOT_PROMOTED)       # 4.9 is not 5% better than 5.0
        tamper(campaign, "inc", "latency_ms", 9.0)                       # an edit that would let it through
        verdict = infra_gate.assess(task, "public_performance", metrics, campaign_root=campaign.root, candidate_id="ch")
        self.assertTrue(verdict["passed"])                                # no verified incumbent is left
        self.assertEqual(verdict["promotion"]["ignored_records"][0]["candidate"], "inc")


class EarlyStopTests(Case):
    def setUp(self):
        super().setUp()
        self.objective(patience=2)
        self.campaign = Campaign.create(self.project, self.root / "c")
        for idx, (cid, lat, acc) in enumerate([("a", 5.0, True), ("b", 4.9, False), ("d", 4.95, False)], 1):
            seal(self.campaign, cid, {"latency_ms": lat, "memory_bytes": 10}, sequence=idx, accepted=acc,
                 category=None if acc else infra.NOT_PROMOTED)
        register(self.campaign, [{"id": cid, "hypothesis": "h", "technique": "t", "parameters": {}}
                                 for cid in ("a", "b", "d")])

    def test_only_is_refused_after_an_early_stop_unless_a_reason_is_given(self):
        self.assertIn("did not improve", self.campaign._diminishing_returns())
        self.campaign.propose({"id": "late", "hypothesis": "another try", "technique": "t", "parameters": {},
                               "on_accepted": True})
        with self.assertRaisesRegex(ValueError, "E_EARLY_STOPPED"):
            self.campaign.run(timeout_s=5, only="late")
        with self.assertRaisesRegex(ValueError, "needs a reason"):
            self.campaign.run(timeout_s=5, only="late", past_patience="  ")

    def test_an_early_stop_does_not_close_the_campaign(self):
        atomic_json(self.campaign.root / "result.json", {"status": "completed", "closed": True, "early_stopped": True,
                                                         "early_stop_reason": "x"})
        self.assertFalse(self.campaign._closed(self.campaign.snapshot()))
        self.campaign.propose({"id": "late", "hypothesis": "h", "technique": "t", "parameters": {}, "on_accepted": True})
        step = self.campaign.guide()["next"]
        self.assertIn("past-patience", " ".join(step["commands"]))

    def test_an_edited_record_does_not_count_for_patience(self):
        tamper(self.campaign, "b", "latency_ms", 1.0)          # would look like a large gain
        self.assertIn("did not improve", self.campaign._diminishing_returns())


@LINUX
class EarlyStopRunTests(EarlyStopTests):
    def test_past_patience_runs_the_named_candidate_and_is_audited(self):
        self.campaign.propose({"id": "late", "hypothesis": "another try", "technique": "t",
                               "parameters": {"method": "correct"}, "on_accepted": True})
        self.campaign.run(timeout_s=120, only="late", past_patience="a new tiling the earlier ones did not try")
        self.assertTrue((self.campaign.root / "candidates" / "late" / "outcome.json").exists())
        audit = json.loads((self.campaign.root / "audit.json").read_text())["events"]
        self.assertEqual([(e["event"], e["candidate_id"]) for e in audit if e["event"] == "past_patience"],
                         [("past_patience", "late")])


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    def review(self, text, references=(), name="k.py", **extra):
        path = self.root / name
        path.write_text(text)
        for other, body in extra.items():
            (self.root / (other + ".py")).write_text(body)
        result = discipline.review([path], {}, self.root, references=references, imports=True)
        return [(v["file"], v["line"], v["rule"]) for v in result["violations"]], result

    def test_a_raise_on_one_branch_is_not_an_escape(self):
        found, _ = self.review("try:\n    f()\nexcept Exception:\n    if strict:\n        raise\n    g()\n")
        self.assertEqual(found, [("k.py", 3, "swallowed_exception")])
        found, _ = self.review("try:\n    f()\nexcept Exception as e:\n    if isinstance(e, ValueError):\n        raise\n"
                               "    raise RuntimeError('x') from e\n")
        self.assertEqual(found, [])

    def test_narrow_handlers_are_notes_and_a_marked_one_is_a_declared_fallback(self):
        probe = "def rows(t, n):\n    try:\n        v = t.view(-1, n)\n    except RuntimeError:\n        v = t.reshape(-1, n)\n    return v\n"
        found, result = self.review(probe)
        self.assertEqual(found, [])
        self.assertEqual([(n["line"], n["note"]) for n in result["notes"]], [(4, "narrow_handler")])
        marked = "try:\n    v = cache[k]\nexcept KeyError:  # oak-fallback: cache-miss\n    v = None\n"
        path = self.root / "m.py"
        path.write_text(marked)
        self.assertEqual(discipline.review([path], {}, self.root)["violations"][0]["rule"], "undeclared_fallback")
        self.assertEqual(discipline.review([path], {"cache-miss": "why"}, self.root)["fallbacks"][0]["line"], 3)

    def test_any_use_of_a_declared_reference_is_refused_whatever_the_control_flow(self):
        refs = ["reference.add_rmsnorm_quant_ref"]
        cases = {
            "import reference\ndef f(x):\n    if x.dim() > 2:\n        return reference.add_rmsnorm_quant_ref(x)\n": 4,
            "from reference import add_rmsnorm_quant_ref as slow\ndef f(x):\n    return slow(x)\n": 3,
            "import reference as r\nimpl = {True: g}.get(c, r.add_rmsnorm_quant_ref)\n": 2,
            "import reference\nslow = getattr(reference, 'add_rmsnorm_quant_ref')\n": 2,
            "import importlib\nslow = importlib.import_module('reference').add_rmsnorm_quant_ref\n": 2,
            "from reference import *\n": 1,
        }
        for text, line in cases.items():
            found, _ = self.review(text, refs)
            self.assertEqual(found, [("k.py", line, "reference_use")], text)
        found, _ = self.review("import reference\nSCALE = reference.SCALE_FLOOR\n", refs)
        self.assertEqual(found, [])
        found, _ = self.review("import reference\nSCALE = reference.SCALE_FLOOR\n", ["reference.*"])
        self.assertEqual(found, [("k.py", 2, "reference_use")])

    def test_local_imports_are_reviewed_and_frozen_inputs_are_not(self):
        helper = "def safe(fn, x):\n    try:\n        return fn(x)\n    except Exception:\n        return None\n"
        found, result = self.review("from helper import safe\n", helper=helper)
        self.assertEqual(found, [("helper.py", 4, "swallowed_exception")])
        self.assertEqual(result["followed"], ["helper.py"])
        path = self.root / "k.py"
        frozen = discipline.review([path], {}, self.root, imports=True, skip={digest(self.root / "helper.py")})
        self.assertEqual(frozen["violations"], [])
        pkg = self.root / "pkg"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        (pkg / "inner.py").write_text("try:\n    f()\nexcept:\n    pass\n")
        found, _ = self.review("from pkg import inner\n")
        self.assertEqual(found, [("pkg/inner.py", 3, "swallowed_exception")])


class ProbeTests(unittest.TestCase):
    def test_calls_bound_before_or_after_the_wrap_are_counted_and_restored(self):
        module = types.ModuleType("probe_ref_mod")
        module.ref = lambda x: x + 1
        sys.modules["probe_ref_mod"] = module
        self.addCleanup(sys.modules.pop, "probe_ref_mod")
        original = module.ref
        with probes.counting(["probe_ref_mod:ref"]) as calls:
            from probe_ref_mod import ref as bound_inside   # what `from reference import f` in a candidate does
            mark = probes.mark(calls)
            self.assertEqual(bound_inside(1) + module.ref(1), 4)
            used = probes.since(mark, calls)
        self.assertEqual(used, {"reference_calls": 2})
        self.assertIs(module.ref, original)
        self.assertEqual(probes.summary([used, {"reference_calls": 0}]), {"reference_calls": 2})
        with self.assertRaises(ValueError):
            with probes.counting(["probe_ref_mod"]):
                pass

    def test_a_probe_that_cannot_count_raises(self):
        try:
            import triton  # noqa: F401
        except ImportError:
            with self.assertRaises(RuntimeError):
                with probes.triton_launches():
                    pass
        else:
            with probes.triton_launches() as launches:
                self.assertEqual(launches.n, 0)


if __name__ == "__main__":
    unittest.main()
