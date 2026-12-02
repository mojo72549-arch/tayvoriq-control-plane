import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_explicit_editorial_trial import authority, binding, TRIAL_ID, SELECTION, REQUEST_ID, ACTOR
from tayvoriq_editorial_council import digest
from tayvoriq_scheduled_render import scheduled_authority
class TrialTests(unittest.TestCase):
    def fixture(self):
        report={'selection_id':SELECTION,'status':'ADVISORY_COMPLETE','disposition':'PROPOSALS_AVAILABLE',
            'source_context_sha256':'a'*64,'can_publish':False,'quality_verified':False,
            'quality_gates_weakened':False,'messages':[{}, {}, {}, {}]}
        proof={'origin':'verification','selection':SELECTION,'slot':'evening','topic':'','trial_id':TRIAL_ID,
            'controller':'123','attempt':'1','worker_run_id':456,'revision':'a'*40,
            'selection_sha256':'b'*64,'audit_sha256':'c'*64,'editorial_council_sha256':digest(report)}
        return {'source':'scheduled_slot_research','approved_via':ACTOR,'request_id':REQUEST_ID,
            'selection_id':SELECTION,'slot':'evening','trend_id':'1','approval_key':'trial:'+TRIAL_ID+':trend:1',
            'telegram_message_id':None,'approval_required_before_youtube_publish':True,'tiktok_delivery':'telegram_manual',
            'source_context_sha256':'a'*64,'editorial_council':report,'scheduled_research':proof}
    def test_exact_trial_only_review_authority(self):
        row=self.fixture()
        self.assertTrue(authority(row))
        self.assertTrue(scheduled_authority(row))
        for change in ({'request_id':'another'},{'allow_publish':True},{'telegram_message_id':1},
                       {'approval_required_before_youtube_publish':False},{'editorial_council':{}},
                       {'source_context_sha256':'b'*64}):
            self.assertFalse(scheduled_authority({**row,**change}))
        self.assertFalse(binding({**row['scheduled_research'],'selection':'20261202-evening-agentv2'}))
