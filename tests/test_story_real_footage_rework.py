import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

from tayvoriq_review_rework import QUALITY, verified_free_rework_route
from tayvoriq_story_profile import digest


def shot(provider, index):
    pexels = provider == 'pexels'
    row = dict(
        media_source=provider,
        url='https://videos.pexels.com/sample.mp4' if pexels else
            'https://d34w7g4gy10iej.cloudfront.net/sample.mp4',
        source_url='https://www.pexels.com/video/example/' if pexels else
            'https://www.dvidshub.net/video/759159/operation-husky',
        license_url='https://www.pexels.com/license/' if pexels else
            'https://www.dvidshub.net/about/copyright',
        license='Free' if pexels else 'Public Domain',
        additional_cost_eur=0, creator='Example creator', sha256='d'*64,
        layout='crop', horizontal_anchor=0.5, vertical_anchor=0.5, zoom=1.0,
        subject='Hands reaching for a letter', start_frame=0, frames=48,
    )
    row['independent_audit'] = dict(
        schema='tayvoriq-real-scene-audit-v1', origin='independent_visual_review',
        model_revision='independent-test-fixture', scene_id='opening', shot_index=index,
        asset_sha256=row['sha256'], frame_sha256=['a'*64, 'b'*64, 'c'*64],
        criteria=dict.fromkeys(QUALITY, True), historical_context_checked=not pexels,
    )
    return row


def request():
    plan = {'scenes': [{'id': 'opening'}]}
    bundle = dict(schema='tayvoriq-visual-rework-bundle-v1', source_run_id=10,
                  plan_sha256=digest(plan),
                  scenes=[dict(scene_id='opening', shots=[shot('pexels', 0), shot('dvids', 1)])])
    receipt = dict(schema='tayvoriq-scene-rework-verification-v1',
                   state='SCENE_REWORK_ASSEMBLY_VERIFIED', tests_passed=True,
                   ffmpeg_audio_preservation_passed=True, tested_sha='1'*40, run_id=20,
                   bundle_sha256=digest(bundle), all_shots_passed=True,
                   tested_encoded_audio_sha256='e'*64)
    return dict(rework_scope='scenes_only', media_cost_policy={'additional_cost_budget_eur': 0},
                audio_reuse=dict(forbid_tts=True, preserve_timing=True, source_run_id=10,
                                 audio_stream_sha256='e'*64),
                original_source_context_sha256='f'*64, source_context={'story_plan': plan},
                story_plan_sha256=digest(plan), visual_rework_bundle=bundle,
                scene_rework_route=dict(schema='tayvoriq-free-scene-route-v1', source_run_id=10,
                    original_source_context_sha256='f'*64, bundle_sha256=digest(bundle),
                    footage_montage=True, verification_receipt=receipt))


class RealFootageReworkTests(unittest.TestCase):
    def test_exact_verified_montage_accepts_pexels_and_dvids(self):
        self.assertEqual(verified_free_rework_route(request())['implementation_sha'], '1'*40)

    def test_unlicensed_or_replaced_shot_is_rejected(self):
        baseline = request()
        for field, value in (('url', 'https://example.org/new.mp4'), ('license', 'unknown')):
            data = copy.deepcopy(baseline)
            data['visual_rework_bundle']['scenes'][0]['shots'][1][field] = value
            new_hash = digest(data['visual_rework_bundle'])
            data['scene_rework_route']['bundle_sha256'] = new_hash
            data['scene_rework_route']['verification_receipt']['bundle_sha256'] = new_hash
            with self.assertRaisesRegex(ValueError, 'STORY_REAL_FOOTAGE_SOURCE_INVALID'):
                verified_free_rework_route(data)

    def test_audio_and_verified_bundle_are_bound(self):
        data = request()
        data['audio_reuse']['audio_stream_sha256'] = '8'*64
        with self.assertRaisesRegex(ValueError, 'STORY_REAL_FOOTAGE_PROOF_CHANGED'):
            verified_free_rework_route(data)


if __name__ == '__main__':
    unittest.main()
