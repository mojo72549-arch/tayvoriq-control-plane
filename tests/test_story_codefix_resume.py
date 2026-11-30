import sys
import base64
import json
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_story_dispatch import verified_codefix_version,next_watch_slot,available_codefix
import tayvoriq_story_dispatch as dispatch
import tayvoriq_contabo_handoff as handoff


class VerifiedCodefixTests(unittest.TestCase):
    def setUp(self):
        self.request={'active_story_implementation_sha':'a'*40,'story_dispatches':[{'implementation_sha':'a'*40}]}
        self.config={'profile':'story_explainer_v1','enabled':True,'contract_tests_passed':True,'implementation_sha':'b'*40}
        self.receipt={'state':'TAYVORIQ_QUALITY_GATES_PASSED','tested_sha':'b'*40,'run_id':'123',
                      'compile_passed':True,'editorial_selftests_passed':True,'all_tayvoriq_tests_passed':True,'diff_gate_passed':True}

    def test_only_a_new_actually_tested_pin_has_a_resume_budget(self):
        self.assertEqual(verified_codefix_version(self.request,self.config,self.receipt),'b'*40)
        self.receipt['tested_sha']='c'*40
        self.assertIsNone(verified_codefix_version(self.request,self.config,self.receipt))
        self.receipt['tested_sha']='b'*40
        self.request['story_codefix_resumes']=[{},{}]
        self.assertIsNone(verified_codefix_version(self.request,self.config,self.receipt))

    def test_failed_or_previously_consumed_implementation_never_renews_the_budget(self):
        self.assertIsNone(verified_codefix_version({},self.config,self.receipt))
        self.receipt['all_tayvoriq_tests_passed']=False
        self.assertIsNone(verified_codefix_version(self.request,self.config,self.receipt))
        self.receipt['all_tayvoriq_tests_passed']=True
        self.request['technical_repairs']=[{'implementation_sha':'b'*40}]
        self.assertIsNone(verified_codefix_version(self.request,self.config,self.receipt))

    def test_the_recorded_cron_slot_is_future_and_not_a_claimed_execution(self):
        self.assertEqual(next_watch_slot('2026-11-30T14:57:33Z'),'2026-11-30T15:00:00Z')
        self.assertEqual(next_watch_slot('2026-11-30T15:00:00Z'),'2026-11-30T15:05:00Z')

    def test_a_later_profile_update_does_not_change_an_already_bound_worker(self):
        with patch.object(handoff,'approved_story',return_value=True),patch.object(handoff,'read',return_value=self.config):
            selected=handoff.production_pin(self.request)
            self.assertEqual(selected['implementation_sha'],'a'*40)
            self.assertEqual(self.config['implementation_sha'],'b'*40)

    def test_a_source_revision_receipt_is_read_from_its_immutable_private_commit(self):
        config={**self.config,'verification_receipt_ref':'c'*40,
                'verification_receipt_path':'.automation/story-verifications/'+'b'*40+'.json'}
        with patch.object(dispatch,'read',return_value=config),patch.object(dispatch,'api',return_value={
                'content':base64.b64encode(json.dumps(self.receipt).encode()).decode()}) as api:
            self.assertEqual(available_codefix(self.request)['implementation_sha'],'b'*40)
            self.assertTrue(api.call_args.kwargs['private'])
            self.assertTrue(api.call_args.args[0].endswith('?ref='+'c'*40))
        config['verification_receipt_path']='../other-private-data'
        with patch.object(dispatch,'read',return_value=config),patch.object(dispatch,'api') as api:
            self.assertIsNone(available_codefix(self.request));api.assert_not_called()
