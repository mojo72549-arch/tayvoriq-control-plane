import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_story_profile import make_request
from tayvoriq_story_progress_bridge import envelope,failure_envelope


class ProgressTests(unittest.TestCase):
    def test_documentary_stages_keep_quality_pending_after_export(self):
        plan=json.loads((Path(__file__).resolve().parents[1]/'config/story-episodes/eisenbahn-uhrzeit.json').read_text())
        request=make_request(plan,action_id='documentary-progress-test',actor='control_center',approved_at='2026-12-07T09:00:00Z')
        for stage,phase in [('VOICE_COMPLETED','voice'),('VISUALS_RUNNING','visuals'),('RENDERED','quality')]:
            with self.subTest(stage=stage):
                result=envelope(request,{'stage':stage,'at':'2026-12-07T09:01:00Z'},10,11,'2026-12-07T09:01:01Z',[])
                self.assertEqual(result['current']['phase'],phase)
                self.assertIn('voice',result['completed_phases'])
                self.assertNotIn('quality',result['completed_phases'])
                if stage=='RENDERED':
                    self.assertIn('render',result['completed_phases'])
                    self.assertEqual(result['current']['status'],'started')

    def test_speech_repair_and_final_audit_use_the_existing_bound_channel(self):
        plan=json.loads((Path(__file__).resolve().parents[1]/'config/story-episodes/eisenbahn-uhrzeit.json').read_text())
        request=make_request(plan,action_id='progress-test-story',actor='control_center',approved_at='2026-11-30T13:00:00Z')
        row={'stage':'VOICE_REPAIR_RUNNING','at':'2026-11-30T13:00:01+00:00','scene_id':plan['scenes'][6]['id']}
        progress=envelope(request,row,10,11,'2026-11-30T13:00:10+00:00',[])
        self.assertEqual(progress['current']['target'],'voice')
        self.assertEqual(progress['current']['scene'],7)
        self.assertNotIn('voice',progress['completed_phases'])
        self.assertEqual(progress['source_context_sha256'],request['source_context_sha256'])
        row['stage']='FINAL_AUDIO_AUDIT'
        progress=envelope(request,row,10,11,'2026-11-30T13:00:10+00:00',[])
        self.assertIn('render',progress['completed_phases'])
        self.assertNotIn('quality',progress['completed_phases'])
        self.assertEqual(progress['current']['phase'],'quality')

    def test_a_real_export_failure_is_published_before_the_finish_job_can_start(self):
        plan=json.loads((Path(__file__).resolve().parents[1]/'config/story-episodes/eisenbahn-uhrzeit.json').read_text())
        request=make_request(plan,action_id='failure-progress-test',actor='control_center',approved_at='2026-11-30T13:00:00Z')
        report={'schema':'tayvoriq-story-failure-v1','request_id':request['request_id'],
                'source_context_sha256':request['source_context_sha256'],'controller_run_id':10,'worker_run_id':11,
                'quality_passed':False,'quality_gates_weakened':False,'failure_code':'STORY_SPEECH_REQUIRES_REPAIR',
                'checked_at':'2026-11-30T13:01:00Z','last_observed_phase':{'stage':'FINAL_AUDIO_AUDIT','at':'2026-11-30T13:00:20Z'}}
        observed=failure_envelope(request,report,10,11,'2026-11-30T13:01:01Z')
        self.assertEqual(observed['current']['status'],'failed')
        self.assertEqual(observed['current']['phase'],'quality')
        self.assertNotIn('quality',observed['completed_phases'])
        with self.assertRaisesRegex(AssertionError,'OWNER'):
            failure_envelope(request,report,10,12,'2026-11-30T13:01:01Z')
