from datetime import date,timedelta
from pathlib import Path
import json
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_editorial_autonomy import policy,require_scheduled_review,editorial_brief,scale_recommendation,POLICY

class AutonomyTests(unittest.TestCase):
    def test_scheduled_review_only_authority_and_quality_reference(self):
        for slot in ('morning','evening'):
            settings=require_scheduled_review(slot)
            self.assertTrue(settings['authorization']['final_video_approval_required'])
            self.assertFalse(settings['authorization']['topic_approval_required_for_scheduled_production'])
        with self.assertRaisesRegex(ValueError,'SLOT_NOT_AUTHORIZED'):
            require_scheduled_review('midday')
        brief=editorial_brief()
        self.assertIn('46871715159',brief)
        self.assertIn('Only the operator',brief)
        self.assertIn('no persistent branding',brief)
        self.assertIn('not reusable speech',brief)
    def test_policy_rejects_weakened_approval_or_unverified_extra_slot(self):
        for field,value in [('final_video_approval_required',False),('additional_cost_eur',5)]:
            data=policy();data['authorization'][field]=value
            with tempfile.TemporaryDirectory() as tmp:
                path=Path(tmp)/POLICY;path.parent.mkdir();path.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError,'POLICY_UNVERIFIED'):policy(tmp)
    def test_scale_is_advisory_after_real_streak_and_never_activates(self):
        days=[{'date':str(date(2026,12,1)+timedelta(days=i)),'review_delivered':True,'quality_gates_weakened':False,'verified_slots':2} for i in range(7)]
        self.assertEqual(scale_recommendation(days)['recommended'],2)
        trial=scale_recommendation(days,extra_route_verified=True)
        self.assertEqual(trial['recommended'],3);self.assertFalse(trial['extra_slots_authorized'])
        self.assertEqual(scale_recommendation(days,extra_route_verified=True,outstanding_reviews=1)['recommended'],2)
        self.assertEqual(scale_recommendation(days[:-1],extra_route_verified=True)['recommended'],2)
