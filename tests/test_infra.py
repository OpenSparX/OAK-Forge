import copy
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

from oak_forge import catalog, infra
from oak_forge.campaign import Campaign
from oak_forge.infra_gate import assess, verify_evidence
from oak_forge.runtime.kernel import atomic_json, digest, sha, Kernel, alive


class InfraTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        infra.create_project(self.root / 'project', fixture=True)
        self.project = self.root / 'project'

    def tearDown(self):
        # Never let GC delete a live workspace if teardown itself is interrupted.
        self.temp._finalizer.detach()
        # Wait for terminal supervisors before removing an NFS workspace.
        for path in self.root.glob('campaign/**/runtime/config.json'):
            kernel = Kernel(str(path.parent))
            try:
                deadline = time.monotonic() + 15
                while any(alive(j['data'].get('runner')) or alive(j['data'].get('child')) for j in kernel.status()):
                    if time.monotonic() > deadline:
                        self.fail('supervisor still active after terminal receipt')
                    time.sleep(.05)
            finally:
                kernel.close()
        result = self._outcome.result
        if any(test is self for test, _ in result.errors + result.failures):
            self.temp._finalizer.detach()
            print('Infra test workspace retained: '+str(self.root),file=sys.stderr)
            return
        self.temp.cleanup()

    def edit(self, name, mutate):
        path = self.project / name
        value = json.loads(path.read_text())
        mutate(value)
        atomic_json(path, value)

    def test_unconfigured_real_platform_is_not_ready(self):
        infra.create_project(self.root / 'real')
        report = infra.planning_report(self.root / 'real')
        self.assertFalse(report['ready'])
        self.assertIn('configure target.soc_model', report['configuration_issues'])
        self.assertTrue(any(s['name'] == 'qairt-v81-workflow' for s in report['skill_selection']['requires_review']))
        self.assertFalse((self.root / 'real/runtime').exists())

    def test_task_kinds_and_fail_closed_contract(self):
        for kind in infra.KINDS:
            self.assertEqual(infra.validate_task({**json.loads((self.project/'task.json').read_text()), 'kind':kind}), [])
        self.assertNotIn('implement', infra.PHASES_BY_KIND['compiler_deployment'])
        task = json.loads((self.project / 'task.json').read_text())
        task['target']['backend'] = 'qairt-htp'
        self.assertTrue(infra.validate_task(task))
        task['acceptance']['gates']['numeric_pass'] = {'equals':False}
        self.assertIn('numerical and state correctness gates must require true', infra.validate_task(task))

    def test_skill_matching_unknown_mismatch_and_pins(self):
        task = json.loads((self.project / 'task.json').read_text())
        task['target'] = {'backend':'qairt-htp','htp_arch':'V81','soc_model':'test','sdk_version':'test'}
        selected = catalog.select([str(self.project/'skills')], task)
        self.assertEqual(len(selected['selected']),6)
        task['target']['htp_arch']='V68'
        self.assertEqual(selected['selected'][-1]['reason'],'declared_applicability_matched')
        self.assertEqual(len(catalog.select([str(self.project/'skills')],task)['excluded']),1)
        path = self.project/'skills/operator-engineering/oak-skill.json'
        path.unlink()
        self.assertEqual(len(catalog.select([str(self.project/'skills')],task)['requires_review']),1)
        self.assertTrue(catalog.pins(selected['selected']))

    def test_proposals_cannot_change_execution_or_final_contract(self):
        proposal = {'id':'test','hypothesis':'test','technique':'test','parameters':{}}
        infra.validate_proposal(proposal)
        for field in ['target','reference','acceptance','argv','budget']:
            with self.assertRaises(ValueError):
                infra.validate_proposal({**proposal,'parameters':{'nested':{field:'override'}}})
        with self.assertRaises(ValueError):
            infra.validate_proposal({**proposal,'on_failure':['E_FINAL_ACCEPTANCE']})

    def test_measurement_scope_protocol_and_evidence(self):
        task = json.loads((self.project/'task.json').read_text())
        metrics = {'numeric_pass':True,'state_exact':True,'measurement_source':task['scope'],
                   'protocol_sha256':sha(task['measurement_protocol'])}
        self.assertTrue(assess(task,'public_quality',metrics)['passed'])
        self.assertFalse(assess(task,'public_quality',{**metrics,'numeric_pass':1})['passed'])
        self.assertFalse(assess(task,'public_quality',{**metrics,'protocol_sha256':'wrong'})['passed'])
        self.assertFalse(assess(task,'public_quality',{**metrics,'measurement_source':'target_device'})['passed'])
        task['scope']='target_device'
        with self.assertRaises(ValueError):
            verify_evidence(task,metrics,self.root)
        evidence=self.root/'trace.txt';evidence.write_text('trace')
        metrics['evidence']=[{'path':str(evidence),'sha256':digest(evidence)}]
        verify_evidence(task,metrics,self.root)
        evidence.write_text('changed')
        with self.assertRaises(ValueError):
            verify_evidence(task,metrics,self.root)

    def test_freeze_rejects_skill_or_project_drift(self):
        campaign=Campaign.create(self.project,self.root/'campaign')
        path=self.project/'skills/operator-engineering/oak-skill.json'
        path.write_text(path.read_text()+' ')
        with self.assertRaises(ValueError):
            campaign.verify()

    @unittest.skipUnless(sys.platform=='linux','process execution requires Linux')
    def test_public_repair_and_resume_preserve_both_outcomes(self):
        campaign=Campaign.create(self.project,self.root/'campaign')
        self.assertEqual(campaign.run(timeout_s=.01)['status'],'paused')
        self.assertFalse(campaign.snapshot()['coordinator']['alive'])
        result=campaign.run(timeout_s=300)
        self.assertTrue(result['accepted'])
        self.assertEqual(result['accepted_candidate'],'repair-numerics')
        folders=list((campaign.root/'candidates').iterdir())
        self.assertEqual(len(folders),2)
        baseline=json.loads((campaign.root/'candidates/baseline/outcome.json').read_text())
        self.assertEqual(baseline['category'],'E_NUMERICAL')
        repaired=json.loads((campaign.root/'candidates/repair-numerics/workflow.json').read_text())
        self.assertEqual(repaired['infra']['development_feedback'],baseline['public_feedback'])
        self.assertTrue(campaign.run()['accepted'])
        self.assertEqual(campaign.budget()['candidates_used'],2)
        experience=json.loads((campaign.root/'experience.json').read_text())
        self.assertEqual(experience['status'],'draft_not_promoted_to_skill')
        self.assertEqual(experience['scope'],'cpu_protocol_fixture')

    @unittest.skipUnless(sys.platform=='linux','process execution requires Linux')
    def test_final_failure_cannot_trigger_tuning(self):
        self.edit('hypotheses.json',lambda p:p[0]['parameters'].update(method='correct'))
        # Public checks pass, deliberately reject final numerical criterion by
        # using a separate evaluator with a valid but failing final measurement.
        script=self.project/'final.py'
        script.write_text('from oak_forge.worker import WorkerContext\nfrom oak_forge.runtime.kernel import sha\nimport json\nc=WorkerContext.from_environment()\nt=json.loads((c.workspace.parent.parent/"task.json").read_text())\nc.output("measurements",{**t["target"],"numeric_pass":False,"state_exact":True,"accelerator_coverage":False,"latency_ms":1,"memory_bytes":1,"measurement_source":t["scope"],"protocol_sha256":sha(t["measurement_protocol"])})\n')
        self.edit('tools.json',lambda t:t.update(evaluate={'argv':['{python}',str(script)],'inputs':[{'path':'final.py'}]}))
        campaign=Campaign.create(self.project,self.root/'campaign')
        result=campaign.run(timeout_s=300)
        self.assertEqual(result.get('category'),'E_FINAL_ACCEPTANCE',result)
        self.assertEqual(campaign.budget()['candidates_used'],1)
        self.assertNotIn('measurements',campaign.context()['state'])
        with self.assertRaises(ValueError):
            campaign.propose({'id':'new','hypothesis':'new','technique':'new','parameters':{}})
        self.assertEqual(campaign.run()['category'],'E_FINAL_ACCEPTANCE')

    @unittest.skipUnless(sys.platform=='linux','process execution requires Linux')
    def test_candidate_budget_blocks_second_candidate(self):
        self.edit('task.json',lambda t:t['budget'].update(max_candidates=1))
        campaign=Campaign.create(self.project,self.root/'campaign')
        self.assertEqual(campaign.run(timeout_s=300)['status'],'budget_exhausted')
        self.assertEqual(campaign.budget()['candidates_used'],1)

    @unittest.skipUnless(sys.platform=='linux','process execution requires Linux')
    def test_compile_failure_stops_without_blind_search(self):
        self.edit('hypotheses.json',lambda p:p[0]['parameters'].update(method='correct'))
        self.edit('tools.json',lambda t:t.update(compile={'argv':['{python}','-c','raise SystemExit(7)']}))
        campaign=Campaign.create(self.project,self.root/'campaign')
        result=campaign.run(timeout_s=300)
        self.assertEqual(result['category'],'E_COMPILE')
        self.assertFalse(result['automatic_replan'])
        self.assertFalse(campaign.run()['accepted'])
        self.assertEqual(campaign.budget()['candidates_used'],1)

    def test_registered_proposal_and_registry_drift(self):
        campaign=Campaign.create(self.project,self.root/'campaign')
        proposal={'id':'new','hypothesis':'new','technique':'new','parameters':{},'on_failure':['E_PERFORMANCE']}
        self.assertEqual(campaign.propose(proposal)['registered'],'new')
        with self.assertRaises(ValueError):
            campaign.propose(proposal)
        (campaign.root/'registry.json').write_text('{}')
        with self.assertRaises(ValueError):
            campaign.verify()

    @unittest.skipUnless(sys.platform=='linux','coordinator execution requires Linux')
    def test_persistent_wall_budget(self):
        campaign=Campaign.create(self.project,self.root/'campaign')
        campaign.frozen['created_at']=time.time()-10000
        atomic_json(campaign.root/'campaign.json',campaign.frozen)
        atomic_json(campaign.root/'freeze.json',{'campaign_sha256':digest(campaign.root/'campaign.json')})
        campaign=Campaign(campaign.root)
        self.assertEqual(campaign.run()['status'],'budget_exhausted')
        self.assertEqual(campaign.budget()['candidates_used'],0)


if __name__=='__main__':
    unittest.main()
