"""The project-wide held-out ledger and `infra deliver`."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent))
from test_recovery import LINUX, REJECTING, CampaignCase  # noqa: E402

from oak_forge import infra  # noqa: E402
from oak_forge.campaign import Campaign  # noqa: E402
from oak_forge.runtime.kernel import atomic_json  # noqa: E402

FASTER = {"id": "faster", "hypothesis": "Reduce latency further", "technique": "t",
          "parameters": {"method": "correct"}, "parent": "baseline", "on_accepted": True}


class LedgerContractTests(CampaignCase):
    def budget(self, **values):
        self.edit("task.json", lambda t: t["budget"].update(values))

    def ledger(self):
        return self.project / ".oak-forge" / "holdout-ledger"

    def test_holdout_set_is_validated(self):
        task = json.loads((self.project / "task.json").read_text())
        good = {**task, "budget": {**task["budget"], "holdout_uses": 2, "holdout_set": "cifar-h1.v2"}}
        self.assertEqual(infra.validate_task(good), [])
        for bad in [{"holdout_set": "a/b"}, {"holdout_set": ""}, {"holdout_set": 3}]:
            budget = {**task["budget"], "holdout_uses": 2, **bad}
            issues = infra.validate_task({**task, "budget": budget})
            self.assertTrue(any("holdout_set" in issue for issue in issues), (bad, issues))
        issues = infra.validate_task({**task, "budget": {**task["budget"], "holdout_set": "x"}})
        self.assertTrue(any("holdout_set" in issue for issue in issues), issues)

    def test_a_spent_ledger_refuses_a_new_campaign_and_leaves_nothing_behind(self):
        self.budget(holdout_uses=1)
        self.ledger().mkdir(parents=True)
        atomic_json(self.ledger() / "0123456789abcdef-baseline.json",
                    {"set": "default", "campaign": "/elsewhere/c1", "campaign_sha256": "0123456789abcdef" * 4,
                     "candidate_id": "baseline", "accepted": False, "closed_at": 0})
        with self.assertRaisesRegex(ValueError, "held-out budget of this project is spent: 1 of 1"):
            self.campaign()
        self.assertFalse((self.root / "campaign").exists())

    def test_an_unreadable_entry_counts_as_a_read(self):
        self.budget(holdout_uses=1)
        self.ledger().mkdir(parents=True)
        (self.ledger() / "torn.json").write_text("{not json")
        with self.assertRaisesRegex(ValueError, "spent"):
            self.campaign()

    def test_another_holdout_set_has_its_own_budget(self):
        self.budget(holdout_uses=1, holdout_set="h2")
        self.ledger().mkdir(parents=True)
        atomic_json(self.ledger() / "x-baseline.json", {"set": "default", "campaign": "/c1", "campaign_sha256": "x",
                                                         "candidate_id": "baseline", "accepted": True, "closed_at": 0})
        campaign = self.campaign()
        self.assertEqual(campaign.frozen["holdout_ledger"], {"path": str(self.ledger().resolve()), "set": "h2"})
        self.assertEqual(campaign.budget()["holdout_used"], 0)

    def test_no_budget_means_no_ledger(self):
        campaign = self.campaign()
        self.assertNotIn("holdout_ledger", campaign.frozen)
        self.assertFalse(self.ledger().exists())


@LINUX
class LedgerRunTests(CampaignCase):
    def objective(self, uses):
        self.correct_baseline()
        self.edit("task.json", lambda t: (t.update(objective={"metric": "latency_ms", "direction": "min"}),
                                          t["budget"].update(holdout_uses=uses)))
        self.edit("hypotheses.json", lambda p: (p.pop(), p.append(dict(FASTER))))

    def test_a_second_campaign_continues_the_first_ones_count(self):
        """The first campaign spends one of two reads; a successor starts at one, spends the
        second, and closes; a third campaign is refused."""
        self.objective(2)
        self.edit("hypotheses.json", lambda p: p.pop())  # baseline only
        first = Campaign.create(self.project, self.root / "c1")
        result = first.run(timeout_s=180)
        self.assertEqual((result["status"], result["accepted_candidate"]), ("completed", "baseline"), result)
        self.assertEqual(first.budget()["holdout_used"], 1)
        second = Campaign.create(self.project, self.root / "c2")
        self.assertEqual(second.budget()["holdout_used"], 1)
        result = second.run(timeout_s=180)
        self.assertEqual((result["status"], result["closed"], result["holdout_exhausted"]), ("completed", True, True), result)
        self.assertEqual((first.budget()["holdout_used"], second.budget()["holdout_used"]), (2, 2))
        entries = sorted(path.name for path in (self.project / ".oak-forge/holdout-ledger").glob("*.json"))
        self.assertEqual(len(entries), 2, entries)
        with self.assertRaisesRegex(ValueError, "held-out budget of this project is spent: 2 of 2"):
            Campaign.create(self.project, self.root / "c3")

    def test_a_spent_budget_without_acceptance_stops_before_another_evaluation(self):
        """A rejection in one campaign spends the only read; a campaign created earlier from the
        same project must not evaluate again, even with nothing accepted."""
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=1))
        self.correct_baseline()
        self.tool("evaluate", REJECTING.format(only_marked=False, code=0))
        early = Campaign.create(self.project, self.root / "early")
        late = Campaign.create(self.project, self.root / "late")
        result = early.run(timeout_s=180)
        self.assertEqual(result["category"], "E_FINAL_ACCEPTANCE", result)
        result = late.run(timeout_s=180)
        self.assertEqual((result["status"], result["holdout_exhausted"], result["accepted"]),
                         ("budget_exhausted", True, False), result)
        self.assertEqual(late.budget()["candidates_used"], 0)
        self.assertIn("held-out budget is spent", late.resume()["next"]["do"])


@LINUX
class DeliverTests(CampaignCase):
    def accepted(self):
        self.correct_baseline()
        campaign = self.campaign()
        result = campaign.run(timeout_s=180)
        self.assertEqual((result["status"], result["accepted_candidate"]), ("completed", "baseline"), result)
        return campaign

    def test_deliver_writes_receipted_paths_and_provenance(self):
        campaign = self.accepted()
        out = self.root / "DELIVERY.json"
        record = campaign.deliver(out, {"build": "build.json"})
        expected = (campaign.root / "candidates/baseline/build.json").resolve()
        self.assertEqual(record["build"], str(expected))
        self.assertEqual(json.loads(out.read_text()), record)
        provenance = record["oak_forge"]
        self.assertEqual((provenance["candidate_id"], provenance["campaign_sha256"]), ("baseline", campaign.identity))
        self.assertEqual(provenance["artifacts"]["build"]["path"], str(expected))
        self.assertTrue(Path(provenance["evaluation_receipt"]["path"]).is_file())
        self.assertIn("deliver", campaign.resume()["next"]["commands"][0])

    def test_deliver_refuses_unreceipted_or_changed_files(self):
        campaign = self.accepted()
        workspace = campaign.root / "candidates/baseline"
        with self.assertRaisesRegex(ValueError, "not receipted work"):
            campaign.deliver(self.root / "D.json", {"proposal": "proposal.json"})
        with self.assertRaisesRegex(ValueError, "not a file in the candidate workspace"):
            campaign.deliver(self.root / "D.json", {"escape": "../../task.json"})
        (workspace / "build.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "not receipted work|changed"):
            campaign.deliver(self.root / "D.json", {"build": "build.json"})
        self.assertFalse((self.root / "D.json").exists())

    def test_deliver_refuses_after_input_drift(self):
        campaign = self.accepted()
        task = campaign.root / "task.json"
        task.write_text(task.read_text().replace('"max_candidates"', '"max_candidates" ', 1))
        with self.assertRaisesRegex(ValueError, "frozen inputs changed since the verdict"):
            campaign.deliver(self.root / "D.json", {"build": "build.json"})
        self.assertFalse((self.root / "D.json").exists())

    def test_deliver_refuses_without_an_accepted_candidate(self):
        self.tool("evaluate", REJECTING.format(only_marked=False, code=0))
        self.correct_baseline()
        campaign = self.campaign()
        campaign.run(timeout_s=180)
        with self.assertRaisesRegex(ValueError, "no accepted candidate"):
            campaign.deliver(self.root / "D.json", {"build": "build.json"})


if __name__ == "__main__":
    unittest.main()
