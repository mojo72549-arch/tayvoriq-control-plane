import copy
import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('motion', ROOT / 'tools/tayvoriq_everyday_motion_plan.py')
motion = importlib.util.module_from_spec(spec)
spec.loader.exec_module(motion)


class MotionContract(unittest.TestCase):
    def setUp(self):
        self.plans = [json.loads(p.read_text()) for p in sorted((ROOT / 'config/story-episodes').glob('alltag-*.json'))]

    def test_complete_duration_and_unbroken_identity_bindings(self):
        for original in self.plans:
            plan = motion.compile_episode(original)
            self.assertEqual(sum(s['to_frame'] - s['from_frame'] for s in plan['shots']), 75 * 24)
            self.assertEqual(plan['shots'][0]['from_frame'], 0)
            self.assertEqual(plan['shots'][-1]['to_frame'], 75 * 24)
            refs = {r['id'] for r in plan['character_references']}
            for i, shot in enumerate(plan['shots']):
                self.assertLessEqual(shot['duration_sec'], 5)
                self.assertTrue(set(shot['reference_ids']).issubset(refs))
                self.assertEqual(shot['reference_state'], 'MEDIA_CONTINUITY_NOT_VERIFIED')
                if i: self.assertEqual(shot['from_frame'], plan['shots'][i - 1]['to_frame'])

    def test_budget_and_production_do_not_become_authorized_by_preparation(self):
        request = motion.batch(self.plans)
        self.assertFalse(request['compute_authorized'])
        self.assertEqual(request['budget']['approved_total'], 0)
        self.assertEqual(request['budget']['proposed_total_cap'], 0)
        self.assertFalse(request['budget']['paid_compute_allowed'])
        self.assertFalse(request['budget']['paid_api_allowed'])
        self.assertFalse(request['budget']['paid_credits_allowed'])
        self.assertEqual(request['state'], 'FREE_MEDIA_MATCH_REQUIRED')
        self.assertTrue(all(not p['production_started'] and not p['implementation_verified']
                            for p in request['episodes']))

    def test_unlabeled_fiction_changed_script_and_missing_identity_are_rejected(self):
        for field, value in [('fiction_disclosure', ''), ('script', 'changed'), ('characters', [])]:
            plan = copy.deepcopy(self.plans[0])
            plan[field] = value
            with self.assertRaises(ValueError): motion.compile_episode(plan)

    def test_timing_gap_is_rejected(self):
        plan = copy.deepcopy(self.plans[0])
        plan['scenes'][1]['from'] += 1
        with self.assertRaises(ValueError): motion.compile_episode(plan)


if __name__ == '__main__': unittest.main()
