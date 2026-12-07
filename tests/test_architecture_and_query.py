"""Tests for v0.4.0: tiered funnel promotion, submission discipline & param_diff, and Pareto leaderboard."""
import ast
import json
from pathlib import Path
import tempfile
import unittest

from oak_forge import briefing, catalog, index, infra, infra_gate
from oak_forge.campaign import Campaign
from sealed import register, seal


def _make_fixture_project(root: Path, *, discipline_cfg=None, promote_cfg=None, patience=None):
    proj = root / "project"
    infra.create_project(proj, "operator_development", fixture=True)
    task_path = proj / "task.json"
    task = json.loads(task_path.read_text())
    if discipline_cfg is not None:
        task["discipline"] = discipline_cfg
    if promote_cfg is not None:
        task["acceptance"]["promote"] = promote_cfg
    if patience is not None:
        task["objective"] = {"metric": "latency_ms", "direction": "min"}
        task["budget"]["holdout_uses"] = 5
        task["budget"]["patience_candidates"] = patience
        task["budget"]["min_relative_gain"] = 0.05
    task_path.write_text(json.dumps(task, indent=2) + "\n")
    return proj


class ArchitectureAndQueryTests(unittest.TestCase):
    def test_workflow_has_no_upward_imports(self):
        src_path = Path(__file__).resolve().parents[1] / "src" / "oak_forge" / "workflow.py"
        tree = ast.parse(src_path.read_text())
        forbidden = []
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in ("infra", "infra_gate", "campaign"):
                forbidden.append(node.module)
        self.assertEqual(forbidden, [])

    def test_catalog_accepts_arbitrary_target_and_workload_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skill_dir = root / "skills" / "cuda-kernel"
            skill_dir.mkdir(parents=True)
            (skill_dir / "SKILL.md").write_text("---\nname: cuda-kernel\ndescription: CUDA kernel guide\n---\nBody\n")
            (skill_dir / "oak-skill.json").write_text(json.dumps({
                "schema_version": 1,
                "applies_to": {"kind": ["operator_development"], "target.gpu_arch": ["sm_80"],
                               "workload.op_type": ["rmsnorm"]},
                "phases": ["implement"],
            }))
            task = {"kind": "operator_development", "scope": "target_device",
                    "target": {"backend": "cuda", "gpu_arch": "sm_80"},
                    "workload": {"op_type": "rmsnorm"}}
            selected = catalog.select([str(root / "skills")], task)
            self.assertEqual([s["name"] for s in selected["selected"]], ["cuda-kernel"])

            (skill_dir / "oak-skill.json").write_text(json.dumps({
                "schema_version": 1,
                "applies_to": {"unknown_ns.field": ["x"]},
                "phases": ["implement"],
            }))
            with self.assertRaises(ValueError):
                catalog.select([str(root / "skills")], task)

    def test_submit_discipline_review_and_recipe_param_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = _make_fixture_project(root, discipline_cfg={
                "fallbacks": {"probe_ok": "probe optional library"},
                "glossary": {},
                "require_submission_sources": True,
            })
            camp = Campaign.create(proj, root / "camp1")
            artifact = root / "candidate.json"
            artifact.write_text('{"x": 1}\n')
            bad_src = root / "bad_method.py"
            bad_src.write_text("def run():\n    try:\n        return 1\n    except Exception:\n        return 0\n")
            good_src = root / "good_method.py"
            good_src.write_text(
                "def run():\n    try:\n        return 1\n"
                "    except Exception:  # oak-fallback: probe_ok\n        return 0\n"
            )

            with self.assertRaisesRegex(ValueError, "require_submission_sources"):
                camp.submit("sub-nosrc", "implement", {"implementation": str(artifact)},
                            hypothesis="submitted without source")

            with self.assertRaisesRegex(ValueError, "coding discipline"):
                camp.submit("sub-bad", "implement", {"implementation": str(artifact)},
                            hypothesis="submitted bad source", sources=[str(bad_src)])

            res = camp.submit("sub-good", "implement", {"implementation": str(artifact)},
                              hypothesis="submitted clean source", sources=[str(good_src)],
                              parameters={"damp": 0.02, "group_size": 128}, diff_from="baseline")
            self.assertTrue(res["submission"]["discipline_review"]["passed"])

            diff = briefing.compute_param_diff({"damp": 0.02, "group_size": 128}, {"method": "bad", "damp": 0.01})
            self.assertEqual(diff["damp"], {"from": 0.01, "to": 0.02})
            self.assertEqual(diff["group_size"], {"from": None, "to": 128})
            self.assertEqual(diff["method"], {"from": "bad", "to": None})

    def test_tiered_funnel_promotion_and_early_stopping(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = _make_fixture_project(
                root,
                promote_cfg={
                    "public_performance": {
                        "metric": "latency_ms",
                        "direction": "min",
                        "top_k": 2,
                        "beats_incumbent": True,
                        "min_relative_gain": 0.05,
                    }
                },
                patience=2,
            )
            self.assertEqual(infra.planning_report(proj)["configuration_issues"], [])
            camp = Campaign.create(proj, root / "camp_funnel")
            task = camp.frozen["task"]

            # Seed two closed candidates in camp_funnel/candidates: c1 (accepted, latency=5.0), c2 (latency=4.5).
            # V0.4.1 counts only records the framework's receipts vouch for, so they are written as it writes them.
            for idx, (cid, lat, acc) in enumerate([("c1", 5.0, True), ("c2", 4.5, False)], 1):
                seal(camp, cid, {"latency_ms": lat, "memory_bytes": 1024}, sequence=idx, accepted=acc,
                     proposal={"id": cid, "hypothesis": f"h-{cid}", "technique": "ptq", "parameters": {"step": idx}})

            # Candidate c3 with latency=4.9 passes absolute max=10.0, but fails top_k=2 cutoff (5.0 * 0.95 = 4.75)
            from oak_forge.runtime.kernel import sha
            metrics_c3 = {
                "measurement_source": task["scope"],
                "protocol_sha256": sha(task["measurement_protocol"]),
                "latency_ms": 4.9,
                "memory_bytes": 1024,
            }
            verdict_c3 = infra_gate.assess(task, "public_performance", metrics_c3,
                                           campaign_root=camp.root, candidate_id="c3")
            self.assertFalse(verdict_c3["passed"])
            self.assertEqual(verdict_c3["category"], infra.NOT_PROMOTED)

            # Candidate c4 with latency=4.2 beats both top_2 and incumbent 5.0 by >5% -> promoted!
            metrics_c4 = {**metrics_c3, "latency_ms": 4.2}
            verdict_c4 = infra_gate.assess(task, "public_performance", metrics_c4,
                                           campaign_root=camp.root, candidate_id="c4")
            self.assertTrue(verdict_c4["passed"])
            self.assertTrue(verdict_c4["promotion"]["promoted"])

            # Add one more stagnant candidate c3 (4.9) so last 2 (4.5 is >5% better than 5.0; add c3=4.9 and c5=4.8 vs best_before=4.5)
            for idx, (cid, lat) in enumerate([("c3", 4.9), ("c5", 4.8)], 3):
                seal(camp, cid, {"latency_ms": lat, "memory_bytes": 1024}, sequence=idx, category=infra.NOT_PROMOTED,
                     proposal={"id": cid, "hypothesis": f"h-{cid}", "technique": "ptq", "parameters": {"step": idx}})
            early_reason = camp._diminishing_returns()
            self.assertIsNotNone(early_reason)
            self.assertIn("latency_ms", early_reason)

    def test_project_subtask_and_pareto_leaderboard_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = _make_fixture_project(root, patience=2)
            c1 = Campaign.create(proj, root / "camp1")

            # Seed three measured candidates in camp1 to verify Pareto frontier & param_diff indexing:
            # r1: latency=6.0, memory=500 (Pareto optimal: lowest memory)
            # r2: latency=4.0, memory=800 (Pareto optimal: lowest latency, accepted)
            # r3: latency=7.0, memory=900 (Dominated by both r1 and r2 -> pareto_optimal=False)
            registry = {"proposals": []}
            for idx, (cid, lat, mem, acc, damp) in enumerate([
                ("r1", 6.0, 500, False, 0.01),
                ("r2", 4.0, 800, True, 0.02),
                ("r3", 7.0, 900, False, 0.05),
            ], 1):
                prop = {"id": cid, "hypothesis": f"recipe {cid}", "technique": "qda_ptq",
                        "parameters": {"damp": damp, "bits": 4}}
                registry["proposals"].append(prop)
                seal(c1, cid, {"latency_ms": lat, "memory_bytes": mem}, sequence=idx, accepted=acc, proposal=prop)
            register(c1, registry["proposals"])
            c1.note("finding", "Hadamard rotation + damp=0.02 minimizes KL without loop", candidate="r2")
            index.index_campaign(c1, proj)

            board = index.query_leaderboard(
                proj, metric="latency_ms", direction="min",
                pareto=[("latency_ms", "min"), ("memory_bytes", "min")],
            )
            self.assertEqual([b["candidate_id"] for b in board], ["r2", "r1", "r3"])
            pareto_map = {b["candidate_id"]: b["pareto_optimal"] for b in board}
            self.assertEqual(pareto_map, {"r2": True, "r1": True, "r3": False})
            self.assertEqual(board[0]["param_diff"], {"damp": {"from": 0.01, "to": 0.02}})

            notes = index.query_notes(proj, kind="finding", open_only=True, text="Hadamard")
            self.assertEqual(len(notes), 1)


if __name__ == "__main__":
    unittest.main()
