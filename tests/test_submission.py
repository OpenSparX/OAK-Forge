"""Work made outside a campaign, judged with the frozen tools (infra submit).

A delivery's guarantee is about bytes: frozen tools and inputs, public gates before any held-out
read, the held-out budget, and receipts tying the delivered file to its verdict. A submission keeps
all of that without requiring the work itself to have been done as campaign stages.
"""
import json
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).parent))
from test_recovery import LINUX, REJECTING, CampaignCase  # noqa: E402

from oak_forge import infra, submission  # noqa: E402
from oak_forge.campaign import Campaign  # noqa: E402


class SubmissionCase(CampaignCase):
    def made_outside(self, method, name="build.json"):
        """A file an agent produced with its own scripts, outside any campaign."""
        path = self.root / "outside" / method / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"phase": "compile", "method": method, "made_by": "agent script"}))
        return path

    def submit(self, campaign, proposal_id, method, entry="compile"):
        return campaign.submit(proposal_id, entry, {"build": str(self.made_outside(method))},
                               hypothesis="a %s build made by the agent's own script" % method, actor="agent")


class SubmissionContractTests(SubmissionCase):
    def test_entries_and_the_files_each_entry_takes(self):
        campaign = self.campaign()
        task, tools = campaign.frozen["task"], campaign.frozen["tools"]
        self.assertEqual(infra.submission_entries(task), ["implement", "compile", "deploy"])
        self.assertEqual(infra.submission_replaces(task, "compile"), ["hypothesis", "implement", "compile"])
        slots = infra.submission_slots(task, tools, "compile")
        self.assertEqual(set(slots), {"hypothesis", "implementation", "build"})
        self.assertFalse(any(slot["required"] for slot in slots.values()))
        with self.assertRaisesRegex(ValueError, "enters at one of: implement, compile, deploy"):
            infra.submission_slots(task, tools, "evaluate")
        # A tool's declared output becomes a required file for a submission entering at its phase.
        tools = {**tools, "compile": {**tools["compile"], "outputs": [{"id": "bundle", "path": "{workspace}/out/bundle.bin"}]}}
        slots = infra.submission_slots(task, tools, "compile")
        self.assertEqual(slots["bundle"], {"phase": "compile", "target": "out/bundle.bin", "required": True})
        self.assertFalse(infra.submission_slots(task, tools, "deploy")["bundle"]["required"])
        outside = {**tools, "compile": {**tools["compile"], "outputs": [{"id": "bundle", "path": "{shared}/bundle.bin"}]}}
        with self.assertRaisesRegex(ValueError, "outside"):
            infra.submission_slots(task, outside, "compile")

    def test_submit_stores_the_bytes_and_registers_a_candidate(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=2))
        campaign = self.campaign()
        source = self.made_outside("correct")
        result = campaign.submit("ext-good", "compile", {"build": str(source)}, hypothesis="agent build", actor="agent")
        self.assertEqual(result["registered"], "ext-good")
        self.assertEqual(result["submission"]["replaces"], ["hypothesis", "implement", "compile"])
        self.assertIn("infra run", result["next"]["commands"][0])
        proposal = campaign.proposals()[-1]
        manifest = json.loads(Path(proposal["submission"]["manifest"]).read_text())
        stored = Path(manifest["files"][0]["stored"])
        self.assertTrue(stored.is_relative_to(campaign.root / "submissions" / "ext-good"))
        self.assertEqual(stored.read_bytes(), source.read_bytes())
        self.assertFalse(os.access(stored, os.W_OK) and os.geteuid() != 0)
        self.assertEqual(manifest["files"][0]["source"], str(source.resolve()))
        source.write_text("edited after submission")  # the stored copy is what gets judged
        self.assertTrue(campaign._submission_intact(proposal))
        stamp = campaign._stamps()["ext-good"]
        self.assertEqual((stamp["submitted_by"], stamp["holdout_used"]), ("agent", 0))
        pending = {item["id"]: item for item in campaign.digest()["not_run"]}["ext-good"]
        self.assertEqual((pending["submitted"], pending["intact"], pending["triggered"]), ("compile", True, True))
        # It runs before the frozen starting hypothesis: someone is waiting for exactly these bytes.
        self.assertEqual(campaign._select(campaign.proposals())["id"], "ext-good")

    def test_what_a_submission_may_not_be(self):
        campaign = self.campaign()
        path = str(self.made_outside("correct"))
        with self.assertRaisesRegex(ValueError, "may supply build, hypothesis, implementation; not bundle"):
            campaign.submit("x", "compile", {"bundle": path}, hypothesis="h")
        with self.assertRaisesRegex(ValueError, "not a file"):
            campaign.submit("x", "compile", {"build": str(self.root / "missing.json")}, hypothesis="h")
        with self.assertRaisesRegex(ValueError, "already registered"):
            campaign.submit("baseline", "compile", {"build": path}, hypothesis="h")
        self.assertFalse((campaign.root / "submissions" / "baseline").exists())
        with self.assertRaisesRegex(ValueError, "enters at one of"):
            campaign.submit("x", "public_quality", {"build": path}, hypothesis="h")
        forged = {"id": "x", "hypothesis": "h", "technique": "t", "parameters": {},
                  "submission": {"entry": "compile", "manifest": path, "sha256": "0" * 64}}
        with self.assertRaisesRegex(ValueError, "infra submit"):
            campaign.propose(forged)
        with self.assertRaisesRegex(ValueError, "not on another candidate's result"):
            infra.validate_proposal({**forged, "on_failure": ["E_NUMERICAL"]})
        self.assertFalse((campaign.root / "submissions" / "x").exists())
        self.edit("hypotheses.json", lambda p: p.append(forged))
        with self.assertRaisesRegex(ValueError, "cannot be listed in hypotheses.json"):
            Campaign.create(self.project, self.root / "other")

    def test_the_plan_runs_platform_phases_then_the_import_then_every_later_phase(self):
        self.edit("task.json", lambda t: t.update(shared_phases=[]))
        self.edit("tools.json", lambda t: t["evaluate"].update(inputs=[{"path": "heldout.txt"}]))
        (self.project / "heldout.txt").write_text("private")
        campaign = self.campaign()
        self.submit(campaign, "ext", "correct")
        proposal = campaign.proposals()[-1]
        folder = self.root / "x"
        folder.mkdir()
        (folder / "proposal.json").write_text(json.dumps(proposal))
        plan = infra.candidate_plan(campaign.frozen, proposal, folder, campaign.root)
        ids = [stage["id"] for stage in plan["stages"]]
        self.assertEqual(ids, ["inventory", "inventory_gate", "reference", "profile", "compile", "deploy", "public_quality",
                               "public_quality_gate", "public_performance", "public_performance_gate", "evaluate"])
        self.assertEqual(plan["external_stages"], ["hypothesis", "implement"])
        stages = {stage["id"]: stage for stage in plan["stages"]}
        imported = stages["compile"]
        self.assertEqual((imported["role"], imported["needs"], stages["deploy"]["needs"]), ("submission", ["profile"], ["compile"]))
        self.assertEqual(imported["submission"]["replaces"], ["hypothesis", "implement", "compile"])
        manifest = json.loads(Path(proposal["submission"]["manifest"]).read_text())
        pinned = {item["path"]: item["sha256"] for item in imported["inputs"]}
        self.assertEqual(pinned[manifest["files"][0]["stored"]], manifest["files"][0]["sha256"])
        self.assertEqual([output["id"] for output in imported["outputs"]], ["build"])
        private = str((self.project / "heldout.txt").resolve())
        self.assertNotIn(private, pinned)
        self.assertIn(private, [item["path"] for item in stages["evaluate"]["inputs"]])
        # A stored copy edited after submission is never judged, and the submission never runs.
        stored = Path(manifest["files"][0]["stored"])
        os.chmod(stored, 0o644)
        stored.write_text(json.dumps({"method": "correct", "edited": True}))
        with self.assertRaisesRegex(ValueError, "changed after it was submitted"):
            infra.candidate_plan(campaign.frozen, proposal, folder, campaign.root)
        self.assertFalse(campaign._triggered(proposal, campaign.outcomes(), campaign._stamps()))
        self.assertEqual(campaign._select(campaign.proposals())["id"], "baseline")

    def test_the_import_stage_publishes_only_the_stored_bytes(self):
        campaign = self.campaign()
        self.submit(campaign, "ext", "correct")
        manifest_path = Path(campaign.proposals()[-1]["submission"]["manifest"])
        workspace = self.root / "workspace"
        workspace.mkdir()
        self.assertEqual(submission.publish(manifest_path, workspace), {"published": ["build"], "entry": "compile"})
        self.assertEqual(json.loads((workspace / "build.json").read_text())["method"], "correct")
        # Entering at deploy with only implement's record: the framework writes deploy's own record.
        other = campaign.submit("ext-deploy", "deploy", {"implementation": str(self.made_outside("correct", "impl.json"))},
                                hypothesis="h")
        manifest = json.loads(Path(campaign.proposals()[-1]["submission"]["manifest"]).read_text())
        self.assertEqual((manifest["record"], other["submission"]["replaces"]),
                         ("deployment", ["hypothesis", "implement", "compile", "deploy"]))
        target = self.root / "workspace-deploy"
        target.mkdir()
        submission.publish(campaign.proposals()[-1]["submission"]["manifest"], target)
        record = json.loads((target / "deployment.json").read_text())
        self.assertTrue(record["submitted"])
        self.assertEqual(set(record["files"]), {"implementation"})
        stored = Path(manifest["files"][0]["stored"])
        os.chmod(stored, 0o644)
        stored.write_text("{}")
        with self.assertRaisesRegex(ValueError, "changed after it was submitted"):
            submission.publish(campaign.proposals()[-1]["submission"]["manifest"], target)

    def test_a_successor_stores_the_submissions_again_or_says_why_not(self):
        campaign = self.campaign()
        self.submit(campaign, "ext-a", "correct")
        self.submit(campaign, "ext-b", "correct", entry="deploy")
        skill = self.project / "skills/operator-engineering/SKILL.md"
        skill.write_text(skill.read_text() + "\nrevised\n")
        # The revised tools declare an output that deploy reads: a compile submission without it no longer fits.
        self.edit("tools.json", lambda t: t["compile"].update(outputs=[{"id": "bundle", "path": "{workspace}/bundle.bin"}]))
        result = campaign.rebase(self.root / "next", reason="skill revised, compile now writes a bundle")
        self.assertEqual([item["id"] for item in result["dropped_submissions"]], ["ext-a"])
        self.assertIn("must supply bundle", result["dropped_submissions"][0]["reason"])
        new = Campaign(result["successor"])
        carried = {p["id"]: p for p in new.proposals()}
        self.assertNotIn("ext-a", carried)
        manifest = json.loads(Path(carried["ext-b"]["submission"]["manifest"]).read_text())
        self.assertTrue(Path(manifest["files"][0]["stored"]).is_relative_to(new.root))
        self.assertTrue(manifest["carried_from"].startswith(str(campaign.root)))
        self.assertTrue(new._submission_intact(carried["ext-b"]))
        self.assertEqual(new.frozen["rebased_from"]["dropped_submissions"][0]["id"], "ext-a")


@LINUX
class SubmissionRunTests(SubmissionCase):
    def test_a_submission_is_judged_with_the_frozen_tools_and_delivered(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=2))
        campaign = self.campaign()
        self.submit(campaign, "ext-good", "correct")
        result = campaign.run(timeout_s=180)
        self.assertEqual(result["accepted_candidate"], "ext-good", result)
        self.assertEqual((campaign.budget()["candidates_used"], campaign.budget()["holdout_used"]), (1, 1))
        folder = campaign.root / "candidates" / "ext-good"
        plan = json.loads((folder / "workflow.json").read_text())
        self.assertNotIn("implement", [stage["id"] for stage in plan["stages"]])
        self.assertEqual(self.outcome(campaign, "ext-good")["submitted"], {"entry": "compile"})
        record = campaign.deliver(self.root / "DELIVERY.json", {"build": "build.json"}, actor="agent")
        self.assertEqual(record["oak_forge"]["candidate_id"], "ext-good")
        self.assertEqual(record["oak_forge"]["submission"]["entry"], "compile")
        self.assertEqual(record["oak_forge"]["submission"]["replaces"], ["hypothesis", "implement", "compile"])
        stored = json.loads(Path(campaign.proposals()[-1]["submission"]["manifest"]).read_text())["files"][0]
        self.assertEqual(record["oak_forge"]["artifacts"]["build"]["sha256"], stored["sha256"])
        self.assertEqual(record["oak_forge"]["holdout"]["reads_before_verdict"], 0)

    def test_a_submission_that_fails_a_public_gate_reads_nothing(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=2))
        campaign = self.campaign()
        self.submit(campaign, "ext-bad", "bad")
        result = campaign.run(timeout_s=180)
        bad = self.outcome(campaign, "ext-bad")
        self.assertEqual((bad["accepted"], bad["category"], bad["submitted"]), (False, "E_NUMERICAL", {"entry": "compile"}))
        self.assertEqual(bad["rounds"], 1)
        # Its public failure is framework-validated feedback like any candidate's: the repair follows it.
        self.assertEqual(result["accepted_candidate"], "repair-numerics", result)
        ledger = [json.loads(path.read_text())["candidate_id"]
                  for path in (self.project / ".oak-forge/holdout-ledger").glob("*.json")]
        self.assertEqual(ledger, ["repair-numerics"])

    def test_a_submission_registered_after_a_rejection_runs(self):
        self.edit("task.json", lambda t: t["budget"].update(holdout_uses=2))
        self.tool("evaluate", REJECTING.format(only_marked=True, code=0))   # rejects parameters.final == "fail"
        self.edit("hypotheses.json", lambda p: p[0]["parameters"].update(method="correct", final="fail"))
        campaign = self.campaign()
        first = campaign.run(timeout_s=180)
        self.assertEqual((first["category"], first.get("tuning_open")), ("E_FINAL_ACCEPTANCE", True), first)
        self.assertIn("infra submit", " ".join(campaign.resume()["next"]["commands"]))
        self.submit(campaign, "ext-after", "correct")
        result = campaign.run(timeout_s=180)
        self.assertEqual(result["accepted_candidate"], "ext-after", result)
        self.assertEqual(self.outcome(campaign, "ext-after")["holdout_reads_before"], 1)
        self.assertFalse((campaign.root / "candidates/repair-numerics").exists())  # frozen before the rejection

if __name__ == "__main__":
    unittest.main()
