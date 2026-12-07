"""Tasks that depend on each other: interface contracts, upstream deliverables, predecessors."""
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

CONTRACT = {"interface": "sum-kernel", "version": 2, "owner": "operator side",
            "conditions": {"numeric_pass": {"description": "sums equal the integer reference", "rule": {"equals": True}},
                           "state_exact": {"description": "splitting the input does not change the sum", "rule": {"equals": True}}}}
# A compile step that consumes the upstream deliverable through its placeholder.
BUILD = ("import json, sys, pathlib; outcome = json.loads((pathlib.Path(sys.argv[1]) / 'outcome.json').read_text()); "
         "pathlib.Path(sys.argv[2], 'build.json').write_text(json.dumps({'built_on': outcome['candidate_id']}))")


class TempCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.make("project")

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
            print("Dependency test workspace retained: " + str(self.root), file=sys.stderr)
            return
        self.temp.cleanup()

    def make(self, name, contract=CONTRACT, role="requires"):
        """A fixture project that provides or requires the sum-kernel interface."""
        project = self.root / name
        infra.create_project(project, fixture=True)
        (project / "contracts").mkdir()
        atomic_json(project / "contracts/sum.json", contract)
        self.edit(project, "task.json", lambda t: t.update(interfaces=[
            {"name": "sum-kernel", "path": "contracts/sum.json", "role": role, "version": contract["version"]}]))
        return project

    def edit(self, project, name, mutate):
        path = project / name
        value = json.loads(path.read_text())
        mutate(value)
        atomic_json(path, value)

    def issues(self, project=None):
        return infra.planning_report(project or self.project)["configuration_issues"]

    def contract(self, **conditions):
        value = json.loads(json.dumps(CONTRACT))
        value["conditions"].update(conditions)
        atomic_json(self.project / "contracts/sum.json", value)


class InterfaceTests(TempCase):
    def test_every_condition_of_a_contract_is_a_gate_the_framework_judges(self):
        self.assertEqual(self.issues(), [])
        self.contract(latency_ms={"rule": {"max": 5.0}})                       # the task's own gate allows 10.0
        self.assertEqual(self.issues(), ["interface sum-kernel condition latency_ms needs a final gate with the same rule"])
        self.contract(kernel_abi={"rule": {"equals": 3}})                      # no such gate at all
        self.assertEqual(self.issues(), ["interface sum-kernel condition kernel_abi needs a final gate with the same rule"])
        self.contract(accelerator_coverage={"rule": {"equals": False}})        # a final gate, but never measured in development
        self.assertEqual(self.issues(), ["interface sum-kernel condition accelerator_coverage is not measured by a public gate"])

    def test_interface_declarations_fail_closed(self):
        change = lambda mutate: (self.edit(self.project, "task.json", mutate), self.issues())[1]
        self.assertEqual(change(lambda t: t["interfaces"][0].update(version=3)),
                         ["interface sum-kernel is version 2; the task expects version 3"])
        self.assertEqual(change(lambda t: t["interfaces"][0].update(version=2, role="uses")),
                         ["interface needs name, path and role provides/requires: sum-kernel"])
        self.assertEqual(change(lambda t: t["interfaces"][0].update(role="requires", path="contracts/missing.json")),
                         ["interface contract unreadable: sum-kernel"])
        self.edit(self.project, "task.json", lambda t: t["interfaces"][0].update(path="contracts/sum.json"))
        atomic_json(self.project / "contracts/sum.json", {**CONTRACT, "version": "2"})
        self.assertEqual(self.issues(), ["interface contract needs interface, an integer version and conditions with rules: sum-kernel"])
        atomic_json(self.project / "contracts/sum.json", {**CONTRACT, "interface": "other"})
        self.assertTrue(self.issues())
        self.edit(self.project, "task.json", lambda t: t.update(interfaces={"sum-kernel": "contracts/sum.json"}))
        self.assertEqual(self.issues(), ["interfaces must list interface contracts"])

    def test_the_contract_is_frozen_and_shown_with_the_target(self):
        campaign = Campaign.create(self.project, self.root / "campaign")
        shown = campaign.digest()["target"]["interfaces"]
        self.assertEqual((shown[0]["name"], shown[0]["role"], shown[0]["version"], sorted(shown[0]["conditions"])),
                         ("sum-kernel", "requires", 2, ["numeric_pass", "state_exact"]))
        self.assertEqual(campaign.drift(), [])
        self.contract(numeric_pass={"rule": {"equals": False}})                # the other side edits its contract
        self.assertEqual(campaign.drift(), ["campaign input drift: " + str(self.project / "contracts/sum.json")])


class ConstantGateTests(TempCase):
    def found(self, text, gates=("numeric_pass", "latency_ms"), fallbacks=()):
        path = self.root / "tool.py"
        path.write_text(text)
        result = discipline.review([path], dict.fromkeys(fallbacks, "why"), self.root, set(gates))
        return [(item["line"], item["rule"]) for item in result["violations"]]

    def test_a_gate_value_written_as_a_literal_is_not_a_measurement(self):
        self.assertEqual(self.found("value = {'numeric_pass': True,\n         'latency_ms': 3.5,\n         'note': True}\n"),
                         [(1, "constant_gate_value"), (2, "constant_gate_value")])
        self.assertEqual(self.found("value = {}\nvalue['numeric_pass'] = True\nvalue['other'] = True\n"),
                         [(2, "constant_gate_value")])
        self.assertEqual(self.found("value = {'numeric_pass': bool(codes.max() <= 7), 'latency_ms': elapsed}\n"), [])
        self.assertEqual(self.found("value = {'numeric_pass': True}\n", gates=()), [])      # no gate of that name
        self.assertEqual(self.found("value = {'numeric_pass': True}  # oak-fallback: by-construction\n",
                                    fallbacks=["by-construction"]), [])

    def test_plan_reports_a_constant_gate_in_a_measuring_tool(self):
        (self.project / "measure.py").write_text("result = {'state_exact': True}\n")
        self.edit(self.project, "task.json", lambda t: t.update(discipline={}))
        self.edit(self.project, "tools.json", lambda t: t["public_quality"].update(inputs=[{"path": "measure.py"}]))
        self.assertEqual(self.issues(), ["undeclared error handling in a registered tool: measure.py:1 constant_gate_value"])


class UpstreamTests(TempCase):
    def upstream(self):
        """An operator-side campaign that provides the interface and has an accepted candidate."""
        campaign = Campaign.create(self.make("kernel-project", role="provides"), self.root / "kernel-campaign")
        self.assertTrue(campaign.run(timeout_s=240)["accepted"])
        return campaign

    def depend(self, campaign, project=None):
        project = project or self.project
        self.edit(project, "task.json", lambda t: t.update(upstream=[{"name": "kernel", "campaign": str(campaign.root)}]))
        self.edit(project, "tools.json", lambda t: t.update(compile={
            "argv": ["{python}", "-c", BUILD, "{upstream:kernel}", "{workspace}"]}))

    def test_upstream_declarations_fail_closed(self):
        change = lambda value: (self.edit(self.project, "task.json", lambda t: t.update(upstream=value)), self.issues())[1]
        self.assertEqual(change("../kernel"), ["upstream must list campaigns"])
        self.assertEqual(change([{"name": "kernel", "campaign": "../nowhere"}]), ["upstream campaign unreadable: kernel"])
        self.assertEqual(change([{"name": "bad name", "campaign": "x"}]), ["upstream needs a unique name and a campaign path: None"])
        self.assertEqual(change([{"name": "kernel", "campaign": "x", "consumes": "build.json"}]),
                         ["upstream needs a unique name and a campaign path: kernel"])
        self.assertEqual(change([{"name": "kernel", "campaign": "x", "pin": []}]),
                         ["upstream needs a unique name and a campaign path: kernel"])
        unfinished = Campaign.create(self.make("other"), self.root / "unfinished")
        atomic_json(unfinished.root / "result.json", {"status": "running"})
        self.assertEqual(change([{"name": "kernel", "campaign": str(unfinished.root)}]),
                         ["upstream kernel has no accepted candidate to build on"])
        self.edit(self.project, "task.json", lambda t: t.update(upstream=[], predecessor="../nowhere"))
        self.assertEqual(self.issues(), ["predecessor must be the path of an earlier campaign"])

    @LINUX
    def test_a_downstream_campaign_builds_on_an_upstream_deliverable_and_learns_when_it_moves(self):
        kernel = self.upstream()
        self.depend(kernel)
        self.assertEqual(self.issues(), [])
        campaign = Campaign.create(self.project, self.root / "campaign")
        link = campaign.frozen["upstream"][0]
        self.assertEqual((link["candidate_id"], link["registered"], link["provides"]), ("repair-numerics", True, ["sum-kernel"]))
        self.assertEqual(campaign.snapshot()["upstream"],
                         [{"name": "kernel", "campaign": str(kernel.root), "pinned_candidate": "repair-numerics",
                           "current_candidate": "repair-numerics", "stale": False}])
        self.assertEqual(kernel.snapshot()["dependents"],                         # the upstream knows who built on it
                         [{"campaign": str(campaign.root), "as": "kernel", "pinned_candidate": "repair-numerics", "stale": False}])
        self.assertTrue(campaign.run(timeout_s=240)["accepted"])
        built = json.loads((campaign.root / "candidates/repair-numerics/build.json").read_text())
        self.assertEqual(built, {"built_on": "repair-numerics"})                  # the placeholder reached the deliverable
        self.assertNotIn("attention", campaign.resume())
        pinned = {item["path"] for items in campaign.frozen["upstream"][0]["outputs"].values() for item in items}
        artifact = kernel.root / "candidates/repair-numerics/build.json"
        self.assertIn(str(artifact), pinned)                                      # artifacts, not only their records

        # The upstream artifact changes while its receipt and outcome stay intact. A downstream
        # stage reads the artifact, so this is drift: history stays readable and running refuses.
        original = artifact.read_bytes()
        artifact.write_text(json.dumps({"method": "edited after acceptance"}))
        self.assertEqual(campaign.drift(), ["campaign input drift: " + str(artifact)])
        with self.assertRaisesRegex(ValueError, "campaign input drift"):
            campaign.run(timeout_s=10)
        late = self.make("late")
        self.depend(kernel, late)
        self.assertIn("upstream kernel artifact no longer matches its receipt: " + str(artifact), self.issues(late))
        artifact.write_bytes(original)
        self.assertEqual(campaign.drift(), [])

        # The upstream delivers a newer candidate. Nothing this campaign pinned has changed, so it
        # is not drift; what changes is what its results can be said to hold for.
        state = json.loads((kernel.root / "result.json").read_text())
        atomic_json(kernel.root / "result.json", {**state, "accepted_candidate": "faster-kernel"})
        self.assertEqual(campaign.drift(), [])
        moved = campaign.snapshot()["upstream"][0]
        self.assertEqual((moved["stale"], moved["current_candidate"]), (True, "faster-kernel"))
        (warning,) = campaign.resume()["attention"]
        self.assertIn("upstream kernel now delivers faster-kernel; this campaign was measured against repair-numerics", warning)
        self.assertTrue(kernel.snapshot()["dependents"][0]["stale"])
        self.assertIn("1 campaign(s) built on an earlier deliverable", kernel.resume()["attention"][0])
        self.assertEqual(campaign.digest()["target"]["upstream"][0]["stale"], True)

        # Redoing the work against the new upstream starts from what the old campaign learned.
        atomic_json(kernel.root / "result.json", state)
        again = self.make("again")
        self.depend(kernel, again)
        self.edit(again, "task.json", lambda t: t.update(predecessor=str(campaign.root)))
        successor = Campaign.create(again, self.root / "successor")
        carried = successor.digest()["predecessor"]
        self.assertEqual((carried["campaign"], carried["upstream"], [c["candidate_id"] for c in carried["candidates"]]),
                         (str(campaign.root), [{"name": "kernel", "candidate_id": "repair-numerics"}], ["baseline", "repair-numerics"]))
        self.assertEqual([(d["candidate"], d["category"]) for d in carried["dead_ends"]], [("baseline", "E_NUMERICAL")])
        self.assertEqual(successor.resume()["predecessor"]["dead_ends"], 1)
        self.assertEqual(len(kernel.snapshot()["dependents"]), 2)

        # The bytes this campaign consumed are pinned: changing them is drift.
        outcome = kernel.root / "candidates/repair-numerics/outcome.json"
        atomic_json(outcome, {**json.loads(outcome.read_text()), "edited": True})
        self.assertEqual(campaign.drift(), ["campaign input drift: " + str(outcome)])

    @LINUX
    def test_a_named_consumed_file_is_pinned_and_must_lie_in_the_accepted_workspace(self):
        kernel = self.upstream()
        self.depend(kernel)
        extra = kernel.root / "candidates/repair-numerics/notes-for-downstream.txt"
        extra.write_text("tile size 64")
        consume = lambda *paths: self.edit(self.project, "task.json", lambda t: t["upstream"][0].update(consumes=list(paths)))
        consume("../baseline/build.json")
        self.assertEqual(self.issues(), ["upstream kernel consumes a file that is not in its accepted workspace: "
                                         "../baseline/build.json"])
        consume("notes-for-downstream.txt")
        self.assertEqual(self.issues(), [])
        campaign = Campaign.create(self.project, self.root / "campaign")
        self.assertEqual(campaign.frozen["upstream"][0]["outputs"]["consumes"][0]["path"], str(extra))
        extra.write_text("tile size 128")
        self.assertEqual(campaign.drift(), ["campaign input drift: " + str(extra)])

    @LINUX
    def test_both_sides_must_hold_the_same_version_of_a_shared_interface(self):
        kernel = self.upstream()
        self.depend(kernel)
        newer = {**CONTRACT, "version": 3}
        atomic_json(self.project / "contracts/sum.json", newer)
        self.edit(self.project, "task.json", lambda t: t["interfaces"][0].update(version=3))
        self.assertEqual(self.issues(), ["upstream kernel provides interface sum-kernel version 2; this task requires version 3"])
        with self.assertRaisesRegex(ValueError, "requires version 3"):
            Campaign.create(self.project, self.root / "refused")


if __name__ == "__main__":
    unittest.main()
