import hashlib
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_story_editorial_policy import require_new_story_fit


class EditorialFitTest(unittest.TestCase):
    def setUp(self):
        text='Weniger arbeiten? Bosch führte 1906 den Achtstundentag ein.'
        self.plan=dict(content_type='work_history',scenes=[dict(spoken=text)],
            production_assets={'files_sha256':{'score.m4a':'a'*64}},
            music_selection=dict(profile_id='neutral_documentary',track_sha256='a'*64,
                auditioned=True,reviewer='test reviewer',fit_reason='Ruhig und sachlich zum historischen Arbeitsalltag.',
                script_sha256=hashlib.sha256(text.encode()).hexdigest()),
            growth_brief=dict(hook_candidates=['Weniger arbeiten?','Acht Stunden?','Schon 1906?'],chosen_hook='Weniger arbeiten?',
                audience_question='Warum acht Stunden?',first_frame='Authentische Bosch-Stechuhr im ersten Bild.',
                first_payoff_seconds=7,first_payoff='Bosch führte 1906 den Achtstundentag ein.'))

    def test_existing_approved_requests_are_unchanged(self):
        require_new_story_fit({},'2026-12-07T09:00:00Z')

    def test_new_order_requires_audition_and_actual_selected_audio_hash(self):
        require_new_story_fit(self.plan,'2026-12-07T13:00:00Z')
        self.plan['music_selection']['auditioned']=False
        with self.assertRaisesRegex(ValueError,'AUDITION'):
            require_new_story_fit(self.plan,'2026-12-07T13:00:00Z')
        self.plan['music_selection']['auditioned']=True
        self.plan['production_assets']['files_sha256']['score.m4a']='b'*64
        with self.assertRaisesRegex(ValueError,'ASSET_BINDING'):
            require_new_story_fit(self.plan,'2026-12-07T13:00:00Z')

    def test_unrelated_hook_and_late_payoff_are_blocked(self):
        self.plan['growth_brief']['first_payoff_seconds']=12
        with self.assertRaisesRegex(ValueError,'PAYOFF'):
            require_new_story_fit(self.plan,'2026-12-07T13:00:00Z')

    def test_the_rejected_music_cannot_be_reused_as_neutral_documentary(self):
        bad='7315dc39d497d8f0e2524158a225270b40e2556b6d8905f78ebe134efa06bf35'
        self.plan['music_selection']['track_sha256']=bad
        self.plan['production_assets']['files_sha256']['score.m4a']=bad
        with self.assertRaisesRegex(ValueError,'USER_FEEDBACK'):
            require_new_story_fit(self.plan,'2026-12-07T13:00:00Z')
