"""Swallowed errors, declared fallbacks, negative tests and undefined terms."""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

from oak_forge import discipline, infra
from oak_forge.campaign import Campaign
from oak_forge.runtime.kernel import Kernel, alive, atomic_json

LINUX = unittest.skipUnless(sys.platform == "linux", "process execution requires Linux")

SLOPPY = """def total(values):
    try:
        return sum(values)
    except Exception:
        return 0
"""
CLEAN = """CACHE = {}


def total(values):
    try:
        return CACHE[tuple(values)]
    except KeyError:  # oak-fallback: cache-miss
        pass
    return sum(values)
"""
# A project tool around the fixture. Its implement phase stands in for a coding Worker that
# first writes the way coding Agents tend to, then corrects itself from the gate's feedback.
# With --reference it is a measuring tool being fed a reference that is not there.
PROJECT_TOOL = """import json, runpy, sys
from pathlib import Path
phase, workspace = sys.argv[1], Path(sys.argv[2])
project = Path(__file__).resolve().parent
if "--reference" in sys.argv:
    reference = Path(sys.argv[sys.argv.index("--reference") + 1])
    if not reference.exists():
        if (project / "strict").exists():
            print("reference missing: " + str(reference), file=sys.stderr)
            sys.exit(2)
        sys.exit(0)  # the lenient tool carries on with a default
sys.argv = ["fixture", phase, "--workspace", str(workspace)]
runpy.run_module("oak_forge.infra_fixture", run_name="__main__")
if phase == "implement":
    from oak_forge.worker import WorkerContext
    told = [entry for entry in WorkerContext.from_environment().handoff().get("retries", [])
            if (entry.get("evidence") or {}).get("category") == "E_DISCIPLINE"]
    if told:
        feedback = json.loads(Path(told[-1]["evidence"]["public_feedback"]["path"]).read_text())
        assert {item["rule"] for item in feedback["violations"]} == {"swallowed_exception", "undefined_term"}, feedback
    clean = bool(told) or (project / "fixed").exists()
    (workspace / "kernel").mkdir(exist_ok=True)
    (workspace / "kernel" / "sum.py").write_text(%r if clean else %r)
    path = workspace / "implementation.json"
    value = json.loads(path.read_text())
    value["sources"] = ["kernel"]
    value["report"] = ({"changed": "把求和改成带缓存的精确整数累加", "expected": "结果不变，重复输入更快",
                        "unverified": ["没有在真实加速器上测过"]} if clean else
                       {"changed": "用 W4PC 重写求和", "expected": "更快", "unverified": []})
    path.write_text(json.dumps(value))
""" % (CLEAN, SLOPPY)


class TempCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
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
            print("Discipline test workspace retained: " + str(self.root), file=sys.stderr)
            return
        self.temp.cleanup()

    def edit(self, name, mutate):
        path = self.project / name
        value = json.loads(path.read_text())
        mutate(value)
        atomic_json(path, value)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def rules(self, name, text, fallbacks=()):
        result = discipline.review([self.write(name, text)], dict.fromkeys(fallbacks, "allowed"), self.root)
        return [(item["line"], item["rule"]) for item in result["violations"]], result["fallbacks"]

    def disciplined(self, **tools):
        """The fixture project with discipline declared and the project tool on the named phases."""
        (self.project / "project_tool.py").write_text(PROJECT_TOOL)
        self.edit("task.json", lambda t: t.update(discipline={
            "fallbacks": {"cache-miss": "a value that is not cached yet is computed"}, "glossary": {}}))
        self.edit("tools.json", lambda t: t.update({phase: {
            "argv": ["{python}", "{project}/project_tool.py", phase, "{workspace}"],
            "inputs": [{"path": "project_tool.py"}], **extra} for phase, extra in {"implement": {}, **tools}.items()}))
        self.edit("hypotheses.json", lambda p: (p[0]["parameters"].update(method="correct"), p.pop()))

    def candidate(self, campaign, name="baseline"):
        return next(c for c in campaign.digest()["candidates"] if c["candidate_id"] == name)


class ScanTests(TempCase):
    def test_python_errors_that_vanish_are_found(self):
        found, _ = self.rules("a.py", "\n".join([
            "import os, subprocess, sys",
            "from contextlib import suppress",
            "try:",
            "    load()",
            "except Exception as error:",            # 5: broad, carries on
            "    print(error)",
            "try:",
            "    load()",
            "except:",                               # 9: bare
            "    pass",
            "try:",
            "    load()",
            "except KeyError:",                      # 13: narrow: a note, not a finding (V0.4.1)
            "    pass",
            "with suppress(OSError):",               # 15: narrow as well
            "    load()",
            "subprocess.run(['make'])",              # 17: exit status never looked at
            "os.system('adb push model')",           # 18
            "try:",
            "    load()",
            "except Exception:",                     # 21: a raise inside a nested function does not run here
            "    def later():",
            "        raise ValueError('x')",
            ""]))
        self.assertEqual(found, [(5, "swallowed_exception"), (9, "swallowed_exception"),
                                 (17, "ignored_exit_status"), (18, "ignored_exit_status"),
                                 (21, "swallowed_exception")])

    def test_python_errors_that_still_fail_the_stage_are_not_flagged(self):
        found, _ = self.rules("b.py", "\n".join([
            "import subprocess, sys",
            "try:",
            "    load()",
            "except Exception as error:",
            "    log(error)",
            "    raise",
            "try:",
            "    load()",
            "except BaseException:",
            "    sys.exit(3)",
            "try:",
            "    value = table[key]",
            "except KeyError:",                      # a narrow handler that does something is the author's call
            "    value = compute(key)",
            "subprocess.run(['make'], check=True)",
            "done = subprocess.run(['make'])",       # kept, so it can be inspected
            ""]))
        self.assertEqual(found, [])

    def test_a_file_that_cannot_be_parsed_is_not_assumed_clean(self):
        self.assertEqual(self.rules("c.py", "def broken(:\n    pass\n")[0], [(1, "unparseable")])

    def test_shell_and_c_sources(self):
        shell, _ = self.rules("run.sh", "set -e\nmake || true\nset +e\nmake || exit 1\n# make || true\nadb shell ls || :\n")
        self.assertEqual(shell, [(2, "ignored_exit_status"), (3, "errors_disabled"), (6, "ignored_exit_status")])
        native, _ = self.rules("op.cc", "void a() {\n  try { run(); }\n  catch (...) { count++; }\n}\n"
                                        "void b() {\n  try { run(); }\n  catch (...) { log(); throw; }\n}\n")
        self.assertEqual(native, [(3, "swallowed_exception")])

    def test_a_fallback_is_allowed_only_when_marked_with_a_declared_id(self):
        source = "\n".join([
            "try:",
            "    value = cache[key]",
            "except KeyError:  # oak-fallback: cache-miss",      # 3: marked on the line itself
            "    pass",
            "try:",
            "    run_on_npu()",
            "# oak-fallback: cpu-op",                             # marked on the line above
            "except Exception:",                                  # 8
            "    run_on_cpu()",
            ""])
        found, declared = self.rules("d.py", source, fallbacks=["cache-miss"])
        self.assertEqual(found, [(8, "undeclared_fallback")])
        self.assertEqual([(item["line"], item["fallback"]) for item in declared], [(3, "cache-miss")])
        found, declared = self.rules("d.py", source, fallbacks=["cache-miss", "cpu-op"])
        self.assertEqual((found, [(item["line"], item["fallback"]) for item in declared]),
                         ([], [(3, "cache-miss"), (8, "cpu-op")]))
        # A marker further away than the line above is not attached to anything.
        self.assertEqual(self.rules("e.py", "# oak-fallback: cpu-op\n\ntry:\n    run()\nexcept Exception:\n    pass\n",
                                    fallbacks=["cpu-op"])[0], [(5, "swallowed_exception")])

    def test_review_reads_directories_and_names_files_relative_to_the_root(self):
        self.write("tree/kernel/sum.py", SLOPPY)
        self.write("tree/kernel/notes.md", "except Exception: pass")
        result = discipline.review([self.root / "tree"], {}, self.root)
        self.assertEqual((result["files"], [(v["file"], v["line"]) for v in result["violations"]]),
                         (["tree/kernel/sum.py"], [("tree/kernel/sum.py", 4)]))


class TermTests(TempCase):
    def test_coined_looking_terms_need_a_definition(self):
        text = "把 W4PC 的 Swi 栅格换成 u8，延迟从 10ms 降到 8ms，只在 CPU 上测过"
        # Swi is not caught: it is spelled like a word. The check is a spelling heuristic, not a dictionary.
        self.assertEqual(discipline.undefined_terms(text, {}), ["W4PC", "u8"])
        self.assertEqual(discipline.undefined_terms(text, {"W4PC": "每通道 4 比特权重", "u8": "无符号 8 位整数"}), [])
        self.assertEqual(discipline.undefined_terms("把 W4PC（每通道 4 比特权重）换成 u8 (无符号 8 位整数)", {}), [])
        self.assertEqual(discipline.undefined_terms("tune top_k and maxTokens for RoPE", {}, known={"top_k"}),
                         ["maxTokens", "RoPE"])
        # From a real project. A call is not a definition, and a word nobody can pronounce is an
        # abbreviation; Swi and absmax are spelled like words and get through.
        real = "The delivered Swf = Half_up(absmax/889) is already the best per-tensor constant; Swi stays 8 ms faster vs it"
        self.assertEqual(discipline.undefined_terms(real, {}), ["Swf", "Half_up"])
        self.assertEqual(discipline.undefined_terms("Swf (the per-tensor scale) and Half_up (round up to half precision)", {}), [])

    def test_the_change_report_has_fixed_short_fields(self):
        rules = lambda report, glossary={}: [(v["rule"], v.get("field")) for v in discipline.report_violations(report, glossary)]
        good = {"changed": "把求和改成精确整数累加", "expected": "结果不变", "unverified": []}
        self.assertEqual(rules(good), [])
        self.assertEqual(rules(None), [("report_missing", None)])
        self.assertEqual(rules({**good, "expected": ""}), [("report_field", "expected")])
        self.assertEqual(rules({**good, "changed": "x" * 401}), [("report_field", "changed")])
        self.assertEqual(rules({"changed": "a", "expected": "b"}), [("report_field", "unverified")])
        self.assertEqual(rules({**good, "unverified": ["QNN 路径没测"]}), [("undefined_term", "unverified")])
        self.assertEqual(rules({**good, "unverified": ["QNN 路径没测"]}, None), [])   # no glossary, no term check

    def test_discipline_declarations_fail_closed(self):
        issues = lambda value: discipline.config_issues(value)
        self.assertEqual(issues({"fallbacks": {"cache-miss": "why"}, "glossary": {"KV": "键值缓存"}, "report": False}), [])
        self.assertEqual(issues({}), [])
        self.assertTrue(issues({"mode": "strict"}))
        self.assertTrue(issues({"fallbacks": ["cache-miss"]}))
        self.assertTrue(issues({"fallbacks": {"bad id": "why"}}))
        self.assertTrue(issues({"fallbacks": {"cache-miss": ""}}))
        self.assertTrue(issues({"glossary": {"KV": 1}}))
        self.assertTrue(issues({"report": "yes"}))
        self.edit("task.json", lambda t: t.update(discipline={"mode": "strict"}))
        self.assertIn("discipline takes fallbacks, glossary, report, require_submission_sources and reference_symbols",
                      infra.planning_report(self.project)["configuration_issues"])
        self.assertEqual(issues({"reference_symbols": ["reference.add_rmsnorm_quant_ref", "kit.ref.*"]}), [])
        for bad in (["reference add"], "reference.f", [3], ["reference.*.f"]):
            self.assertTrue(issues({"reference_symbols": bad}), bad)


class CanaryTests(TempCase):
    def run_canary(self, code, **options):
        result = self.root / "canary.json"
        refused = discipline.canary([sys.executable, "-c", code], result, "public_quality", **options)
        return refused, json.loads(result.read_text())

    def test_a_tool_must_refuse_a_broken_input(self):
        refused, record = self.run_canary("import sys; print('reference missing', file=sys.stderr); sys.exit(2)")
        self.assertEqual((refused, record["exit_code"], record["stderr_tail"].strip()), (True, 2, "reference missing"))
        refused, record = self.run_canary("print('carried on with a default')")
        self.assertEqual((refused, record["exit_code"], record["refused"]), (False, 0, False))

    def test_an_unrelated_crash_is_not_the_right_refusal(self):
        crash = "import sys; print('ModuleNotFoundError: numpy', file=sys.stderr); sys.exit(1)"
        self.assertFalse(self.run_canary(crash, expect="reference missing")[0])
        self.assertTrue(self.run_canary(crash.replace("ModuleNotFoundError: numpy", "reference missing: x"),
                                        expect="reference missing")[0])

    def test_the_scratch_directory_exists_before_the_tool_runs(self):
        scratch = self.root / "scratch" / "public_quality"
        code = "import sys; from pathlib import Path; sys.exit(0 if Path(%r).is_dir() else 5)" % str(scratch)
        self.assertEqual(self.run_canary(code, scratch=scratch)[1]["exit_code"], 0)


class ContractTests(TempCase):
    def issues(self):
        return infra.planning_report(self.project)["configuration_issues"]

    def test_plan_reviews_the_projects_own_measuring_tools(self):
        self.disciplined()
        self.assertEqual(self.issues(), [])
        (self.project / "tools").mkdir()
        (self.project / "tools/measure.py").write_text(SLOPPY)
        self.edit("tools.json", lambda t: t["public_quality"].update(inputs=[{"path": "tools/measure.py"}]))
        self.assertEqual(self.issues(), ["undeclared error handling in a registered tool: tools/measure.py:4 swallowed_exception"])
        # The finding says what to do: fixing a tool before freezing is expected, not a reason to stop.
        report = infra.planning_report(self.project)
        self.assertEqual(report["remedies"], [infra.TOOL_REVIEW_REMEDY])
        self.assertIn("oak-fallback", report["remedies"][0])
        with self.assertRaisesRegex(ValueError, "tools/measure.py:4"):
            Campaign.create(self.project, self.root / "refused")
        (self.project / "tools/measure.py").write_text(SLOPPY.replace("except Exception:", "except Exception:  # oak-fallback: no-such-id"))
        self.assertEqual(self.issues(), ["undeclared error handling in a registered tool: tools/measure.py:4 undeclared_fallback"])
        (self.project / "tools/measure.py").write_text(CLEAN)
        report = infra.planning_report(self.project)
        self.assertTrue(report["ready"], report)
        self.assertEqual([(item["file"], item["line"], item["fallback"]) for item in report["discipline"]["declared_fallbacks_in_use"]],
                         [("tools/measure.py", 7, "cache-miss")])
        self.assertEqual(report["discipline"]["reviewed_files"], ["project_tool.py", "tools/measure.py"])
        campaign = Campaign.create(self.project, self.root / "campaign")
        self.assertEqual(campaign.digest()["target"]["discipline"]["tool_fallbacks_in_use"][0]["fallback"], "cache-miss")

    def test_a_script_named_only_in_a_tool_command_is_reviewed_too(self):
        self.disciplined()
        (self.project / "deploy.sh").write_text("adb push model /data || true\n")
        self.edit("tools.json", lambda t: t.update(deploy={"argv": ["bash", "{project}/deploy.sh", "{workspace}"]}))
        self.assertEqual(self.issues(), ["undeclared error handling in a registered tool: deploy.sh:1 ignored_exit_status"])

    def test_without_a_discipline_section_nothing_is_reviewed(self):
        (self.project / "measure.py").write_text(SLOPPY)
        self.edit("tools.json", lambda t: t["public_quality"].update(inputs=[{"path": "measure.py"}]))
        report = infra.planning_report(self.project)
        self.assertTrue(report["ready"], report)
        self.assertNotIn("discipline", report)
        stages = [s["id"] for s in infra.candidate_plan(*self.frozen_candidate())["stages"]]
        self.assertNotIn("implement_gate", stages)

    def frozen_candidate(self):
        campaign = Campaign.create(self.project, self.root / "campaign")
        folder = campaign.root / "candidates" / "baseline"
        folder.mkdir(parents=True)
        proposal = campaign.proposals()[0]
        atomic_json(folder / "proposal.json", proposal)
        return campaign.frozen, proposal, folder, campaign.root

    def test_hypotheses_use_defined_terms(self):
        self.disciplined()
        self.edit("hypotheses.json", lambda p: p[0].update(hypothesis="Fold the RoPE table into W4PC weights"))
        self.assertEqual(self.issues(), ["hypothesis baseline uses undefined terms (RoPE, W4PC): add them to "
                                         "discipline.glossary or write TERM (meaning)"])
        self.edit("task.json", lambda t: t["discipline"]["glossary"].update(RoPE="rotary position embedding"))
        self.edit("hypotheses.json", lambda p: p[0].update(
            hypothesis="Fold the RoPE table into W4PC (per-channel 4-bit weights) on the fixture-v1 CPU-fixture"))
        self.assertEqual(self.issues(), [])                      # glossary, defined in place, and the task's own names
        # The workload description is prose: a term used there is not thereby defined.
        self.edit("task.json", lambda t: t["workload"].update(precision="W4 weights, KV8 cache"))
        self.edit("hypotheses.json", lambda p: p[0].update(hypothesis="Keep the KV8 cache scales as delivered"))
        self.assertEqual(self.issues(), ["hypothesis baseline uses undefined terms (KV8): add them to "
                                         "discipline.glossary or write TERM (meaning)"])
        self.edit("hypotheses.json", lambda p: p[0].update(hypothesis="Keep the cache scales as delivered"))
        campaign = Campaign.create(self.project, self.root / "campaign")
        later = {"id": "kv-cache", "hypothesis": "Reuse the KV cache across turns", "technique": "cache_reuse",
                 "parameters": {}, "on_failure": ["E_PERFORMANCE"]}
        with self.assertRaisesRegex(ValueError, "undefined terms \\(KV\\)"):
            campaign.propose(later)
        campaign.propose({**later, "hypothesis": "Reuse the KV (key/value attention state) cache; technique cache_reuse"})
        self.assertEqual(campaign.proposals()[-1]["id"], "kv-cache")
        self.assertEqual(campaign.digest()["target"]["discipline"]["glossary"], {"RoPE": "rotary position embedding"})

    def test_negative_tests_and_the_implement_gate_join_the_stage_chain(self):
        canary = {"argv": ["{python}", "{project}/project_tool.py", "public_quality", "{workspace}",
                           "--reference", "{canary}/missing.json"], "expect": "reference missing"}
        self.disciplined(public_quality={"canary": canary, "resources": []})
        self.edit("tools.json", lambda t: t["implement"].update(outputs=[{"id": "kernel", "path": "{workspace}/kernel.py"}]))
        self.assertEqual(infra.planning_report(self.project)["discipline"]["negative_tests"], ["public_quality"])
        frozen, proposal, folder, root = self.frozen_candidate()
        stages = infra.candidate_plan(frozen, proposal, folder, root)["stages"]
        names = [stage["id"] for stage in stages]
        # The implement tool declares a source output, so the no-op check (v0.5.0) sits before the first
        # measuring stage, ahead of its negative test.
        self.assertEqual(names[names.index("implement"):names.index("public_quality") + 2],
                         ["implement", "implement_gate", "compile", "deploy", infra.NO_OP_GATE, "public_quality_canary",
                          "public_quality", "public_quality_gate"])
        self.assertEqual([name for name in names if name != infra.NO_OP_GATE],
                         infra.stage_ids(infra.PHASES, frozen["task"], frozen["tools"]))
        by_id = {stage["id"]: stage for stage in stages}
        negative = by_id["public_quality_canary"]
        self.assertNotIn("domain_phase", negative)               # it publishes no measurement
        self.assertEqual(negative["argv"][negative["argv"].index("--") + 1:][-2:],
                         ["--reference", "{workspace}/canary/public_quality/missing.json"])
        self.assertIn("--expect=reference missing", negative["argv"])
        self.assertEqual((by_id["public_quality"]["needs"], by_id["compile"]["needs"]),
                         (["public_quality_canary"], ["implement_gate"]))
        gate = by_id["implement_gate"]["argv"]
        self.assertEqual(gate[gate.index("--source"):], ["--source", "{workspace}/kernel.py"])
        self.assertIn("discipline_rules", infra.candidate_plan(frozen, proposal, folder, root)["infra"])

    def test_canary_declarations_fail_closed(self):
        self.disciplined()
        argv = json.loads((self.project / "tools.json").read_text())["implement"]["argv"]
        for canary in ({"argv": argv}, {"argv": []}, {"argv": ["x"], "expect": ""}, {"argv": ["x"], "mode": 1}, ["x"]):
            self.edit("tools.json", lambda t: t["implement"].update(canary=canary))
            self.assertIn("canary needs its own argv that feeds the tool a broken input: implement", self.issues(), canary)


class CampaignTests(TempCase):
    @LINUX
    def test_a_sloppy_implementation_is_redone_from_the_gates_feedback(self):
        self.disciplined()
        self.edit("task.json", lambda t: t["budget"].update(candidate_retries=1))
        campaign = Campaign.create(self.project, self.root / "campaign")
        result = campaign.run(timeout_s=240)
        self.assertEqual((result["status"], result.get("accepted_candidate")), ("completed", "baseline"), result)
        candidate = self.candidate(campaign)
        first, second = candidate["rounds"]
        self.assertEqual((first["discipline"]["passed"], first["gates"], first["ended_by"]),
                         (False, {}, {"actor": "campaign", "reason": "discipline gate failed: E_DISCIPLINE"}))
        self.assertEqual([(v["rule"], v.get("file"), v.get("line"), v.get("terms")) for v in first["discipline"]["violations"]],
                         [("swallowed_exception", "kernel/sum.py", 4, None), ("undefined_term", None, None, ["W4PC"])])
        self.assertEqual((second["discipline"]["passed"], second["discipline"]["report"]["changed"]),
                         (True, "把求和改成带缓存的精确整数累加"))
        self.assertEqual([(f["file"], f["line"], f["fallback"]) for f in second["discipline"]["fallbacks"]],
                         [("kernel/sum.py", 7, "cache-miss")])
        self.assertEqual({phase: view["passed"] for phase, view in second["gates"].items()},
                         {"public_quality": True, "public_performance": True})
        self.assertTrue(first["discipline"]["verified"] and second["discipline"]["verified"])
        self.assertEqual(campaign.digest()["dead_ends"], [])     # badly written is not a failed technique
        outcome = json.loads((campaign.root / "candidates/baseline/outcome.json").read_text())
        self.assertEqual((outcome["accepted"], outcome["rounds"]), (True, 2))

    @LINUX
    def test_without_retry_budget_the_candidate_stays_open_for_a_fix(self):
        self.disciplined()
        campaign = Campaign.create(self.project, self.root / "campaign")
        stopped = campaign.run(timeout_s=240)
        self.assertEqual((stopped["status"], stopped["failure_class"], stopped["category"], stopped["failed_stages"],
                          stopped["automatic_replan"]),
                         ("needs_review", "candidate", "E_DISCIPLINE", ["implement_gate"], False), stopped)
        folder = campaign.root / "candidates/baseline"
        self.assertFalse((folder / "outcome.json").exists())
        self.assertFalse((folder / "build.json").exists())       # nothing was compiled or measured
        self.assertEqual(campaign.run(timeout_s=60)["category"], "E_DISCIPLINE")   # running again changes nothing
        (self.project / "fixed").write_text("")
        retried = campaign.retry_stage(reason="removed the broad handler")
        self.assertEqual(retried["retried"], "implement")        # not the gate: it would judge the same files
        self.assertTrue(campaign.run(timeout_s=240)["accepted"])
        first, second = self.candidate(campaign)["rounds"]
        self.assertEqual((first["discipline"]["passed"], second["discipline"]["passed"], first["ended_by"]["reason"]),
                         (False, True, "removed the broad handler"))

    @LINUX
    def test_a_stopped_sloppy_candidate_can_be_abandoned(self):
        self.disciplined()
        campaign = Campaign.create(self.project, self.root / "campaign")
        self.assertEqual(campaign.run(timeout_s=240)["category"], "E_DISCIPLINE")
        self.assertEqual(campaign.resolve("abandon-candidate", reason="not worth fixing")["category"], "E_DISCIPLINE")
        outcome = json.loads((campaign.root / "candidates/baseline/outcome.json").read_text())
        self.assertEqual((outcome["accepted"], outcome["resolution"]["action"], outcome["automatic_replan"]),
                         (False, "abandoned", False))
        self.assertEqual(self.candidate(campaign)["status"], "abandoned")

    @LINUX
    def test_a_tool_that_accepts_a_broken_input_never_measures(self):
        canary = {"argv": ["{python}", "{project}/project_tool.py", "public_quality", "{workspace}",
                           "--reference", "{canary}/missing.json"], "expect": "reference missing"}
        self.disciplined(public_quality={"canary": canary})
        (self.project / "fixed").write_text("")
        campaign = Campaign.create(self.project, self.root / "campaign")
        stopped = campaign.run(timeout_s=240)
        self.assertEqual((stopped["status"], stopped["failure_class"], stopped["category"], stopped["failed_stages"]),
                         ("needs_review", "infrastructure", "E_CANARY", ["public_quality_canary"]), stopped)
        folder = campaign.root / "candidates/baseline"
        self.assertFalse((folder / "quality.json").exists())     # the real measurement never ran
        record = json.loads((folder / "public_quality_canary.json").read_text())
        self.assertEqual((record["refused"], record["exit_code"]), (False, 0))
        (self.project / "strict").write_text("")                 # the tool now fails on a missing reference
        self.assertEqual(campaign.retry_stage(reason="tool now refuses a missing reference")["retried"],
                         "public_quality_canary")
        result = campaign.run(timeout_s=240)
        self.assertTrue(result["accepted"], result)
        record = json.loads((folder / "public_quality_canary.json").read_text())
        self.assertEqual((record["refused"], record["exit_code"], record["expected_message_seen"]), (True, 2, True))
        self.assertTrue((folder / "attempts/public_quality_canary/a1/outputs/public_quality_canary.json").exists())


if __name__ == "__main__":
    unittest.main()
