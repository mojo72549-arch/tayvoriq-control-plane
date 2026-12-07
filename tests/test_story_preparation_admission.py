import copy,hashlib,json,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_preparation_admission import approved_plan

class PreparationAdmissionTest(unittest.TestCase):
    def setUp(self):
        root=Path(__file__).resolve().parents[1]
        plan=json.loads((root/'config/story-episodes/bosch-achtstundentag-1906.json').read_text())
        route=plan.pop('production_route');receipt=route['verification_receipt']
        self.command=dict(run_id=receipt['run_id'],head_sha=receipt['tested_sha'],episode_id=plan['episode_id'],
            action_id='bosch-achtstunden-20261207',
            script_sha256=hashlib.sha256(' '.join(s['spoken'] for s in plan['scenes']).encode()).hexdigest(),
            original_images_sha1={a['id']:a['original_sha1'] for a in plan['assets']})
        self.payload=dict(schema='tayvoriq-documentary-admission-v1',run_id=receipt['run_id'],
            head_sha=receipt['tested_sha'],quality_gates_weakened=False,plan=plan,receipt=receipt,
            media_hashes={'youtube_shorts':'a'*64,'tiktok':'b'*64})
    def test_exact_verified_episode_keeps_the_publication_gate(self):
        plan=approved_plan(self.payload,self.command)
        self.assertEqual(plan['production_route']['additional_cost_budget_eur'],0)
        self.assertFalse(plan['production_route']['verification_receipt']['quality_gates_weakened'])
    def test_different_script_worker_and_images_cannot_inherit_authorization(self):
        for patch in [dict(script_sha256='0'*64),dict(run_id=1),dict(original_images_sha1={})]:
            with self.assertRaises(AssertionError):approved_plan(self.payload,{**self.command,**patch})
    def test_weakened_or_missing_final_audio_proof_is_blocked(self):
        for patch in [dict(quality_gates_weakened=True),dict(postmux_verified=False)]:
            row=copy.deepcopy(self.payload);row['receipt'].update(patch)
            with self.assertRaises(AssertionError):approved_plan(row,self.command)
