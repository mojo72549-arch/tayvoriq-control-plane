import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_story_profile import make_request
from tayvoriq_story_progress_bridge import envelope


class ProgressTests(unittest.TestCase):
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
