import json
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_story_profile import validate_plan

class LicensedVisualsTest(unittest.TestCase):
    def test_document_factory_and_portrait_have_explicit_short_support(self):
        root=Path(__file__).resolve().parents[1]
        for visual in ['factory','portrait','document_photo','architecture']:
            plan=json.loads((root/'config/story-episodes/stuttgart-zacke-fahrrad.json').read_text())
            plan['scenes'][0]['visual']=visual
            self.assertTrue(validate_plan(plan)['passed'])
    def test_unimplemented_visuals_stay_blocked_in_the_legacy_route(self):
        root=Path(__file__).resolve().parents[1]
        plan=json.loads((root/'config/story-episodes/eisenbahn-uhrzeit.json').read_text())
        plan['scenes'][0]['visual']='factory'
        with self.assertRaisesRegex(ValueError,'SCENE_INCOMPLETE'):validate_plan(plan)
