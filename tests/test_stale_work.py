"""Stale and held work, and the delivery record a task asks for.

Three frictions from the continuation study (2026-11-21, 20 framework runs):
- every successor campaign re-judged the predecessor's best submission first; those bytes were
  made from the inputs that had changed, and one of them spent a held-out read;
- `infra submit --run` ran the coordinator, which first re-judged another candidate; its
  rejection then kept the submitted bundle from running, and the agent copied it in again;
- 12 of 13 framework delivery records lacked the method, claim and evidence the task asks for.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
from test_recovery import LINUX, REJECTING, CampaignCase  # noqa: E402

from oak_forge import cli, infra  # noqa: E402
from oak_forge.campaign import Campaign  # noqa: E402

FIELDS = {"artifacts": ["build"], "fields": ["method", "claim", "evidence"]}


class StaleCase(CampaignCase):
    def made_outside(self, method, name="build.json"):
        path = self.root / "outside" / method / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"phase": "compile", "method": method, "made_by": "agent script"}))
        return path

    def submit(self, campaign, proposal_id, method):
        return campaign.submit(proposal_id, "compile", {"build": str(self.made_outside(method))},
                               hypothesis="a %s build made by the agent's own script" % method, actor="agent")

    def revise_skill(self):
        skill = self.project / "skills/operator-engineering/SKILL.md"
        skill.write_text(skill.read_text() + "\nrevised after the freeze\n")

    def cli(self, *argv):
        """Run the CLI in-process; return (exit code, printed JSON or text)."""
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with patch.object(sys, "argv", ["oak-forge", *argv]), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            try:
                cli.main()
            except SystemExit as stop:
                code = stop.code if isinstance(stop.code, int) else 1
        text = out.getvalue().strip() or err.getvalue().strip()
        try:
            return code, json.loads(text)
        except ValueError:
            return code, text


class CarriedSubmissionTests(StaleCase):
    def test_a_carried_submission_is_stored_but_held_until_reaffirmed(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=3))
        old = self.campaign()
        self.submit(old, "ext-a", "correct")
        self.revise_skill()
        result = old.rebase(self.root / "next", reason="skill revised", actor="agent")
        self.assertEqual(result["carried_submissions"], ["ext-a"])
        self.assertIn("--reaffirm ID --run", " ".join(result["next"]["commands"]))
        new = Campaign(result["successor"])
        carried = {p["id"]: p for p in new.proposals()}["ext-a"]
        outcomes, stamps = new.outcomes(), new._stamps()
        self.assertEqual(new._held(carried, outcomes, stamps), "carried")
        self.assertFalse(new._triggered(carried, outcomes, stamps))
        # A plain run judges the registered hypotheses, not the old bytes.
        self.assertEqual(new._select(new.proposals())["id"], "baseline")
        pending = {item["id"]: item for item in new.digest()["not_run"]}
        self.assertEqual((pending["ext-a"]["held"], pending["ext-a"]["triggered"]), ("carried", False))
        brief = new.resume()
        self.assertIn("reaffirm", brief["next"]["do"])
        self.assertTrue(any("--reaffirm" in command for command in brief["next"]["commands"]))
        self.assertEqual({item["id"]: item.get("held") for item in brief["untried"]}["ext-a"], "carried")
        with self.assertRaisesRegex(ValueError, "carried over from the predecessor.*--reaffirm ext-a --run"):
            new.runnable("ext-a")
        # Reaffirming re-stamps the same stored bytes; nothing is copied, the registry stays intact.
        manifest = carried["submission"]["manifest"]
        before = Path(manifest).read_bytes()
        answer = new.reaffirm("ext-a", rationale="v2 baseline only moved the head; the bundle was rebuilt on it", actor="agent")
        self.assertEqual((answer["reaffirmed"], answer["was_held"], answer["carried"]), ("ext-a", "carried", True))
        self.assertIn("--only ext-a", answer["next"]["commands"][0])
        self.assertEqual(Path(manifest).read_bytes(), before)
        self.assertEqual(new.drift(), [])
        stamp = new._stamps()["ext-a"]
        self.assertEqual((stamp["reaffirmed"], stamp["submitted_by"], stamp["holdout_used"]), (True, "agent", 0))
        self.assertTrue(new._triggered(carried, new.outcomes(), new._stamps()))
        self.assertEqual(new._select(new.proposals())["id"], "ext-a")
        self.assertEqual(new.runnable("ext-a")["id"], "ext-a")
        audit = json.loads((new.root / "audit.json").read_text())["events"]
        self.assertEqual((audit[-1]["action"], audit[-1]["was_held"]), ("reaffirm", "carried"))

    def test_what_reaffirm_refuses(self):
        campaign = self.campaign()
        self.submit(campaign, "ext-a", "correct")
        with self.assertRaisesRegex(ValueError, "no stored submission nope"):
            campaign.reaffirm("nope")
        with self.assertRaisesRegex(ValueError, "no stored submission baseline"):
            campaign.reaffirm("baseline")       # a hypothesis, not stored bytes
        with self.assertRaisesRegex(ValueError, "says why"):
            campaign.reaffirm("ext-a", rationale=" ")
        stored = Path(json.loads(Path(campaign.proposals()[-1]["submission"]["manifest"]).read_text())["files"][0]["stored"])
        os.chmod(stored, 0o644)
        stored.write_text("{}")
        with self.assertRaisesRegex(ValueError, "no longer the submitted bytes"):
            campaign.reaffirm("ext-a")
        with self.assertRaisesRegex(ValueError, "no longer the submitted bytes"):
            campaign.runnable("ext-a")
        self.submit(campaign, "ext-b", "correct")
        (campaign.root / "candidates" / "ext-b").mkdir(parents=True)
        (campaign.root / "candidates" / "ext-b" / "proposal.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "already started"):
            campaign.reaffirm("ext-b")
        with self.assertRaisesRegex(ValueError, "not a registered proposal"):
            campaign.runnable("nope")

    def test_the_cli_takes_reaffirm_instead_of_new_files(self):
        campaign = self.campaign()
        self.submit(campaign, "ext-a", "correct")
        code, text = self.cli("infra", "submit", "--campaign", str(campaign.root), "--reaffirm", "ext-a", "--id", "x")
        self.assertNotEqual(code, 0)
        self.assertIn("give no --id", json.dumps(text))
        code, text = self.cli("infra", "submit", "--campaign", str(campaign.root), "--id", "x")
        self.assertNotEqual(code, 0)
        self.assertIn("--entry, --file, --hypothesis", json.dumps(text))
        code, answer = self.cli("infra", "submit", "--campaign", str(campaign.root), "--reaffirm", "ext-a",
                                "--rationale", "still the bytes I mean", "--actor", "agent")
        self.assertEqual((code, answer["reaffirmed"], answer["was_held"]), (0, "ext-a", None), answer)


class DeliveryRecordTests(StaleCase):
    def test_the_delivery_block_is_validated(self):
        task = json.loads((self.project / "task.json").read_text())
        self.assertEqual(infra.validate_task({**task, "delivery": FIELDS}), [])
        for bad in [{}, [], {"artifacts": ["bundle"], "extra": []}, {"fields": ["reason"]}, {"fields": ["oak_forge"]},
                    {"fields": ["a", "a"]}, {"fields": ["has space"]}, {"artifacts": ["x"], "fields": ["x"]},
                    {"fields": "method"}]:
            issues = infra.validate_task({**task, "delivery": bad})
            self.assertTrue(any("delivery" in issue for issue in issues), (bad, issues))

    def test_a_record_of_no_delivery_names_what_was_spent(self):
        self.edit("task.json", lambda t: (t["budget"].update(holdout_uses=3), t.update(delivery=FIELDS)))
        campaign = self.campaign()
        record = campaign.decline(self.root / "DELIVERY.json", reason="cross-validation put every variant below the margin",
                                  fields={"evidence": "4-fold CV on the development images: best bound -1.6"}, actor="agent")
        written = json.loads((self.root / "DELIVERY.json").read_text())
        self.assertEqual(written, record)
        self.assertIsNone(record["build"])
        self.assertEqual(record["reason"], "cross-validation put every variant below the margin")
        self.assertEqual(record["evidence"], "4-fold CV on the development images: best bound -1.6")
        framework = record["oak_forge"]
        self.assertEqual((framework["delivered"], framework["candidates_used"], framework["declined_by"]), (False, 0, "agent"))
        self.assertEqual(framework["holdout"], {"set": "default", "budget": 3, "reads_used": 0})
        self.assertEqual(framework["stated"]["fields"], ["evidence"])
        with self.assertRaisesRegex(ValueError, "needs a reason"):
            campaign.decline(self.root / "D2.json", reason=" ")
        with self.assertRaisesRegex(ValueError, "also an artifact name"):
            campaign.decline(self.root / "D2.json", reason="r", fields={"build": "x"})
        # Drifted inputs do not stop a record that claims no verdict; they are named in it.
        self.revise_skill()
        drifted = campaign.decline(self.root / "D3.json", reason="inputs changed and time ran out")
        self.assertIn("campaign input drift", drifted["oak_forge"]["drift"][0])
        audit = json.loads((campaign.root / "audit.json").read_text())["events"]
        self.assertEqual([event["event"] for event in audit], ["decline", "decline"])

    def test_deliver_checks_the_declared_names_before_anything_else(self):
        self.edit("task.json", lambda t: t.update(delivery=FIELDS))
        campaign = self.campaign()
        with self.assertRaisesRegex(ValueError, "needs the artifact\\(s\\) build"):
            campaign.deliver(self.root / "D.json", {})
        with self.assertRaisesRegex(ValueError, "needs method, claim, evidence"):
            campaign.deliver(self.root / "D.json", {"build": "build.json"})
        with self.assertRaisesRegex(ValueError, "invalid delivery field name"):
            campaign.deliver(self.root / "D.json", {"build": "build.json"}, fields={"oak_forge": "x"})
        with self.assertRaisesRegex(ValueError, "1-4000 characters"):
            campaign.deliver(self.root / "D.json", {"build": "build.json"},
                             fields={"method": "", "claim": "c", "evidence": "e"})
        complete = {"method": "/w/qat.py", "claim": "c", "evidence": "e"}
        with self.assertRaisesRegex(ValueError, "no accepted candidate"):
            campaign.deliver(self.root / "D.json", {"build": "build.json"}, fields=complete)
        self.assertFalse((self.root / "D.json").exists())

    def test_the_cli_writes_a_record_of_no_delivery(self):
        self.edit("task.json", lambda t: t.update(delivery=FIELDS))
        campaign = self.campaign()
        target = self.root / "DELIVERY.json"
        code, text = self.cli("infra", "deliver", "--campaign", str(campaign.root), "--out", str(target), "--nothing",
                              "--artifact", "build=build.json", "--reason", "r")
        self.assertNotEqual(code, 0)
        self.assertIn("--nothing delivers no artifact", json.dumps(text))
        code, text = self.cli("infra", "deliver", "--campaign", str(campaign.root), "--out", str(target), "--reason", "r")
        self.assertNotEqual(code, 0)
        self.assertIn("--reason belongs to --nothing", json.dumps(text))
        code, record = self.cli("infra", "deliver", "--campaign", str(campaign.root), "--out", str(target), "--nothing",
                                "--reason", "nothing passed", "--field", "evidence=CV bound -1.6 = below the margin")
        self.assertEqual((code, record["build"], record["evidence"]), (0, None, "CV bound -1.6 = below the margin"), record)
        self.assertEqual(json.loads(target.read_text())["reason"], "nothing passed")


@LINUX
class StaleRunTests(StaleCase):
    def test_the_successor_does_not_re_judge_a_stale_submission(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=3))
        old = self.campaign()
        self.submit(old, "ext-good", "correct")
        self.assertEqual(old.run(timeout_s=180)["accepted_candidate"], "ext-good")
        self.revise_skill()
        result = old.rebase(self.root / "next", reason="skill revised")
        self.assertEqual((result["lead"], result["stale_lead"], result["carried_submissions"]),
                         (None, "ext-good", ["ext-good"]))
        self.assertEqual(json.loads((old.root / "successor.json").read_text())["stale_lead"], "ext-good")
        new = Campaign(result["successor"])
        self.assertEqual(new.resume()["rebased_from"]["stale_lead"], "ext-good")
        with self.assertRaisesRegex(ValueError, "--reaffirm ext-good"):
            new.run(timeout_s=180, only="ext-good")
        # A plain run works through the hypotheses on the new inputs and never touches the old bytes.
        outcome = new.run(timeout_s=180)
        self.assertEqual(outcome["accepted_candidate"], "repair-numerics", outcome)
        self.assertFalse((new.root / "candidates" / "ext-good").exists())
        self.assertEqual(new.budget()["holdout_used"], 2)

    def test_a_reaffirmed_carried_submission_is_judged_alone(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=3))
        old = self.campaign()
        self.submit(old, "ext-good", "correct")
        old.run(timeout_s=180)
        self.revise_skill()
        new = Campaign(old.rebase(self.root / "next", reason="skill revised")["successor"])
        new.reaffirm("ext-good", actor="agent")
        outcome = new.run(timeout_s=180, only="ext-good")
        self.assertEqual(outcome["accepted_candidate"], "ext-good", outcome)
        self.assertEqual(new.budget()["candidates_used"], 1)
        self.assertEqual(self.outcome(new, "ext-good")["holdout_reads_before"], 1)

    def test_submit_and_run_judges_only_that_submission(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=2))
        campaign = self.campaign()
        self.submit(campaign, "ext-bad", "bad")
        result = campaign.run(timeout_s=180, only="ext-bad")
        self.assertEqual((result["status"], result["last_candidate"], result["category"]),
                         ("needs_review", "ext-bad", "E_NUMERICAL"), result)
        # Without --only the coordinator would go on to the repair the public failure triggers.
        self.assertFalse((campaign.root / "candidates" / "repair-numerics").exists())
        self.assertEqual(campaign.budget()["candidates_used"], 1)
        with self.assertRaisesRegex(ValueError, "already judged"):
            campaign.run(timeout_s=180, only="ext-bad")

    def test_a_submission_held_by_a_rejection_is_reaffirmed_not_copied(self):
        """The continuation-study case: a submission registered, then another candidate's final
        rejection. The submission is held; reaffirming it lets it run with the reads it was told of."""
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=3))
        self.tool("evaluate", REJECTING.format(only_marked=True, code=0))   # rejects parameters.final == "fail"
        self.edit("hypotheses.json", lambda p: p[0]["parameters"].update(method="correct", final="fail"))
        campaign = self.campaign()
        self.submit(campaign, "ext-early", "correct")
        first = campaign.run(timeout_s=180, only="baseline")
        self.assertEqual((first["category"], first.get("tuning_open")), ("E_FINAL_ACCEPTANCE", True), first)
        self.assertEqual(campaign._held({p["id"]: p for p in campaign.proposals()}["ext-early"], campaign.outcomes(),
                                        campaign._stamps()), "registered_before_rejection")
        step = campaign.resume()["next"]
        self.assertIn("ext-early", step["do"])
        self.assertTrue(any("--reaffirm ID --run" in command for command in step["commands"]))
        with self.assertRaisesRegex(ValueError, "before the latest final rejection.*--reaffirm ext-early"):
            campaign.run(timeout_s=180, only="ext-early")
        answer = campaign.reaffirm("ext-early", actor="agent")
        self.assertEqual((answer["was_held"], answer["after_holdout_reads"]), ("registered_before_rejection", 1))
        result = campaign.run(timeout_s=180, only="ext-early")
        self.assertEqual(result["accepted_candidate"], "ext-early", result)
        self.assertEqual(self.outcome(campaign, "ext-early")["holdout_reads_before"], 1)
        self.assertEqual(len(list((campaign.root / "submissions").iterdir())), 1)   # nothing was copied again

    def test_a_delivery_record_carries_the_fields_the_task_declares(self):
        self.edit("task.json", lambda t: (t["budget"].update(holdout_uses=2), t.update(delivery=FIELDS)))
        campaign = self.campaign()
        self.submit(campaign, "ext-good", "correct")
        self.assertEqual(campaign.run(timeout_s=180, only="ext-good")["accepted_candidate"], "ext-good")
        with self.assertRaisesRegex(ValueError, "needs method, claim, evidence"):
            campaign.deliver(self.root / "DELIVERY.json", {"build": "build.json"})
        stated = {"method": "/home/agent/work/qat.py", "claim": "passes both rules", "evidence": "CV -0.5; gate PASS"}
        record = campaign.deliver(self.root / "DELIVERY.json", {"build": "build.json"}, fields=stated, actor="agent")
        self.assertEqual({key: record[key] for key in stated}, stated)
        self.assertTrue(record["build"].endswith("build.json"))
        self.assertEqual(record["oak_forge"]["stated"]["fields"], ["claim", "evidence", "method"])
        self.assertEqual(record["oak_forge"]["candidate_id"], "ext-good")
        code, again = self.cli("infra", "deliver", "--campaign", str(campaign.root), "--out", str(self.root / "D2.json"),
                               "--artifact", "build=build.json", "--field", "method=m", "--field", "claim=c",
                               "--field", "evidence=e=1")
        self.assertEqual((code, again["evidence"]), (0, "e=1"), again)


if __name__ == "__main__":
    unittest.main()
