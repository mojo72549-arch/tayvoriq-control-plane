from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_autonomous_editorial import plan_slot, quality_ready, authorize_payload, authority
from tayvoriq_story_profile import digest
from tayvoriq_scheduled_render import ZONE

ROOT=Path(__file__).resolve().parents[1]
NOW=datetime(2026,12,2,19,10,tzinfo=ZONE)
POLICY=json.loads((ROOT/'config/tayvoriq-editorial-autonomy-v1.json').read_text())
class AutonomyTests(unittest.TestCase):
    def put(self,root,path,data):
        p=root/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(data))
    def test_existing_paused_story_catalog_does_not_create_false_readiness(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            self.put(root,'config/tayvoriq-editorial-autonomy-v1.json',POLICY)
            self.put(root,'config/tayvoriq-story-profile.json',{'enabled':False,'episodes':['garbo'],'series':['series-test']})
            self.put(root,'config/story-series/series-test.json',{'series_id':'series-test','season_id':'s1','episodes':[{'episode_id':'e3','episode_number':3}]})
            self.put(root,'state/tayvoriq-video-archive.json',{'schema':'tayvoriq-video-archive-v1','records':[]})
            result=plan_slot(root,NOW)
            self.assertEqual(result['selection'],'TREND_RESEARCH')
            self.assertEqual(result['next_series'][0]['state'],'PREPARATION_REQUIRED')
            with self.assertRaisesRegex(ValueError,'NOT_AUTHORIZED'):
                authorize_payload({'episode_id':'e3','action_id':'auto-story-20261202-evening','requested_via':'editorial_scheduler'},root,NOW)
    def test_story_quality_reference_is_plan_specific_and_no_weakened_gates(self):
        plan={'episode_id':'e3','editorial_format':'true_story'}
        proof={'schema':'tayvoriq-plan-quality-reference-v1','plan_sha256':digest(plan),
          'implementation_sha':'a'*40,'verification_run_id':123,'reference_manifest_sha256':POLICY['quality_reference']['narration_manifest_sha256'],
          'quality_gates_weakened':False,'additional_cost_eur':0}
        for key in ('narrator_delivery_verified','real_motion_visuals_verified','spoken_captions_verified',
                    'soundtrack_mix_verified','source_quality_verified','render_smoke_verified'):
            proof[key]=True
        plan['automation_quality']=proof
        profile={'enabled':True,'contract_tests_passed':True,'implementation_sha':'a'*40}
        with patch('tayvoriq_autonomous_editorial.validate_plan'):
            self.assertTrue(quality_ready(plan,profile,POLICY))
            self.assertFalse(quality_ready({**plan,'episode_id':'changed'},profile,POLICY))
            self.assertFalse(quality_ready(plan,{**profile,'enabled':False},POLICY))
            self.assertFalse(quality_ready({**plan,'automation_quality':{**proof,'quality_gates_weakened':True}},profile,POLICY))
    def test_review_only_authority_cannot_publish_or_invent_telegram_approval(self):
        plan={'episode_id':'e3'}; action='auto-story-20261202-evening'
        proof={'schema':'tayvoriq-scheduled-story-v1','policy_sha256':digest(POLICY),'selection_id':'20261202-evening-agentv2',
            'slot':'evening','episode_id':'e3','story_plan_sha256':digest(plan),'action_id':action}
        request={'source':'story_scheduled_review','approved_via':'editorial_scheduler','request_id':'story-'+action,
            'approval_key':'story:editorial_scheduler:'+action,'slot':'evening','selection_id':'e3','story_plan_sha256':digest(plan),
            'source_context':{'story_plan':plan},'scheduled_story':proof,'telegram_message_id':None,
            'approval_required_before_youtube_publish':True,'tiktok_delivery':'telegram_manual'}
        self.assertTrue(authority(request))
        for change in ({'allow_publish':True},{'telegram_message_id':123},{'approval_required_before_youtube_publish':False},{'slot':'morning'}):
            self.assertFalse(authority({**request,**change}))

    def test_certified_unpublished_story_uses_the_existing_slot_and_requires_human_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            self.put(root,'config/tayvoriq-editorial-autonomy-v1.json',POLICY)
            self.put(root,'config/tayvoriq-story-profile.json',{'enabled':True,'episodes':['episode-three'],'series':[]})
            plan={'episode_id':'episode-three','editorial_format':'history_present'}
            self.put(root,'config/story-episodes/episode-three.json',plan)
            records=[]
            for n in range(10):
                records.append({'request_id':f'trend-{n}','run_id':n+1,'source_context_sha256':'a'*64,
                    'platforms':{'youtube':{'status':'PUBLISHED','url':'https://www.youtube.com/watch?v=ABCDEFGHIJK'}}})
            self.put(root,'state/tayvoriq-video-archive.json',{'schema':'tayvoriq-video-archive-v1','records':records})
            pointer={'state':'COMPLETED','request_id':'trend-0','golden_path_run_id':1,'source_context_sha256':'a'*64}
            self.put(root,'.github/state/tayvoriq-active-production-request.json',pointer)
            with patch('tayvoriq_autonomous_editorial.quality_ready',return_value=True):
                decision=plan_slot(root,NOW)
                self.assertEqual(decision['selection'],'CERTIFIED_STORY')
                self.assertTrue(decision['final_video_approval_required'])
                payload={'episode_id':'episode-three','action_id':'auto-story-20261202-evening','requested_via':'editorial_scheduler'}
                self.assertEqual(authorize_payload(payload,root,NOW),decision['scheduled_story'])
                self.put(root,'.github/state/tayvoriq-active-production-request.json',{**pointer,'state':'ACTIVE'})
                self.assertEqual(plan_slot(root,NOW)['reason'],'PREVIOUS_PUBLICATION_OR_REVIEW_NOT_RELEASED')
                with self.assertRaisesRegex(ValueError,'NOT_AUTHORIZED'):
                    authorize_payload(payload,root,NOW)
