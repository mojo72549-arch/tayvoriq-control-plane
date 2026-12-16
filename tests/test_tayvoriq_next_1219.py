import json
import os
from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import patch
import tayvoriq_daily_shorts as daily
import tayvoriq_next_1219 as runner


class NextDayTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,18,23,10,tzinfo=daily.ZONE)
        self.data = {p:json.loads(p.read_text()) for p in (daily.POLICY,daily.BACKLOG,daily.STOCK)}
        self.data[daily.POLICY]['enabled'] = True
        self.data[daily.BACKLOG]['batches']=[]
        self.data[daily.STOCK]['items']=[]
        self.original=json.loads((daily.DECISIONS/'49672977026.json').read_text())
        for k in ('decision_id','decided_via','daily_release','decided_at','daily_hold'):
            self.original.pop(k,None)
        self.original['state']='PENDING'
        self.pub = dict(state='YOUTUBE_PUBLISHED',youtube_verification=dict(visibility='public'))
        self.private={}
        self.signals = []
        self.dispatches = []
        self.enterContext(patch.dict(os.environ,TAYVORIQ_AUTO_PAUSED=''))
        self.enterContext(patch.object(runner,'api',side_effect=self.api))
        self.enterContext(patch.object(runner,'read',side_effect=self.read))
        self.send=runner.signal
        self.enterContext(patch.object(runner,'signal',side_effect=lambda s,**kw:self.signals.append((s,kw)) or True))
        self.enterContext(patch.object(runner,'commit',side_effect=lambda head,files,slot:self.data.update(files)))

    def api(self,repo,path,*args):
        if path=='dispatches':
            self.dispatches.append(args[0])
        else:
            assert path=='git/ref/heads/main'
            return {'object':{'sha':'head'}}

    def read(self,repo,path,*args):
        return deepcopy((self.private if repo==runner.STUDIO else self.data).get(path,{}))

    def seal(self,slot,rid):
        name,title,brief,_ = runner.ORDERS[slot]
        state=dict(run_id=rid,title=title,brief_sha256=brief,state='MASTER_VERIFIED',request_id=runner.request_id(slot))
        self.private['state/tayvoriq-documentary-preparation/'+name+'.json']=state
        release=f'{name}-{rid}'
        digest=f'{rid:064x}'
        d = dict(self.original,review_id=rid,title=title,portfolio_release_id=release,studio_sha=runner.PRODUCER,
                 telegram_message_id=None,request_id=state['request_id'],files_sha256={k:digest for k in self.original['files_sha256']})
        for key in ('target_date','portfolio_delivery','production_implementation_sha'):
            d.pop(key,None)
        asset='portfolio/telegram-cuts/'+release
        self.private[asset+'/manifest.json']=dict(id=release,size_bytes=d['size_bytes'],sha256=digest,parts=1)
        self.private['state/tayvoriq-documentary-stock/'+release+'.json']=dict(schema='tayvoriq-verified-stock-v1',
            cut_id=name,state='MASTER_VERIFIED',target_date=runner.DAY,publication_authorized=False,
            review_id=rid,decision=d,preview_sha256=digest,
            archive=f"https://github.com/{runner.STUDIO}/tree/{d['studio_asset_sha']}/{asset}")

    def test_exact_window_and_pause(self):
        for other in (self.now.replace(hour=22),self.now.replace(day=19,hour=6),self.now.replace(year=2027)):
            self.assertEqual('inactive',runner.tick(other))
        with patch.dict(os.environ,TAYVORIQ_AUTO_PAUSED='true'):
            self.assertEqual('inactive',runner.tick(self.now))
        self.assertFalse(self.signals)

    def test_occupied_or_disabled(self):
        day=runner.DAY
        with patch.dict(self.data[daily.POLICY],enabled=False):
            self.assertEqual('inactive',runner.tick(self.now))
        self.data[daily.BACKLOG]['batches'].append(dict(slot='morning',items=[dict(target_date=day)]))
        with self.assertRaisesRegex(AssertionError,'SLOT_OCCUPIED'):
            runner.tick(self.now)
        self.assertFalse(self.signals)

    def test_two_dated_reviews_without_early_release(self):
        decisions={}
        for slot,rid in [('morning',101),('evening',102)]:
            self.assertEqual(slot+' signalled',runner.tick(self.now))
            self.seal(slot,rid)
            self.assertEqual(slot+' verified and queued',runner.tick(self.now))
            d=self.data[daily.DECISIONS/f'{rid}.json']
            decisions[str(rid)]=d
            self.assertEqual(d['state'],'PENDING')
            self.assertEqual({str(rid):('queue',slot)},daily.select(lambda p:self.data.get(p,{}),decisions,self.now))
            d.update(telegram_message_id=80+rid,portfolio_delivery=dict(state='READY',message_id=80+rid,buttons_confirmed=False))
            self.assertIn('waiting for Telegram',runner.tick(self.now))
            d['portfolio_delivery']['buttons_confirmed']=True
            with patch.dict(d,state='REJECTED'),self.assertRaises(AssertionError):
                runner.tick(self.now)
        self.assertEqual('both previews confirmed',runner.tick(self.now))
        self.assertEqual([s for s,_ in self.signals],['morning','evening'])
        self.assertEqual(self.dispatches,[{'event_type':'tayvoriq_daily_shorts_tick'}]*2)
        select=lambda hour:daily.select(lambda p:self.data.get(p,{}),decisions,self.now.replace(day=19,hour=hour))
        self.assertEqual(select(7),{'101':('publish','morning')})
        self.assertEqual(select(17),{})
        decisions['101']['decision_id']='confirmed'
        self.data[daily.PUBLICATIONS/'101.json']=dict(self.pub,decision_id='confirmed')
        self.assertEqual(select(17),{'102':('publish','evening')})
        self.assertEqual(select(19),{})

    def test_tampered_master_never_committed(self):
        self.seal('morning',101)
        self.private['portfolio/telegram-cuts/nudelbaum-101/manifest.json']['sha256']='1'*64
        with self.assertRaises(AssertionError):
            runner.tick(self.now)
        self.assertFalse(self.dispatches)


    def test_wrong_brief_or_paused_review(self):
        self.seal('morning',101)
        p=self.private['state/tayvoriq-documentary-preparation/nudelbaum.json']
        for fields in [dict(brief_sha256='0'*64),dict(state='STOPPED'),dict(title='other')]:
            with patch.dict(p,fields), self.assertRaises(AssertionError):
                runner.tick(self.now)
        self.assertFalse(self.signals)
        self.assertFalse(self.dispatches)

    def test_exact_signal_once(self):
        row=dict(slot='morning',producer=runner.PRODUCER,date=runner.DAY)
        with patch.object(runner,'api') as api, patch.object(runner,'read') as read:
            read.side_effect=[{},row,row,dict(row,date='other')]
            self.assertTrue(self.send('morning'))
            self.assertFalse(self.send('morning'))
            with self.assertRaisesRegex(AssertionError,'SIGNAL_CONFLICT'):
                self.send('morning')
            self.assertEqual(api.call_count,1)
            self.assertEqual(api.call_args.args[2]['branch'],runner.BRANCH)
