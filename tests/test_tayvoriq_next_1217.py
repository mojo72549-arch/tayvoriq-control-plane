import json
import os
from copy import deepcopy
from datetime import datetime
import unittest
from unittest.mock import patch
import tayvoriq_daily_shorts as daily
import tayvoriq_next_1217 as runner
import tayvoriq_next_1217_api as transport


class NextDayTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,16,19,10,tzinfo=daily.ZONE)
        self.data = {p:json.loads(p.read_text()) for p in (daily.POLICY,daily.BACKLOG,daily.STOCK)}
        self.data[daily.POLICY]['enabled'] = True
        self.data[daily.BACKLOG]['batches'] = [b for b in self.data[daily.BACKLOG]['batches']
             if any(i.get('request_id')=='story-tuffi-wupper-20261216' for i in b['items'])]
        self.data[daily.STOCK]['items'] = [i for i in self.data[daily.STOCK]['items']
             if i['request_id']=='story-tuffi-wupper-20261216']
        path = daily.DECISIONS/(runner.TUFFI+'.json')
        self.original = json.loads(path.read_text())
        for k in ('decision_id','decided_via','daily_release','decided_at','daily_hold'):
            self.original.pop(k,None)
        self.original['state']='PENDING'
        self.data[path] = daily.authorization(self.original,'evening',self.data[daily.POLICY],self.now)
        self.pub = dict(state='YOUTUBE_PUBLISHED',review_id=runner.TUFFI,decision_id=self.data[path]['decision_id'],
                        youtube=dict(video_id='X1234567890',confirmed_privacy_status='public'),
                        youtube_verification=dict(video_id='X1234567890',visibility='public',embed_verified=True))
        self.data[daily.PUBLICATIONS/path.name]=self.pub
        self.prev='state/tayvoriq-documentary-preparation/wintersee.json'
        self.private = {self.prev:dict(request_id=runner.request_id('morning'),state='STOPPED',run_id=49888595615,
                head_sha='a2a2b8d3509fc6e66cd5ca80895e10ffe962ce62',
                brief_sha256='4be77c14e98680f5c1ef670f8a40e5662bd775e57395c65a6aa5dc5096624a84')}
        self.signals = []
        self.dispatches = []
        self.enterContext(patch.dict(os.environ,TAYVORIQ_AUTO_PAUSED=''))
        self.enterContext(patch.object(runner,'api',side_effect=self.api))
        self.enterContext(patch.object(runner,'read',side_effect=self.read))
        self.enterContext(patch.object(runner,'signal',side_effect=lambda s,**kw:self.signals.append((s,kw))))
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
        d = dict(self.original,review_id=rid,title=title,portfolio_release_id=release,studio_sha=runner.producer_for(slot),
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
        for other in (self.now.replace(hour=18),self.now.replace(day=17),self.now.replace(year=2027)):
            self.assertEqual('inactive',runner.tick(other))
        with patch.dict(os.environ,TAYVORIQ_AUTO_PAUSED='true'):
            self.assertEqual('inactive',runner.tick(self.now))
        self.assertFalse(self.signals)

    def test_unconfirmed_or_mismatched_upload(self):
        for value in ('UPLOAD_STARTED','YOUTUBE_UPLOADED','UPLOAD_UNCONFIRMED',None):
            self.pub['state']=value
            self.assertEqual('waiting for Tuffi',runner.tick(self.now))
        self.pub['state']='YOUTUBE_PUBLISHED'
        for change in (dict(embed_verified=False),dict(video_id='Y1234567890'),dict(visibility='private')):
            with patch.dict(self.pub['youtube_verification'],change),self.assertRaises(AssertionError):
                runner.tick(self.now)
        self.assertFalse(self.signals)

    def test_two_dated_reviews_without_early_release(self):
        decisions={}
        for slot,rid in [('morning',101),('evening',102)]:
            self.assertEqual('morning edit requested' if slot=='morning' else 'evening signalled',runner.tick(self.now))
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
        self.assertEqual(self.signals[1][1]['morning'],101)
        self.assertEqual(self.dispatches,[{'event_type':'tayvoriq_daily_shorts_tick'}]*2)
        select=lambda hour:daily.select(lambda p:self.data.get(p,{}),decisions,self.now.replace(day=17,hour=hour))
        self.assertEqual(select(7),{'101':('publish','morning')})
        self.assertEqual(select(17),{})
        decisions['101']['decision_id']='confirmed'
        self.data[daily.PUBLICATIONS/'101.json']=dict(self.pub,decision_id='confirmed')
        self.assertEqual(select(17),{'102':('publish','evening')})
        self.assertEqual(select(19),{})

    def test_tampered_master_never_committed(self):
        self.seal('morning',101)
        self.private['portfolio/telegram-cuts/wintersee-101/manifest.json']['sha256']='1'*64
        with self.assertRaises(AssertionError):
            runner.tick(self.now)
        self.assertFalse(self.dispatches)

    def test_signal_is_create_only(self):
        with patch.object(transport,'api') as request,patch.object(transport,'read') as read:
            marker=dict(slot='morning',date=runner.DAY,producer=runner.PRODUCER,video_id='X1234567890')
            read.side_effect=[{},marker,marker,marker]
            self.assertTrue(transport.signal('morning',video_id='X1234567890'))
            self.assertFalse(transport.signal('morning',video_id='X1234567890'))
            with self.assertRaises(AssertionError):
                transport.signal('morning',video_id='X1234567891')
            self.assertEqual(request.call_count,1)

    def test_only_the_superseded_morning_edit_can_be_replaced(self):
        for changed in [dict(state='MASTER_VERIFIED'), dict(brief_sha256='a'*64), dict(run_id=123), dict(head_sha='f'*40)]:
            with patch.dict(self.private[self.prev],changed),self.assertRaises(AssertionError):
                runner.tick(self.now)
        self.private.clear()
        with self.assertRaises(AssertionError):
            runner.tick(self.now)
        self.assertFalse(self.signals)

class ReadRetryTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ,GH_TOKEN='unit-test'))
        self.open=self.enterContext(patch.object(transport,'urlopen'))
        self.pause=self.enterContext(patch.object(transport.time,'sleep'))

    def test_disconnect_read_retries_once_on_success(self):
        from unittest.mock import MagicMock
        reply=MagicMock()
        reply.__enter__.return_value.read.return_value=b'{"state":"READY"}'
        self.open.side_effect=[transport.RemoteDisconnected(),reply]
        self.assertEqual(transport.api(transport.CONTROL,'contents/example'),{'state':'READY'})
        self.assertEqual(self.open.call_count,2)
        self.pause.assert_called_once_with(3)

    def test_read_retries_are_bounded(self):
        self.open.side_effect=transport.IncompleteRead(b'bad')
        with self.assertRaises(transport.IncompleteRead):
            transport.api(transport.CONTROL,'contents/example')
        self.assertEqual(self.open.call_count,3)
        self.assertEqual(self.pause.call_count,2)

    def test_ambiguous_writes_are_never_replayed(self):
        self.open.side_effect=transport.RemoteDisconnected()
        for method,body in [('POST',{}),('PATCH',{'ref':1}),('PUT',{'ref':1}),('DELETE',None)]:
            self.open.reset_mock()
            with self.assertRaises(transport.RemoteDisconnected):
                transport.api(transport.CONTROL,'test',body,method)
            self.assertEqual(self.open.call_count,1)
        self.pause.assert_not_called()
