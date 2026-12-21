"""No platform calls. Run the V8 -> packaging -> preview -> schedule path in isolation."""
from contextlib import chdir
from datetime import datetime, timedelta, timezone
from pathlib import Path
import base64
import json
import shutil
import tempfile
import unittest
from unittest.mock import patch

import tayvoriq_platform_trends as trends
from tayvoriq_platform_plan import load, write, prepare, register, digest, validate_plan, ROOT
from tayvoriq_platform_bundle import pack, restore_pair
import tayvoriq_daily_shorts as daily
import tayvoriq_platform_intake as intake
from tayvoriq_platform_produce import accept, replay, finalize
from tayvoriq_portfolio_slot import dated_owner
from tayvoriq_portfolio_telegram_release import deliver_review, plan

BASE = Path(__file__).resolve().parents[1]
NOW = datetime(2026,12,22,6,tzinfo=timezone.utc)


def observation(n, p='youtube', h=72, views=100):
    return dict(video_id=f'{n:011d}' if p=='youtube' else str(7700000000000000000+n), platform=p,
                source=p+'_studio', scope='science_future' if n<3 else 'creator_media',
                published_at=(NOW-timedelta(hours=h)).isoformat(), observed_at=NOW.isoformat(),
                metrics=dict(views=views,retention_pct=None))


def signal(p, title):
    return dict(platform=p, url=f'https://www.{p}.com/trends', title=title, label='Test', kind='trend_rank',
                value=2, observed_at=NOW.isoformat())


class RankTest(unittest.TestCase):
    def setUp(self):
        self.items = [dict(title=x, trend_scope=x, trend_selection_score=80) for x in ('a','b')]

    def choose(self, signals):
        return trends.winners(trends.rank(self.items,'morning',signals,[],NOW))

    def test_platform_order_can_reverse(self):
        pair = self.choose([signal('youtube','b'),signal('tiktok','a')])
        self.assertEqual([x['title'] for x in pair.values()],['b','a'])

    def test_no_mirroring_without_two_native_signals(self):
        yt,tt = signal('youtube','b'),signal('tiktok','b')
        for bad in [dict(tt,url=yt['url']),dict(tt,value=85),dict(tt,value=0),
                    dict(tt,observed_at=(NOW-timedelta(hours=26)).isoformat())]:
            self.assertNotEqual(self.choose([yt,bad])['tiktok']['title'],'b')
        self.assertEqual([x['title'] for x in self.choose([yt,tt]).values()],['b','b'])

    def test_youtube_stays_in_space_even_with_a_stronger_unrelated_trend(self):
        moon, gaming = self.items
        moon.update(trend_scope='science_future', category='weltall')
        gaming.update(trend_scope='creator_media', category='gaming')
        signals = [signal('youtube','b'), signal('tiktok','b')]
        for slot in trends.HOURS:
            scores = trends.rank(self.items,slot,signals,[],NOW)
            self.assertEqual(scores['youtube'][0]['title'],'b')
            pair = trends.winners(scores,youtube_titles=trends.space_titles(self.items))
            self.assertEqual([x['title'] for x in pair.values()],['a','b'])
        # A TikTok lead on the only space story cannot force a non-space YouTube choice.
        scores = trends.rank(self.items,'morning',[signal('tiktok','a')],[],NOW)
        pair = trends.winners(scores,youtube_titles=trends.space_titles(self.items))
        self.assertEqual([x['title'] for x in pair.values()],['a','b'])
        for wrong in [dict(moon,category='labor'),dict(moon,trend_scope='business_economy')]:
            with self.assertRaisesRegex(ValueError,'YOUTUBE_SPACE_TOPIC_REQUIRED'):
                trends.winners(scores,youtube_titles=trends.space_titles([wrong,gaming]))

    def test_window_platform_and_video_deduplication(self):
        rows = [observation(0,h=h) for h in (23,24,25,29,71,73,78,167,168,173)]
        rows += [observation(0,'tiktok',24),observation(1,views=0),dict(observation(9),source='tiktok_studio')]
        known = trends.observations(rows,NOW)
        self.assertEqual([r['age_hours'] for r in known],[24,73,168,24,72])
        self.assertEqual(known[-1]['metrics']['views'],0)

    def test_learning_is_bounded_and_platform_scoped(self):
        rows = trends.observations([observation(i,views=2000 if i<3 else 20) for i in range(10)],NOW)
        self.assertTrue(0 < trends.learning(rows,'youtube','science_future','morning')[0] <= 10)
        self.assertEqual(trends.learning(rows,'tiktok','science_future','morning'),(0,0))
        self.assertEqual(trends.learning(rows[:5],'youtube','science_future','morning'),(0,0))

    def test_schedule_learns_only_from_comparable_slots(self):
        rows = []
        for i in range(12):
            item = observation(i,views=300 if i>=6 else 30)
            dt = NOW-timedelta(hours=72)+timedelta(minutes=30 if i>=6 else 0)
            rows.append(dict(item, published_at=dt.isoformat(), observed_at=(dt+timedelta(hours=72)).isoformat()))
        self.assertEqual(trends.learning(trends.observations(rows,NOW+timedelta(hours=1)),
                                        'youtube','creator_media','morning')[1],30)


def fixture(folder, brief, platform, rid):
    folder.mkdir()
    text = {'script':platform+' Einstieg', 'youtube_metadata':{'title':'YT', 'description':'a #Beispiel'},
            'tiktok_metadata':{'caption':'b #Beispiel'}}
    write(folder/'job.json',dict(github_run_id=rid, render_status='DONE',quality_report={'passed':True},
           source_context_sha256=brief['source_context_sha256'],topic=brief['title'],text_package=text))
    write(folder/'treatment.json',dict(platform=platform, brief_sha256=digest(brief), hook=text['script'],
          cover='Motiv '+platform, cut='Schnitt '+platform, first_frame='Beispiel',payoff='Test',hashtags=['#Beispiel']))
    write(folder/'publication_quality_gate.json',dict(passed=True,targets=['youtube_shorts','tiktok'],quality_gates_weakened=False))
    write(folder/'preapproval_ai_audit.json',{'passed':True})
    for name in ('short_youtube.mp4','short_tiktok.mp4','index.html','tiktok_caption.txt'):
        (folder/name).write_text(platform+name+' #Beispiel')


class DatedReleaseTest(unittest.TestCase):
    def test_private_receipt_requires_verified_run_parent_and_green_pin(self):
        day='2026-12-22'
        key=f'trends-{day}-morning'
        plan=dict(target_date=day,slot='morning')
        proof=dict(review_id=123,portfolio_release_id=key+'-123',tiktok_cut=dict(review_id=123),studio_sha='a'*40)
        run=dict(id=123,status='completed',conclusion='failure',event='push',path=intake.WORKFLOW,
                 head_branch='main',head_sha='c'*40,repository=dict(full_name=intake.STUDIO))
        def get(path):
            if path.startswith('git/ref/'):
                return {'ref':'refs/heads/portfolio/'+key,'object':{'sha':'b'*40}}
            if path.startswith('git/commits/'):
                return dict(message='Archive checked platform pair '+key+'-123',parents=[dict(sha='c'*40)])
            if path.startswith('actions/'):
                return run
            value=proof if 'binding.json' in path else plan
            return dict(type='file',encoding='base64',content=base64.b64encode(json.dumps(value).encode()))
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp), patch.object(intake,'register') as save:
            write(intake.BACKLOG,{'batches':[]})
            write(intake.GREEN,dict(implementation_sha='a'*40,full_preflight_passed=True))
            with self.assertRaisesRegex(ValueError,'UNVERIFIED_WORKER'):
                intake.receive(day,'morning',get)
            save.assert_not_called()
            run['conclusion']='success'
            self.assertTrue(intake.receive(day,'morning',get))
            save.assert_called_once_with(plan,dict(proof,studio_asset_sha='b'*40))
            self.assertEqual(intake.candidate(datetime(2026,12,21,23)),(day,'morning'))

    def test_native_finalization_preserves_contract_and_rejects_different_topic(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            h='a'*64
            b=dict(title='Neuer Zug',source_context_sha256=h,payoff='Die Auflösung')
            r=dict(request_id='test',topic=b['title'])
            contract=dict(r,source_context_sha256=h)
            text=dict(retention_contract_v5=contract,script='Wie geht das? So.',
                      youtube_metadata=dict(title='Wie geht das?',description='Die Erklärung'),
                      tiktok_metadata=dict(caption='Sieh genau hin.'),
                      scenes=[dict(spoken_chunk='Wie geht das?',visual_query='train'),
                              dict(spoken_chunk='So.',visual_query='rail')])
            write(root/'job.json',dict(text_package=text,render_status='DONE',quality_report={'passed':True},
                  variants={k:dict(text_package=text) for k in ('youtube_shorts','tiktok')}))
            write(root/'preapproval_ai_audit.json',{'passed':True})
            with patch('tayvoriq_platform_produce.subprocess.check_output',return_value=b'SHA256='+b'a'*64):
                finalize(root,'youtube',r,b,'42')
            self.assertEqual(load(root/'treatment.json',{})['hook'],'Wie geht das?')
            self.assertEqual(load(root/'job.json',{})['text_package']['retention_contract_v5'],contract)
            with self.assertRaisesRegex(ValueError,'UNCONFIRMED_RENDER'):
                finalize(root,'youtube',r,dict(b,title='Other'),'42')

    def test_real_v8_with_offline_fixtures_and_two_independent_packages(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path('tools').symlink_to(BASE/'tools',target_is_directory=True)
            Path('config').symlink_to(BASE/'config',target_is_directory=True)
            Path('state').mkdir()
            shutil.copyfile(BASE/daily.POLICY,daily.POLICY)
            write(daily.BACKLOG,{'batches':[]})
            write(daily.STOCK,{'items':[]})
            f=Path('state/tayvoriq-verified-research-morning.json')
            sample=load(BASE/'tests/fixtures/platform-research.json',{})
            now=datetime.now(trends.ZONE)
            day=str(max(now.date()+timedelta(days=1),datetime(2026,12,22).date()))
            sample.update(target_date=str(now.date()),checked_at=now.isoformat())
            for c in sample['candidates']:
                for s in c['sources']:
                    s['published_at']=(now-timedelta(hours=2)).isoformat()
            write(f,sample)
            prepare(day,'morning')
            p=load(Path('.platform-private')/f'{day}-morning.json',{})
            self.assertNotEqual(p['youtube']['title'],p['tiktok']['title'])
            self.assertEqual(p['youtube']['category'],'weltall')
            self.assertEqual(p['tiktok']['category'],'metal_tariff')
            private=Path('.platform-private')
            queue=load(private/'queue.json',{})
            with self.assertRaisesRegex(ValueError,'INVALID_QUEUE'):
                accept(dict(queue,publication_authorized=True),datetime.now(timezone.utc))
            with self.assertRaisesRegex(ValueError,'STALE_QUEUE'):
                accept(queue,datetime.now(timezone.utc)+timedelta(hours=3))
            private.rename('inbox')
            p=replay(Path('inbox'))
            for platform in trends.PLATFORMS:
                req=load(private/f'{day}-morning-{platform}-request.json',{})
                self.assertEqual(req['retention_contract_sha256'],digest({**p[platform]['retention'],
                                                                       'next_episode_queue_status':None}))
                self.assertEqual(req['source_context']['platform_production']['target'],platform)
            jobs={x:Path(x) for x in trends.PLATFORMS}
            for i, platform in enumerate(jobs):
                fixture(jobs[platform],p[platform],platform,123+i)
            asset='portfolio/telegram-cuts/test-release'
            target=Path('restored')
            with patch('tayvoriq_platform_bundle.subprocess.check_output',side_effect=['35','69','35','69']):
                proof=pack(p,jobs,'test-release',Path('studio-cut')/asset)
                proof.update(studio_sha='a'*40,studio_asset_sha='b'*40)
                register(p,proof)
                path=ROOT/'123.json'
                d=load(path,{})
                restore_pair(d,asset,target)
            self.assertNotEqual((target/'short_youtube.mp4').read_bytes(),(target/'tiktok/short_tiktok.mp4').read_bytes())
            at=datetime.fromisoformat(p['youtube']['publish_at'])
            self.assertTrue(dated_owner(Path('.'),at.date(),'morning'))
            off_topic=dict(p,youtube=dict(p['youtube'],category='robotics'))
            with self.assertRaisesRegex(ValueError,'YOUTUBE_SPACE_TOPIC_REQUIRED'):
                validate_plan(dict(d,platform_plan=off_topic,platform_plan_sha256=digest(off_topic)),'morning',at)
            self.assertEqual(plan(Path('.'),preview=at)[0]['review_id'],'123')
            with self.assertRaises(ValueError):
                validate_plan(dict(d,platform_plan_sha256='0'*64),'morning',at)
            with self.assertRaisesRegex(ValueError,'EXPIRED_BRIEF'):
                validate_plan(d,'morning',at+timedelta(days=5))
            with self.assertRaisesRegex(ValueError,'INDEPENDENT_MASTER'):
                validate_plan(dict(d,tiktok_cut=dict(d['tiktok_cut'], files_sha256={'short_tiktok.mp4':
                              d['files_sha256']['short_youtube.mp4'], **{k:v for k,v in d['tiktok_cut']['files_sha256'].items()
                              if k!='short_tiktok.mp4'}})),'morning',at)
            d['portfolio_delivery']=dict(id='abc',state='QUEUED')
            sent=[]
            def telegram(method, data, files=None):
                if method=='sendVideo':
                    sent.append(files['video'][1].read())
                    return {'message_id':10+len(sent),'chat':{'id':42},'video':{'file_id':'ok'}}
                return {'message_id':12,'reply_markup':json.loads(data['reply_markup'])}
            module='tayvoriq_portfolio_telegram_release.'
            with patch.dict('os.environ',TELEGRAM_CHAT_ID='42'), patch(module+'telegram',side_effect=telegram), \
                 patch(module+'read_remote',side_effect=lambda f:({},load(f,{}))), \
                 patch(module+'write',side_effect=lambda f,d,v:write(f,d)):
                deliver_review(target,path,{},d)
            self.assertEqual(sent,[(jobs['tiktok']/'short_tiktok.mp4').read_bytes(),(jobs['youtube']/'short_youtube.mp4').read_bytes()])
            ready=load(path,{})
            self.assertTrue(daily.ready(ready))
            self.assertEqual(daily.select(lambda f:load(f,{}),{'123':ready},at),{'123':('publish','morning')})
            approved=daily.authorization(ready,'morning',load(daily.POLICY,{}),at)
            daily.validate_portfolio_authority(approved,'123')
            ready['state']='REJECTED'
            self.assertEqual(daily.select(lambda f:load(f,{}),{'123':ready},at),{})

            from tayvoriq_tiktok_studio import claim
            slot = p['slot']
            self.assertEqual(datetime.fromisoformat(p['tiktok']['publish_at']), at+timedelta(hours=1))
            self.assertEqual(approved['daily_release']['slot'], slot)
            import tayvoriq_portfolio_telegram_release as release
            pub_path = daily.PUBLICATIONS/path.name
            write(path, approved)
            uploaded = dict(state='YOUTUBE_UPLOADED', review_id='123', decided_via=daily.VIA,
                            decision_id=approved['decision_id'], authorization=approved['daily_release'],
                            telegram_message_id=approved['telegram_message_id'],
                            youtube=dict(status='uploaded',privacy_status='public',confirmed_privacy_status='public',
                                         video_id='abcdefghijk',url='https://www.youtube.com/watch?v=abcdefghijk'))
            def backup(method, data, files=None):
                if files:
                    self.assertIn('Sicherungskopie', data['caption'])
                    self.assertEqual(files['document'][1].read(), sent[0])
                return dict(chat=dict(id=42), message_id=83, document=dict(file_id='verified'))
            with patch.dict('os.environ',TELEGRAM_CHAT_ID='42'), patch(module+'telegram'), \
                 patch.object(daily, 'scheduled_run', return_value=True), patch.object(daily, 'local_now', return_value=at), \
                 patch('tayvoriq_artifact_approval_notice.telegram', side_effect=backup), \
                 patch(module+'verify_youtube', return_value={'verified_at':at.isoformat()}), \
                 patch(module+'read_remote',side_effect=lambda f:({},load(f,{}))), \
                 patch(module+'write',side_effect=lambda f,d,v:write(f,d)):
                release.publish_or_finish(target, path, approved, {}, uploaded, 'verify')
            pub = load(pub_path,{})
            self.assertEqual(pub['tiktok_status'],'TIKTOK_STUDIO_READY')
            self.assertEqual(pub['telegram_handoff']['state'],'DELIVERED')
            self.assertIsNone(release.work_for(approved,pub))
            lock = daily.reservation(approved, slot)
            check = lambda row, time: claim(approved, row, load(daily.POLICY,{}), lock, time, Path('out'))
            with self.assertRaisesRegex(ValueError, 'NOT_STUDIO_TIME'):
                check(pub, at+timedelta(minutes=59))
            with self.assertRaisesRegex(ValueError, 'NOT_STUDIO_TIME'):
                check(pub, at+timedelta(hours=2))
            tt = at+timedelta(hours=1)
            for key, value in [('decision_id','other'), ('tiktok_status','TIKTOK_PUBLISHED'),
                               ('tiktok_status','TIKTOK_READY'), ('telegram_handoff',{}),
                               ('youtube_verification',{'visibility':'private'})]:
                with self.assertRaisesRegex(ValueError, 'STUDIO_HELD'):
                    check({**pub,key:value}, tt)
            check(pub, tt)
            self.assertEqual(Path('out/short_tiktok.mp4').read_bytes(), sent[0])
            self.assertEqual(Path('out/tiktok_caption.txt').read_bytes(), (jobs['tiktok']/'tiktok_caption.txt').read_bytes())
            with self.assertRaisesRegex(ValueError,'STUDIO_HELD'):
                check(load(Path('out/claim.json'),{}), tt)
            write(pub_path, uploaded)
            self.assertFalse(daily.prior_releases_verified(day, 'midday'))
            write(pub_path, pub)
            self.assertTrue(daily.prior_releases_verified(day, 'midday'))
            self.assertTrue(daily.prior_releases_verified(day, 'evening'))

    def test_midday_window_and_evening_guard(self):
        day = '2026-12-22'
        for hour, slot in [(8,'morning'),(9,'midday'),(12,'midday'),(13,'midday'),(14,'evening')]:
            self.assertEqual(intake.candidate(datetime(2026,12,22,hour)), (day,slot))
        self.assertTrue(daily.due('2027-07-12', 'midday', datetime(2027,7,12,10,tzinfo=timezone.utc)))
        self.assertFalse(daily.due('2026-12-21', 'midday', datetime(2026,12,21,12,tzinfo=trends.ZONE)))
        self.assertFalse(daily.due(day,'midday',datetime(2026,12,22,14,tzinfo=trends.ZONE)))
        am = dict(target_date=day, state='APPROVED', decision_id='am', telegram_message_id=41,
                  portfolio_delivery=dict(state='READY', message_id=41, buttons_confirmed=True))
        receipt = dict(state='YOUTUBE_PUBLISHED', decision_id='am', youtube_verification={'visibility':'public'})
        rows = [(am, receipt, 'morning')]
        self.assertTrue(daily.prior_releases_verified(day,'midday',rows))
        with patch.dict(am, state='PENDING'):
            self.assertFalse(daily.prior_releases_verified(day,'midday',rows))
        noon = dict(am,decision_id='noon')
        rows.append((noon,receipt,'midday'))
        self.assertFalse(daily.prior_releases_verified(day,'evening',rows))
        rows[-1]=(noon,dict(receipt,decision_id='noon'),'midday')
        self.assertTrue(daily.prior_releases_verified(day,'evening',rows))
        noon['daily_hold']=True
        self.assertFalse(daily.prior_releases_verified(day,'evening',rows))

    def test_v8_midday_preparation_needs_confirmed_morning_before_render(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path('tools').symlink_to(BASE/'tools',target_is_directory=True)
            Path('config').symlink_to(BASE/'config',target_is_directory=True)
            Path('state').mkdir()
            shutil.copyfile(BASE/daily.POLICY,daily.POLICY)
            write(daily.BACKLOG,{'batches':[]})
            sample=load(BASE/'tests/fixtures/platform-research.json',{})
            now=datetime.now(trends.ZONE)
            day=str(now.date()+timedelta(days=1))
            sample.update(target_date=str(now.date()),checked_at=now.isoformat(),slot='midday')
            for c in sample['candidates']:
                for s in c['sources']:
                    s['published_at']=(now-timedelta(hours=2)).isoformat()
            write(Path('state/tayvoriq-verified-research-midday.json'),sample)
            pair=prepare(day,'midday')
            self.assertEqual(pair['youtube']['publish_at'][11:16],'12:00')
            self.assertEqual(pair['tiktok']['publish_at'][11:16],'13:00')
            with self.assertRaisesRegex(ValueError,'PRIOR_RELEASE_UNVERIFIED'):
                accept(load(Path('.platform-private/queue.json'),{}),datetime.now(timezone.utc))
