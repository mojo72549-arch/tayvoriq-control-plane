from datetime import datetime,timedelta,timezone
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_autonomous_editorial import capacity,daily_count,prior_complete,slot_at,scheduled_authority,ZONE,ACTOR,SOURCE,REFERENCE
class AutonomousEditorialTests(unittest.TestCase):
    def setUp(self):
        self.now=datetime(2026,12,2,12,30,tzinfo=ZONE)
    def receipt(self,day,n):
        return {'request_id':f'r-{day}-{n}','run_id':n,'topic':f'topic-{n}',
            'source_context_sha256':'a'*64,'platforms':{'youtube':{'status':'PUBLISHED','url':'https://www.youtube.com/watch?v=ABCDEFGHIJK','published_at':day.isoformat()+'T12:00:00+01:00'}}}
    def test_capacity_requires_three_days_of_three_actual_publications(self):
        day=self.now.date()
        rows=[self.receipt(day-timedelta(days=i),n) for i in (1,2,3) for n in (1,2,3)]
        self.assertEqual(capacity(rows,day),4)
        self.assertEqual(capacity(rows[:-1],day),3)
        rows[0]['platforms']['youtube']['published_at']=None
        self.assertEqual(capacity(rows,day),3)
    def test_pending_or_unbound_review_never_releases_new_story(self):
        r=self.receipt(self.now.date(),1)
        p={'state':'COMPLETED','request_id':r['request_id'],'golden_path_run_id':1,'source_context_sha256':'a'*64}
        self.assertTrue(prior_complete(p,[r]))
        self.assertFalse(prior_complete({**p,'state':'ACTIVE'},[r]))
        self.assertFalse(prior_complete(p,[]))
        self.assertFalse(prior_complete({},[r]))
        self.assertFalse(prior_complete({**p,'source_context_sha256':'b'*64},[r]))
    def test_count_retries_once_and_berlin_clock(self):
        row={'topic':'Story','approved_at':self.now.isoformat(),'status':'DISPATCHED'}
        self.assertEqual(daily_count([row,{**row,'request_id':'another'}],self.now.date()),1)
        self.assertEqual(slot_at(self.now),'midday')
        self.assertEqual(slot_at(self.now.replace(hour=16)),'afternoon')
        self.assertIsNone(slot_at(self.now.replace(hour=19)))
    def test_system_authority_never_acts_as_publication_or_telegram_approval(self):
        day=self.now.date().isoformat()
        action='auto-story-'+day.replace('-','')+'-midday'
        request={'source':SOURCE,'approved_via':ACTOR,'approved_at':self.now.isoformat(),
            'request_id':'story-'+action,'approval_key':'story:'+ACTOR+':'+action,
            'telegram_message_id':None,'approval_required_before_youtube_publish':True,'tiktok_delivery':'telegram_manual',
            'selection_id':'story-a','story_plan_sha256':'a'*64,'scheduled_editorial':{
                'schema':'tayvoriq-autonomous-review-authority-v1','day':day,'slot':'midday',
                'episode_id':'story-a','plan_sha256':'a'*64,'policy_sha256':'b'*64,'reference_review_id':REFERENCE,
                'publication_authorized':False}}
        self.assertTrue(scheduled_authority(request))
        for change in ({'approval_required_before_youtube_publish':False},{'telegram_message_id':1},{'selection_id':'other'},
                       {'approved_via':'telegram_callback'},{'approved_at':self.now.replace(hour=19).isoformat()}):
            self.assertFalse(scheduled_authority({**request,**change}))
        self.assertFalse(scheduled_authority({**request,'scheduled_editorial':{**request['scheduled_editorial'],'publication_authorized':True}}))
