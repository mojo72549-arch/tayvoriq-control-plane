from datetime import datetime,timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_autonomous_editorial import assess,load_policy,POLICY,reference_verified,research_guidance
ROOT=Path(__file__).resolve().parents[1]

class AutonomyTests(unittest.TestCase):
    def test_reference_is_bound_and_story_does_not_inherit_audio_proof(self):
        policy=load_policy(ROOT)
        archive=json.loads((ROOT/'state/tayvoriq-video-archive.json').read_text())
        self.assertTrue(reference_verified(policy,archive))
        result=assess(ROOT,datetime(2026,12,2,tzinfo=timezone.utc))
        self.assertTrue(result['final_human_approval_required'])
        self.assertFalse(result['automatic_publication'])
        self.assertFalse(result['reusable_narrator_verified'])
        self.assertEqual(result['daily_target'],2)
        self.assertEqual(result['automatic_evergreen_route'],'NOT_VERIFIED')
        self.assertIn('source-qualified topic',research_guidance(policy))
    def test_approval_and_budget_gate_cannot_be_weakened(self):
        for field,value in [('final_video_publication_approval','automatic'),('automatic_paid_spend',True)]:
            with tempfile.TemporaryDirectory() as temp:
                root=Path(temp); path=root/POLICY;path.parent.mkdir()
                policy=load_policy(ROOT);policy['authority'][field]=value
                path.write_text(json.dumps(policy))
                with self.assertRaisesRegex(ValueError,'POLICY_INVALID'):
                    load_policy(root)
    def test_mismatch_does_not_verify_reference(self):
        policy=load_policy(ROOT)
        self.assertFalse(reference_verified(policy,{'records':[{'review_id':policy['quality_reference']['review_id'],'workflow_complete':True}]}))
