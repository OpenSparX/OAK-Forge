"""Promotion to the held-out data, exploration, tuning after a rejection, and successor campaigns.

Each addresses one mechanism the agent stress study (2026-11-20) traced the framework arm's
missing deliveries to: a public screen looser than the final gate sent unready candidates to the
held-out data; every attempt had to be a full candidate; and a rejection or a changed pinned
input ended the campaign.
"""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent))
from test_recovery import LINUX, REJECTING, CampaignCase  # noqa: E402

from oak_forge import infra  # noqa: E402
from oak_forge.campaign import Campaign  # noqa: E402

FINAL = "E_FINAL_ACCEPTANCE"


def paired_task(task, public_rule=None):
    """The stress study's contract on the CPU fixture: a non-inferiority gate on paired 0/1 outcomes,
    final margin 1.5 points, and a public screen on the same statistic."""
    task = json.loads(json.dumps(task))
    task["acceptance"]["gates"]["accuracy_delta"] = {"min": -0.015}
    task["acceptance"]["paired"] = {"accuracy_delta": {"statistic": "paired_difference", "confidence": 0.95,
                                                       "min_pairs": 3}}
    screen = {"category": "E_NUMERICAL", **({"rule": public_rule} if public_rule else {})}
    task["acceptance"]["public"] = {
        "public_quality": {"numeric_pass": {"category": "E_NUMERICAL"}, "state_exact": {"category": "E_STATE"},
                           "accuracy_delta": screen},
        "public_performance": {"latency_ms": {"category": "E_PERFORMANCE"}, "memory_bytes": {"category": "E_PERFORMANCE"}}}
    return task


class PromotionRuleTests(CampaignCase):
    def task(self):
        return json.loads((self.project / "task.json").read_text())

    def issues(self, task):
        return [issue for issue in infra.validate_task(task) if "looser than its final gate" in issue]

    def test_the_stress_study_screen_is_refused_at_freeze(self):
        """-2.0 points on development data against a final -1.5: the contract the study froze."""
        found = self.issues(paired_task(self.task(), {"min": -0.02}))
        self.assertEqual(len(found), 1, found)
        self.assertIn("accuracy_delta", found[0])
        self.assertIn("on min", found[0])
        for screen in (None, {"min": -0.015}, {"min": -0.01}):    # inherited, equal, stricter
            self.assertEqual(self.issues(paired_task(self.task(), screen)), [], screen)

    def test_every_kind_of_rule_is_compared(self):
        task = self.task()
        task["acceptance"]["gates"]["accuracy_drop"] = {"max": 0.05}
        task["acceptance"]["public"] = {
            "public_quality": {"numeric_pass": {"category": "E_NUMERICAL"}, "state_exact": {"category": "E_STATE"},
                               "accuracy_drop": {"category": "E_NUMERICAL", "rule": {"max": 0.08}}},
            "public_performance": {"latency_ms": {"category": "E_PERFORMANCE", "rule": {"max": 12.0}},
                                   "memory_bytes": {"category": "E_PERFORMANCE"}}}
        found = self.issues(task)
        self.assertEqual(sorted(issue.split()[2] for issue in found), ["accuracy_drop", "latency_ms"], found)
        task["acceptance"]["public"]["public_quality"]["accuracy_drop"]["rule"] = {"max": 0.02}
        task["acceptance"]["public"]["public_performance"]["latency_ms"]["rule"] = {"max": 10.0}
        self.assertEqual(self.issues(task), [])
        self.assertEqual(infra.looser_sides({"equals": False}, {"equals": True}), ["equals"])
        self.assertEqual(infra.looser_sides({"min": 0}, {"equals": 0}), ["equals"])
        self.assertEqual(infra.looser_sides({"min": 1}, {"min": 1, "max": 5}), ["max"])
        self.assertEqual(infra.looser_sides({"min": 2, "max": 4}, {"min": 1, "max": 5}), [])

    def test_plan_lists_final_gates_that_no_public_gate_screens(self):
        self.assertNotIn("unscreened_final_gates", infra.planning_report(self.project))
        def add(task):
            task.update(paired_task(task))
            task["acceptance"]["gates"]["w8_layers"] = {"max": 2}
        self.edit("task.json", add)
        report = infra.planning_report(self.project)
        self.assertEqual(report["configuration_issues"], [])
        self.assertEqual(report["unscreened_final_gates"]["gates"], ["w8_layers"])


class RejectionRuleTests(CampaignCase):
    """Which hypotheses a final rejection lets run. Pure selection logic; no process runs."""

    def test_a_rejection_starts_nothing_registered_before_it(self):
        campaign = self.campaign()
        public = {"candidate_id": "a", "sequence": 1, "accepted": False, "category": "E_NUMERICAL", "automatic_replan": True}
        rejected = {"candidate_id": "b", "sequence": 2, "accepted": False, "category": FINAL, "automatic_replan": False}
        fresh = {"id": "c", "hypothesis": "h", "technique": "t", "parameters": {}}
        repair = {**fresh, "id": "d", "on_failure": ["E_NUMERICAL"]}
        child = {**fresh, "id": "e", "parent": "a", "on_failure": ["E_NUMERICAL"]}
        follows = lambda proposal, stamps=None: campaign._triggered(proposal, [public, rejected], stamps)
        for proposal in (fresh, repair, child):
            self.assertFalse(follows(proposal), proposal["id"])                                  # frozen before it
            self.assertFalse(follows(proposal, {proposal["id"]: {"after_outcomes": 1}}), proposal["id"])
            self.assertTrue(follows(proposal, {proposal["id"]: {"after_outcomes": 2}}), proposal["id"])
        # The rejection itself is not development feedback: it can neither be a parent's failure
        # nor the reference an unparented repair follows.
        self.assertFalse(follows({**fresh, "id": "f", "parent": "b", "on_failure": ["E_NUMERICAL"]}, {"f": {"after_outcomes": 2}}))
        self.assertFalse(campaign._triggered(repair, [{**rejected, "sequence": 1}], {"d": {"after_outcomes": 1}}))
        accepted = {"candidate_id": "g", "sequence": 3, "accepted": True}
        self.assertFalse(campaign._triggered(fresh, [public, rejected, accepted], {"c": {"after_outcomes": 3}}))

    def test_registration_is_stamped_with_the_reads_before_it(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=2))
        campaign = self.campaign()
        receipt = campaign.propose({"id": "late", "hypothesis": "h", "technique": "t", "parameters": {}})
        self.assertEqual(receipt["after_holdout_reads"], 0)
        stamp = campaign._stamps()["late"]
        self.assertEqual((stamp["after_outcomes"], stamp["holdout_used"]), (0, 0))
        self.assertEqual(campaign._stamps().get("baseline"), None)       # frozen with the campaign
        late = next(item for item in campaign.digest()["not_run"] if item["id"] == "late")
        self.assertEqual(late["after_holdout_reads"], 0)

    def test_every_stop_printed_by_run_or_status_carries_budget_and_next_step(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=2))
        view = self.campaign().guide()
        self.assertEqual((view["budget"]["max_candidates"], view["budget"]["holdout_uses"]), (3, 2))
        self.assertIn("infra run", view["next"]["commands"][0])


class SuccessorTests(CampaignCase):
    def drift(self, campaign):
        skill = self.project / "skills/operator-engineering/SKILL.md"
        skill.write_text(skill.read_text() + "\nedited after the freeze\n")
        return skill

    def test_a_drifted_campaign_names_rebase_and_continues_in_a_successor(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=2))
        old = self.campaign()
        old.note("finding", "the reference phase is slow", actor="agent")
        skill = self.drift(old)
        with self.assertRaisesRegex(ValueError, "campaign input drift: .*infra rebase --campaign"):
            old.verify()
        self.assertIn("infra rebase", old.resume()["next"]["commands"][0])
        with self.assertRaisesRegex(ValueError, "reason required"):
            old.rebase(self.root / "next", reason=" ")
        result = old.rebase(self.root / "next", reason="operator-engineering skill was revised", actor="agent")
        new = Campaign(result["successor"])
        self.assertEqual(new.drift(), [])
        self.assertIsNone(result["lead"])                                    # nothing was measured yet
        self.assertEqual(result["registered"], ["baseline", "repair-numerics"])
        self.assertEqual(new.frozen["predecessor"]["campaign"], str(old.root))
        self.assertEqual([note["text"] for note in new.frozen["predecessor"]["notes"]], ["the reference phase is slow"])
        self.assertEqual(new.frozen["rebased_from"]["drift"], ["campaign input drift: " + str(skill.resolve())])
        self.assertEqual(new.frozen["holdout_ledger"], old.frozen["holdout_ledger"])  # one project budget
        brief = new.resume()
        self.assertEqual((brief["rebased_from"]["drifted"], brief["rebased_from"]["lead"]), (1, None))
        self.assertTrue(brief["size"]["within"])
        # The old campaign now points at its successor instead of at rebase.
        self.assertEqual(old.snapshot()["successor"]["campaign"], str(new.root))
        self.assertIn(str(new.root), old.resume()["next"]["commands"][0])
        with self.assertRaisesRegex(ValueError, "continued in"):
            old.verify()
        with self.assertRaisesRegex(ValueError, "already continued"):
            old.rebase(self.root / "again", reason="twice")
        audit = json.loads((old.root / "audit.json").read_text())["events"]
        self.assertEqual([event["action"] for event in audit], ["rebase"])

    def test_a_spent_ledger_refuses_the_successor_too(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=1))
        old = self.campaign()
        ledger = self.project / ".oak-forge/holdout-ledger"
        (ledger / "x-baseline.json").write_text(json.dumps({"set": "default", "campaign": str(old.root),
                                                             "campaign_sha256": "x", "candidate_id": "baseline",
                                                             "accepted": False, "closed_at": 0}))
        with self.assertRaisesRegex(ValueError, "held-out budget of this project is spent"):
            old.rebase(self.root / "next", reason="try again")
        self.assertFalse((self.root / "next").exists())
        self.assertFalse((old.root / "successor.json").exists())


class ExplorePlanTests(CampaignCase):
    def test_an_exploration_plan_has_no_evaluation_and_no_private_inputs(self):
        self.edit("tools.json", lambda t: t["evaluate"].update(inputs=[{"path": "heldout.txt"}]))
        (self.project / "heldout.txt").write_text("private")
        campaign = self.campaign()
        folder = self.root / "x"
        folder.mkdir()
        proposal = {"id": "try", "hypothesis": "h", "technique": "t", "parameters": {}}
        (folder / "proposal.json").write_text(json.dumps(proposal))
        plan = infra.explore_plan(campaign.frozen, proposal, folder, campaign.root)
        ids = [stage["id"] for stage in plan["stages"]]
        self.assertNotIn("evaluate", ids)
        self.assertEqual(ids[-1], "public_performance_gate")
        private = str((self.project / "heldout.txt").resolve())
        self.assertFalse(any(item["path"] == private for stage in plan["stages"] for item in stage.get("inputs", [])))
        self.assertFalse(plan["infra"]["exploration"]["evidence"])
        short = infra.explore_plan(campaign.frozen, proposal, folder, campaign.root, until="public_quality")
        self.assertEqual(short["stages"][-1]["id"], "public_quality_gate")
        with self.assertRaisesRegex(ValueError, "may stop after"):
            infra.explore_plan(campaign.frozen, proposal, folder, campaign.root, until="evaluate")

    @unittest.skipIf(sys.platform == "linux", "the refusal is for hosts that cannot run stage jobs")
    def test_exploration_needs_linux(self):
        with self.assertRaisesRegex(ValueError, "requires Linux"):
            self.campaign().explore({"id": "try", "hypothesis": "h", "technique": "t", "parameters": {}})


@LINUX
class ExploreRunTests(CampaignCase):
    def test_exploration_reports_public_feedback_and_spends_nothing(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=1))
        campaign = self.campaign()
        bad = campaign.explore({"id": "try-bad", "hypothesis": "h", "technique": "t", "parameters": {"method": "bad"}},
                               timeout_s=180)
        self.assertEqual((bad["status"], bad["passed_public"]), ("needs_review", False), bad)
        self.assertEqual(bad["failing"][0]["category"], "E_NUMERICAL")
        self.assertIn("explore", bad["next"]["commands"][0])
        good = campaign.explore({"id": "try-good", "hypothesis": "h", "technique": "t", "parameters": {"method": "correct"}},
                                until="public_quality", timeout_s=180)
        self.assertEqual((good["status"], good["passed_public"]), ("completed", True), good)
        self.assertEqual(set(good["gates"]), {"public_quality"})
        self.assertIn("propose", good["next"]["commands"][0])
        # Nothing was spent and nothing is evidence.
        self.assertEqual(campaign.budget()["candidates_used"], 0)
        self.assertEqual(campaign.budget()["holdout_used"], 0)
        self.assertFalse((campaign.root / "candidates").exists())
        self.assertEqual(list((self.project / ".oak-forge/holdout-ledger").glob("*.json")), [])
        plan = json.loads((campaign.root / "explore" / good["exploration"] / "workflow.json").read_text())
        self.assertNotIn("evaluate", [stage["id"] for stage in plan["stages"]])
        history = campaign.digest()
        self.assertEqual([item["id"] for item in history["explorations"]], ["try-bad", "try-good"])
        self.assertEqual((history["candidates"], history["dead_ends"], history["curve"]), ([], [], []))
        brief = campaign.resume()
        self.assertEqual([item["id"] for item in brief["explored"]], ["try-good", "try-bad"])
        self.assertEqual(brief["omitted"]["explored"], 0)
        # The campaign still starts from its own frozen hypotheses: the wrong baseline, then the repair.
        result = campaign.run(timeout_s=180)
        self.assertEqual((result["accepted_candidate"], campaign.budget()["candidates_used"]), ("repair-numerics", 2), result)

    def test_resume_names_an_exploration_of_this_campaign(self):
        campaign = self.campaign()
        self.assertRaisesRegex(ValueError, "no exploration to resume", campaign.explore, resume="../candidates")


@LINUX
class TuningAfterRejectionTests(CampaignCase):
    def setUp(self):
        super().setUp()
        self.tool("evaluate", REJECTING.format(only_marked=True, code=0))   # rejects parameters.final == "fail"
        self.edit("hypotheses.json", lambda p: (
            p[0]["parameters"].update(method="correct", final="fail"),
            p.append({"id": "spare", "hypothesis": "A second start frozen with the campaign", "technique": "t",
                      "parameters": {"method": "correct"}})))

    def test_a_rejection_with_reads_left_keeps_tuning_open_for_new_hypotheses(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=3))
        campaign = self.campaign()
        result = campaign.run(timeout_s=180)
        self.assertEqual((result["status"], result["category"], result["tuning_open"], result["holdout_remaining"]),
                         ("needs_review", FINAL, True, 2), result)
        self.assertEqual(campaign.budget()["candidates_used"], 1)          # "spare" did not start on its own
        self.assertFalse(next(item for item in campaign.digest()["not_run"] if item["id"] == "spare")["triggered"])
        self.assertIn("explore", " ".join(campaign.resume()["next"]["commands"]))
        with self.assertRaisesRegex(ValueError, "no open candidate"):
            campaign.retry_stage("evaluate", reason="roll the dice again")  # the rejected one is never retried
        self.assertEqual(campaign.run(timeout_s=60)["category"], FINAL)    # nothing new: still waiting
        receipt = campaign.propose({"id": "second", "hypothesis": "Measured again after the rejection", "technique": "t",
                                    "parameters": {"method": "correct"}})
        self.assertEqual(receipt["after_holdout_reads"], 1)
        result = campaign.run(timeout_s=180)
        self.assertEqual((result["status"], result["accepted_candidate"]), ("completed", "second"), result)
        self.assertEqual(self.outcome(campaign, "baseline")["holdout_reads_before"], 0)
        self.assertEqual(self.outcome(campaign, "second")["holdout_reads_before"], 1)
        self.assertFalse((campaign.root / "candidates/spare").exists())
        record = campaign.deliver(self.root / "D.json", {"build": "build.json"})
        self.assertEqual(record["oak_forge"]["holdout"],
                         {"set": "default", "budget": 3, "reads_used": 2, "reads_before_verdict": 1})

    def test_the_rejection_that_spends_the_last_read_closes(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=1))
        campaign = self.campaign()
        result = campaign.run(timeout_s=180)
        self.assertEqual((result["category"], result.get("tuning_open"), result["holdout_exhausted"]),
                         (FINAL, None, True), result)
        with self.assertRaisesRegex(ValueError, "closed campaign"):
            campaign.propose({"id": "second", "hypothesis": "h", "technique": "t", "parameters": {}})
        self.assertIn("budget is spent", campaign.resume()["next"]["do"])

    def test_without_a_held_out_budget_a_rejection_still_closes(self):
        campaign = self.campaign()
        result = campaign.run(timeout_s=180)
        self.assertEqual((result["category"], result.get("tuning_open")), (FINAL, None), result)
        with self.assertRaisesRegex(ValueError, "closed campaign"):
            campaign.propose({"id": "second", "hypothesis": "h", "technique": "t", "parameters": {}})


@LINUX
class RebaseRunTests(CampaignCase):
    def test_the_successor_re_measures_the_best_candidate_first(self):
        """The fixture's wrong baseline fails publicly, the repair is accepted; then a pinned input
        changes. The successor's first candidate is the repair, measured on the new inputs."""
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=2))
        old = self.campaign()
        self.assertEqual(old.run(timeout_s=180)["accepted_candidate"], "repair-numerics")
        skill = self.project / "skills/operator-engineering/SKILL.md"
        skill.write_text(skill.read_text() + "\nrevised\n")
        result = old.rebase(self.root / "next", reason="skill revised")
        self.assertEqual(result["lead"], "repair-numerics")
        self.assertEqual(result["registered"], ["repair-numerics", "baseline"])
        self.assertEqual(result["budget"]["holdout_used"], 1)
        new = Campaign(result["successor"])
        lead = new.proposals()[0]
        self.assertNotIn("on_failure", lead)
        self.assertEqual(lead["priority"], 1)
        outcome = new.run(timeout_s=180)
        self.assertEqual((outcome["accepted_candidate"], new.budget()["candidates_used"]), ("repair-numerics", 1), outcome)
        self.assertEqual(new.budget()["holdout_used"], 2)


if __name__ == "__main__":
    unittest.main()
