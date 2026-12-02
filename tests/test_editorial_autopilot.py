from datetime import datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_editorial_autopilot import plan_day,scheduled_story_authority,route_ready,digest,ACTOR,SOURCE,POLICY
from tayvoriq_story_dispatch import start

NOW=datetime(2026,12,2,13,tzinfo=ZoneInfo('Europe/Berlin'))
EMPTY={'schema':'tayvoriq-video-archive-v1','records':[]}
class AutopilotTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.put(POLICY,json.loads((Path(__file__).resolve().parents[1]/POLICY).read_text()))
        self.put('state/tayvoriq-video-archive.json',EMPTY)
        self.put('config/tayvoriq-story-profile.json',{'series':['series-one'],'episodes':[]})
        self.put('config/story-series/series-one.json',{'series_id':'series-one','season_id':'s','episodes':[{'episode_id':'episode-three','episode_number':3,'title':'Next'}]})
    def put(self,path,data):
        target=self.root/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_text(json.dumps(data))
    def test_missing_plan_is_preparation_not_approval(self):
        state=plan_day(self.root,NOW,EMPTY)
        self.assertEqual(state['state'],'PREPARATION_REQUIRED')
        self.assertEqual(state['preparation_queue'][0]['episode_id'],'episode-three')
        self.assertFalse(state['publication_authorized'])
        self.assertEqual(state['human_action'],'FINAL_VIDEO_APPROVAL_ONLY')
    def test_active_or_unpublished_owner_blocks_new_request(self):
        for state,reason in [('ACTIVE','PRODUCTION_OR_RECOVERY_ACTIVE'),('COMPLETED','PREVIOUS_VIDEO_NOT_VERIFIED_PUBLISHED')]:
            self.put('.github/state/tayvoriq-active-production-request.json',{'state':state,'request_id':'prior','golden_path_run_id':1})
            self.assertEqual(plan_day(self.root,NOW,EMPTY)['reason'],reason)
    def test_count_is_bounded_even_if_requests_failed(self):
        for i in range(3):
            self.put(f'requests/r{i}.json',{'request_id':f'r{i}','status':'FAILED','approved_at':NOW.isoformat()})
        self.assertEqual(plan_day(self.root,NOW,EMPTY)['reason'],'THREE_REQUEST_LIMIT_DURING_RAMP')
    def test_scheduled_authority_never_claims_human_approval(self):
        plan={'episode_id':'example'}
        request={'request_id':'story-auto-20261202-example','source':SOURCE,'approved_via':ACTOR,'approved_at':NOW.isoformat(),
            'approval_key':'story:editorial_scheduler:auto-20261202-example','telegram_message_id':None,
            'approval_required_before_youtube_publish':True,'tiktok_delivery':'telegram_manual','source_context':{'story_plan':plan},
            'scheduled_story':{'policy_id':'editorial-autonomy-20261202','policy_sha256':'a'*64,'berlin_date':'2026-12-02',
                'episode_id':'example','plan_sha256':digest(plan),'review_only':True}}
        self.assertTrue(scheduled_story_authority(request))
        for change in ({'approval_required_before_youtube_publish':False},{'telegram_message_id':1},{'approved_via':'telegram_callback'}):
            self.assertFalse(scheduled_story_authority({**request,**change}))
        with self.assertRaisesRegex(ValueError,'STORY_SCHEDULER_INTERNAL_ONLY'):
            start({'requested_via':ACTOR})
    def test_unverified_route_does_not_start(self):
        self.assertFalse(route_ready({'episode_id':'mincemeat','production_route':{'state':'ARCHIVAL_PIPELINE_VERIFIED'}}))
