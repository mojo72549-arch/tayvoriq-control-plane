from datetime import datetime,timezone,timedelta
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_public_performance import collect,SCHEMA

NOW=datetime(2026,12,2,12,tzinfo=timezone.utc)
ID='ABCDEFGHIJK'
ARCHIVE={'schema':'tayvoriq-video-archive-v1','records':[{'review_id':'1','request_id':'story-1','topic':'Story',
  'source_context':{'story_plan':{'episode_id':'one'}},'platforms':{'youtube':{'status':'PUBLISHED','url':'https://www.youtube.com/watch?v='+ID}}}]}
def item(age=25,views='64'):
    return {'id':ID,'status':{'privacyStatus':'public'},'snippet':{'publishedAt':(NOW-timedelta(hours=age)).isoformat()},
            'statistics':{'viewCount':views,'likeCount':'2'}}
class PerformanceTests(unittest.TestCase):
    def test_real_public_observation_and_actual_age_checkpoint(self):
        result=collect(ARCHIVE,{},'key',now=NOW,fetcher=lambda ids,key:[item()])
        obs=result['records'][ID]['latest']
        self.assertEqual(obs['metrics']['views'],64)
        self.assertIsNone(obs['metrics']['engaged_views'])
        self.assertIsNone(obs['metrics']['comments'])
        self.assertEqual(result['records'][ID]['checkpoints']['24']['age_hours'],25)
        self.assertEqual(result['matched_windows']['24']['story'],{'n':1,'median_views':64})
        self.assertEqual(result['status'],'READY')
    def test_missed_checkpoint_is_not_backfilled(self):
        result=collect(ARCHIVE,{},'key',now=NOW,fetcher=lambda ids,key:[item(age=40)])
        self.assertEqual(result['records'][ID]['checkpoints'],{})
    def test_missing_key_and_failure_never_invent_numbers(self):
        self.assertEqual(collect(ARCHIVE,{},'',now=NOW)['status'],'API_KEY_REQUIRED')
        previous=collect(ARCHIVE,{},'key',now=NOW,fetcher=lambda ids,key:[item()])
        result=collect(ARCHIVE,previous,'key',now=NOW+timedelta(hours=1),fetcher=lambda ids,key:[])
        self.assertEqual(result['status'],'UNAVAILABLE')
        self.assertEqual(result['records'][ID]['latest']['observed_at'],NOW.isoformat())
    def test_expired_data_removed_and_private_items_excluded(self):
        previous=collect(ARCHIVE,{},'key',now=NOW,fetcher=lambda ids,key:[item()])
        self.assertEqual(collect(ARCHIVE,previous,'',now=NOW+timedelta(days=31))['records'],{})
        private=item();private['status']['privacyStatus']='private'
        self.assertEqual(collect(ARCHIVE,{},'key',now=NOW,fetcher=lambda ids,key:[private])['records'],{})
