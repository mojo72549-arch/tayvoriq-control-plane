import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import tayvoriq_story_worker_binding as binding
from tayvoriq_story_profile import make_request


class BindingTests(unittest.TestCase):
    def test_git_snapshot_ignores_a_stale_checkout_and_rejects_wrong_workers(self):
        plan = json.loads((Path(__file__).resolve().parents[1] / 'config/story-episodes/eisenbahn-uhrzeit.json').read_text())
        request = make_request(plan, action_id='binding-test-story', actor='control_center', approved_at='2026-11-30T13:00:00Z')
        pointer = {key:request[key] for key in ('request_id','approval_key','contract_sha256','source_context_sha256')}
        pointer.update(state='ACTIVE', production_profile='story_explainer_v1', golden_path_run_id=10, execution_run_id=11)
        with tempfile.TemporaryDirectory() as tmp:
            origin, checkout = Path(tmp)/'source', Path(tmp)/'checkout'
            def git(*args):
                return subprocess.run(['git',*map(str,args)],check=True,capture_output=True,text=True)
            git('init','-b','main',origin)
            git('-C',origin,'config','user.name','Story Test')
            git('-C',origin,'config','user.email','story@example.invalid')
            path=origin/'.github/state/tayvoriq-active-production-request.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({**pointer,'execution_run_id':None}))
            git('-C',origin,'add','.')
            git('-C',origin,'commit','-m','Pending binding')
            git('clone',origin,checkout)
            path.write_text(json.dumps(pointer))
            git('-C',origin,'commit','-am','Bind accepted worker')
            observed=binding.snapshot(checkout)
            self.assertEqual(observed['execution_run_id'],11)
            self.assertTrue(binding.matches(request,observed,10,11))
            self.assertFalse(binding.matches(request,observed,10,12))
            with patch.object(binding,'snapshot',return_value={**pointer,'source_context_sha256':'0'*64}):
                with self.assertRaisesRegex(AssertionError,'BINDING_MISMATCH'):
                    binding.verify(checkout,request,10,11,attempts=1)
