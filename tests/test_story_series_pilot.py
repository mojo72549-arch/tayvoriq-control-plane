import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import tayvoriq_story_profile as story
import tayvoriq_contabo_handoff as handoff


class SeriesPilotTests(unittest.TestCase):
    def request(self,actor='chat_direct_user_authorization'):
        plan=json.loads((Path(__file__).resolve().parents[1]/'config/story-episodes/eisenbahn-uhrzeit.json').read_text())
        plan.update(series_id='unglaublich-aber-passiert',episode_id='geisterarmee',episode_number=1)
        plan['production_route']=dict(schema='tayvoriq-archival-pilot-route-v1',state='ARCHIVAL_PIPELINE_VERIFIED',
            implementation_sha='b'*40,verification_run_id=123,contract_tests_passed=True,
            ffmpeg_smoke_passed=True,additional_cost_budget_eur=0,
            verification_receipt=dict(state='ARCHIVAL_PIPELINE_VERIFIED',tested_sha='b'*40,run_id=123))
        for scene in plan['scenes']:
            scene['visual']='archive'
            scene['archive_asset']=dict(media_source='dvids',additional_cost_eur=0,license='Public Domain',
                license_url='https://www.dvidshub.net/about/copyright',sha256='a'*64,
                url='https://d34w7g4gy10iej.cloudfront.net/video/source.mp4',
                source_url='https://www.dvidshub.net/video/916202/example',segments=[dict(start=60,end=70)],
                independent_audit=dict(asset_sha256='a'*64,scene_id=scene['id'],origin='independent_visual_review',
                    frame_sha256=['1'*64,'2'*64,'3'*64],historical_context_checked=True))
        return story.make_request(plan,action_id='pilot-test-approval',actor=actor,approved_at='2026-12-01T15:00:00Z')

    def test_scoped_verified_route_keeps_the_legacy_profile_paused(self):
        for actor in ('chat_direct_user_authorization','control_center'):
            request=self.request(actor)
            with patch.object(handoff,'read',return_value=dict(enabled=False,contract_tests_passed=False,implementation_sha='c'*40)):
                pin=handoff.production_pin(request)
            self.assertTrue(pin['enabled']);self.assertEqual(pin['implementation_sha'],'b'*40)

    def test_claimed_smoke_or_changed_verification_cannot_start(self):
        for change in (dict(ffmpeg_smoke_passed=False),dict(additional_cost_budget_eur=1),
                       dict(verification_receipt={}),dict(implementation_sha='c'*40)):
            request=self.request();request['series_pilot_route'].update(change)
            with self.assertRaisesRegex(ValueError,'PILOT_NOT_VERIFIED'):
                story.verified_series_pilot(request)

    def test_source_asset_or_series_changes_invalidate_the_approval(self):
        for change in ('series_id','sha256','segments'):
            request=self.request();plan=request['source_context']['story_plan']
            if change=='series_id':plan['series_id']='other'
            elif change=='sha256':plan['scenes'][0]['archive_asset']['sha256']='c'*64
            else:plan['scenes'][0]['archive_asset']['segments']=[dict(start=0,end=float('inf'))]
            with self.assertRaises((ValueError,TypeError)):
                story.verified_series_pilot(request)

    def test_resume_cannot_silently_change_the_verified_implementation(self):
        request=self.request();request['active_story_implementation_sha']='c'*40
        with patch.object(handoff,'read',return_value={}):
            with self.assertRaisesRegex(AssertionError,'PIN_CHANGED'):
                handoff.production_pin(request)

    def test_second_episode_requires_its_own_plan_receipt(self):
        plan = json.loads((Path(__file__).resolve().parents[1] / 'config/story-episodes/garbo.json').read_text())
        plan.pop('production_route', None)
        route = copy.deepcopy(self.request()['series_pilot_route'])
        route['verification_receipt'].update(episode_id='garbo', quality_gates_weakened=False,
                                             plan_sha256=story.digest(plan))
        plan['production_route'] = route
        request = story.make_request(plan, action_id='garbo-test-approval', actor='control_center',
                                     approved_at='2026-12-01T21:30:00Z')
        self.assertEqual(story.verified_series_pilot(request)['implementation_sha'], 'b'*40)
        for field in ('episode_id', 'plan_sha256'):
            invalid_plan = copy.deepcopy(plan)
            invalid_plan['production_route']['verification_receipt'].pop(field)
            invalid_request = story.make_request(invalid_plan, action_id='garbo-test-approval',
                                                 actor='control_center', approved_at='2026-12-01T21:30:00Z')
            with self.assertRaisesRegex(ValueError, 'PILOT_NOT_VERIFIED'):
                story.verified_series_pilot(invalid_request)

    def test_follow_up_can_use_the_same_route_with_its_own_plan_receipt(self):
        plan = copy.deepcopy(self.request()['source_context']['story_plan'])
        route = plan.pop('production_route')
        plan.update(episode_id='mincemeat', episode_number=3)
        route['verification_receipt'].update(episode_id='mincemeat', quality_gates_weakened=False,
                                             plan_sha256=story.digest(plan))
        plan['production_route'] = route

        def verify(candidate):
            request = story.make_request(candidate, action_id='follow-up-test-approval',
                                         actor='control_center', approved_at='2026-12-05T11:00:00Z')
            return story.verified_series_pilot(request)

        self.assertEqual(verify(plan)['implementation_sha'], 'b'*40)
        for field, value in (('episode_id', 'garbo'), ('plan_sha256', 'e'*64),
                             ('quality_gates_weakened', True)):
            invalid_plan = copy.deepcopy(plan)
            invalid_plan['production_route']['verification_receipt'][field] = value
            with self.assertRaisesRegex(ValueError, 'PILOT_NOT_VERIFIED'):
                verify(invalid_plan)

    def test_local_illustrations_use_the_bound_recording_and_visual_proof(self):
        plan = copy.deepcopy(self.request()['source_context']['story_plan'])
        route = plan.pop('production_route')
        manifest = 'd'*64
        plan.update(episode_id='mincemeat', episode_number=3, narration_profile='de-recorded-narrator-v1',
                    recorded_narration={'manifest_sha256':manifest})
        for scene in plan['scenes']:
            scene.pop('archive_asset')
            scene.pop('pexels_queries',None)
            scene.update(visual='route',local_illustration='coast')
        route.update(schema='tayvoriq-local-illustration-route-v1',state='LOCAL_ILLUSTRATION_PIPELINE_VERIFIED')
        route['verification_receipt'].update(schema='tayvoriq-local-illustration-verification-v1',
            state=route['state'],episode_id=plan['episode_id'],quality_gates_weakened=False,
            verified_visual_scenes=len(plan['scenes']),recording_manifest_sha256=manifest,plan_sha256=story.digest(plan))
        plan['production_route'] = route

        def verify(candidate):
            request = story.make_request(candidate, action_id='local-story-test-approval',
                                         actor='control_center', approved_at='2026-12-05T14:00:00Z')
            return story.verified_series_pilot(request)

        self.assertEqual(verify(plan)['implementation_sha'], 'b'*40)
        for key,value in [('recording_manifest_sha256','e'*64),('verified_visual_scenes',7),('plan_sha256','e'*64)]:
            invalid=copy.deepcopy(plan)
            invalid['production_route']['verification_receipt'][key]=value
            with self.assertRaisesRegex(ValueError,'PILOT_NOT_VERIFIED'):
                verify(invalid)
