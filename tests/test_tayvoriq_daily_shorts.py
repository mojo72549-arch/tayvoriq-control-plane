from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import unittest
from unittest.mock import patch, Mock

from test_tayvoriq_portfolio_telegram_release import decision
import tayvoriq_daily_shorts as daily
import tayvoriq_portfolio_telegram_release as release


class DailyTest(unittest.TestCase):
    def setUp(self):
        self.day = '2026-12-17'
        self.at = datetime(2026, 12, 17, 7, tzinfo=daily.ZONE)
        self.files = {daily.POLICY: json.loads(daily.POLICY.read_text()) | {'enabled': True},
                      daily.BACKLOG: {'batches': []}, daily.STOCK: {'items': []}}
        self.decisions = {}
        self.d = self.add(123, 'morning')

    def add(self, rid, slot):
        req = 'story-' + str(rid)
        entry = decision(review_id=rid, target_date=self.day, title=req, request_id=req,
                         production_implementation_sha='c' * 40, telegram_message_id=41,
                         portfolio_delivery=dict(state='READY', message_id=41, buttons_confirmed=True),
                         files_sha256={k: f'{rid:064x}' for k in decision()['files_sha256']})
        self.decisions[str(rid)] = entry
        self.files[daily.DECISIONS / f'{rid}.json'] = entry
        self.files[daily.BACKLOG]['batches'].append(dict(slot=slot, items=[dict(
            cut_id=req, request_id=req, target_date=self.day, state='CUT_READY', topic=req,
            placement='VIDEOVORRAT', preview_run_id=rid, preview_sha256=f'{rid:064x}',
            archive='https://github.com/mojo72549-arch/shorts-agent-studio/tree/' + 'b'*40
                    + '/portfolio/telegram-cuts/example-v3',
            control_center_release=dict(id='example-v3', review_id=rid))]))
        self.files[daily.STOCK]['items'].append(dict(request_id=req, title=req, episode_id=req,
            state='STOCKED', storage_transport='private_pinned_portfolio', run_id=rid,
            head_sha='c'*40, target_date=self.day, review_run_id=rid, storage_run_id=rid))
        return entry

    def select(self):
        return daily.select(lambda path: self.files.get(path, {}), self.decisions, self.at)

    def test_evening_berlin_civil_time_and_historic_receipt(self):
        for h,m,valid in [(16,59,False),(17,0,True),(18,59,True),(19,0,False)]:
            self.assertEqual(daily.due(self.day,'evening',self.at.replace(hour=h,minute=m)),valid)
        self.assertTrue(daily.due('2027-07-12','evening',datetime(2027,7,12,15,tzinfo=timezone.utc)))
        self.assertTrue(daily.due('2026-12-16','evening',self.at.replace(day=16,hour=19)))
        self.assertFalse(daily.due('2026-12-16','evening',self.at.replace(day=16,hour=17)))

    def test_eclipse_moves_one_review_and_keeps_evening_lock(self):
        self.day = '2026-12-21'
        self.at = self.at.replace(day=21, hour=13)
        morning = self.add(125, 'morning')
        evening = self.add(50676500106, 'evening')
        sha = '807d320464f260f8acb2459390faa5bef33fea15b63fdaf443a183a073923561'
        evening.update(request_id='weltall-finsternis-v1-20261221', planned_time='13:00',
                       schedule_request=dict(mode=daily.VIA, platform='youtube', visibility='public',
                           timezone='Europe/Berlin', scheduled_for='2026-12-21T13:00:00+01:00',
                           review_id=50676500106, master_sha256=sha))
        evening['files_sha256']['short_youtube.mp4'] = sha
        self.files[daily.BACKLOG]['batches'][-1]['items'][0].update(
            request_id=evening['request_id'], preview_sha256=sha)
        self.files[daily.STOCK]['items'][-1]['request_id'] = evening['request_id']
        self.assertFalse(self.select())
        morning.update(state='APPROVED', decision_id='morning-receipt')
        self.files[daily.PUBLICATIONS / '125.json'] = dict(state='YOUTUBE_PUBLISHED',
            decision_id='morning-receipt', youtube_verification={'visibility': 'public'})
        self.assertEqual(self.select(), {'50676500106': ('publish', 'evening')})
        approved = daily.authorization(evening, 'evening', self.files[daily.POLICY], self.at)
        daily.validate_portfolio_authority(approved, '50676500106')
        self.assertTrue(daily.due(self.day, 'evening', self.at.replace(hour=14, minute=59), evening))
        for h, m in [(12, 59), (15, 0), (17, 0), (18, 30)]:
            self.assertFalse(daily.due(self.day, 'evening', self.at.replace(hour=h, minute=m), evening))
        for key, value in [('review_id', 126), ('master_sha256', 'e'*64), ('scheduled_for', '17:00')]:
            with patch.dict(evening['schedule_request'], {key: value}):
                self.assertFalse(self.select())
        with patch.dict(evening, daily_hold=True):
            self.assertFalse(self.select())
        self.files[daily.PUBLICATIONS / '50676500106.json'] = {'state': 'UPLOAD_STARTED'}
        self.assertFalse(self.select())
        self.assertFalse(daily.due('2026-12-22', 'evening', self.at.replace(day=22)))
        self.assertTrue(daily.due('2026-12-22', 'evening', self.at.replace(day=22, hour=17)))

    def test_timezone_boundary_and_expiry(self):
        self.assertEqual(self.select(), {'123': ('publish', 'morning')})
        self.assertTrue(daily.due('2027-07-12', 'morning', datetime(2027, 7, 12, 5, tzinfo=timezone.utc)))
        self.at = self.at.replace(hour=6, minute=59)
        self.assertFalse(self.select())
        self.at = self.at.replace(hour=9)
        self.assertFalse(self.select())
        self.assertFalse(daily.due('2026-12-16', 'morning', self.at.replace(day=16, hour=7)))

    def test_rejection_queue_approval_and_partial_delivery(self):
        for state in ('APPROVED', 'REJECTED', 'HELD'):
            self.d.update(state=state)
            self.assertFalse(self.select())
        self.d.update(state='PENDING')
        self.d['daily_hold'] = True
        self.assertFalse(self.select())
        del self.d['daily_hold']
        self.d['portfolio_delivery']['buttons_confirmed'] = False
        self.assertFalse(self.select())
        self.d.pop('portfolio_delivery')
        self.assertEqual(self.select(), {'123': ('queue', 'morning')})

    def test_immutable_binding_and_slot_ambiguity(self):
        master = self.files[daily.STOCK]['items'][0]
        master['state'] = 'VOICE_REPAIR_RUNNING'
        self.assertFalse(self.select())
        master['state'] = 'STOCKED'
        self.add(124, 'morning')
        self.assertFalse(self.select())

    def test_new_master_allowed_but_reused_media_and_prior_publication_block(self):
        old = deepcopy(self.d)
        old.update(review_id=122, state='REJECTED')
        self.decisions['122'] = old
        self.assertFalse(self.select())
        old['files_sha256']['short_youtube.mp4'] = 'e'*64
        self.assertTrue(self.select())
        self.files[daily.PUBLICATIONS / '122.json'] = {'state': 'UPLOAD_UNCONFIRMED'}
        self.assertFalse(self.select())

    def test_morning_before_evening(self):
        self.add(124, 'evening')
        self.at = self.at.replace(hour=17)
        self.assertFalse(self.select())
        self.d.update(state='APPROVED', decision_id='click')
        self.files[daily.PUBLICATIONS / '123.json'] = dict(state='YOUTUBE_PUBLISHED', decision_id='click',
                                                         youtube_verification={'visibility': 'public'})
        self.assertEqual(self.select(), {'124': ('publish', 'evening')})

    def test_pause_unknown_upload_and_occupied_slot(self):
        self.files[daily.POLICY]['enabled'] = False
        self.assertFalse(self.select())
        self.files[daily.POLICY]['enabled'] = True
        self.files[daily.PUBLICATIONS / '123.json'] = {'state': 'UPLOAD_STARTED'}
        self.assertFalse(self.select())
        del self.files[daily.PUBLICATIONS / '123.json']
        self.files[daily.slot_path(self.day, 'morning')] = {'review_id': 999}
        self.assertFalse(self.select())

    def test_standing_authority_cannot_act_as_a_manual_click(self):
        accepted = daily.authorization(self.d, 'morning', self.files[daily.POLICY], self.at)
        daily.validate_portfolio_authority(accepted, '123')
        self.assertIsNone(release.work_for(accepted, {}))
        with self.assertRaises(ValueError):
            daily.validate_decision(accepted, '123')
        with self.assertRaises(ValueError):
            daily.validate_portfolio_authority({**accepted, 'title': 'changed'}, '123')
        self.assertEqual(release.work_for(accepted, dict(state='YOUTUBE_UPLOADED',
                         decision_id=accepted['decision_id'])), 'verify')

    def test_automatic_upload_requires_github_schedule_on_main(self):
        with patch.dict(os.environ, GITHUB_EVENT_NAME='schedule', GITHUB_REF='refs/heads/main',
                        GITHUB_REPOSITORY='mojo72549-arch/tayvoriq-control-plane', TAYVORIQ_AUTO_PAUSED=''):
            self.assertTrue(daily.scheduled_run())
            os.environ['TAYVORIQ_AUTO_PAUSED'] = 'true'
            self.assertFalse(daily.scheduled_run())
            os.environ['TAYVORIQ_AUTO_PAUSED'] = ''
            os.environ['GITHUB_EVENT_NAME'] = 'repository_dispatch'
            os.environ['TAYVORIQ_SHORTS_EVENT'] = 'other'
            self.assertFalse(daily.scheduled_run())
            os.environ['TAYVORIQ_SHORTS_EVENT'] = 'tayvoriq_daily_shorts_tick'
            self.assertTrue(daily.scheduled_run())
            os.environ['GITHUB_EVENT_NAME'] = 'push'
            self.assertFalse(daily.scheduled_run())

    def test_one_upload_even_if_reentered_after_receipt(self):
        def read(p):
            return deepcopy(self.files.get(p, {}))

        def remote(p):
            return ({'sha': daily.digest(self.files[p])} if p in self.files else None, read(p))

        def save(p, data, old):
            self.assertEqual(remote(p)[0], old)
            self.files[p] = deepcopy(data)

        video = dict(status='uploaded', video_id='abcdefghijk', privacy_status='public',
                     confirmed_privacy_status='public', url='https://www.youtube.com/watch?v=abcdefghijk')
        submit = Mock()
        with patch.dict(os.environ, GITHUB_RUN_ID='1', TELEGRAM_CHAT_ID='1'), patch.multiple(daily, scheduled_run=lambda: True,
                local_now=lambda: self.at, snapshot=lambda root, read: deepcopy(self.decisions)), patch.multiple(
                release, read=read, read_remote=remote, write=save, api=lambda p: [],
                verify_evidence=Mock(), verify_youtube_upload_access=Mock(), youtube_result=lambda job: video,
                verify_youtube=lambda key: {'verified_at': 'confirmed'}, deliver_package=Mock(),
                telegram=Mock()), patch.object(release.subprocess, 'run', submit):
            release.run('123', Path('job'))
            release.run('123', Path('job'))
        self.assertEqual(submit.call_count, 1)
        receipt = self.files[daily.PUBLICATIONS / '123.json']
        self.assertEqual(receipt['state'], 'YOUTUBE_PUBLISHED')
        self.assertEqual(receipt['decided_via'], daily.VIA)
        self.assertEqual(receipt['authorization']['slot'], 'morning')

    def test_inventory_reminder_is_sent_once_per_day(self):
        files = {}
        def put(p, data, old):
            self.assertNotIn(p, files)
            files[p] = data
        def get(p):
            if p == daily.POLICY:
                return {}, self.files[p]
            return (dict(sha='one'), files[p]) if p in files else (None, {})
        message = Mock(return_value={'chat': {'id': 42}, 'message_id': 123})
        with patch.dict(os.environ, TELEGRAM_CHAT_ID='42'), patch.multiple(daily, scheduled_run=lambda: True,
                local_now=lambda: self.at.replace(hour=17), snapshot=lambda root, read: {}), patch.multiple(
                release, read_remote=get, write=put, read=lambda _: {}, telegram=message):
            release.inventory()
            release.inventory()
        self.assertEqual(message.call_count, 1)
        self.assertEqual(list(files.values())[0]['missing'], ['07:00', '17:00'])

    def test_rejection_just_before_reservation_wins(self):
        path = daily.DECISIONS / '123.json'
        def remote(p):
            data = self.files.get(p, {})
            if p == path:
                data = {**data, 'state': 'REJECTED'}
            return ({'sha': 'latest'}, data)
        save = Mock()
        with patch.multiple(daily, scheduled_run=lambda: True, local_now=lambda: self.at,
                    snapshot=lambda root, read: deepcopy(self.decisions)), patch.multiple(
                    release, read=lambda p: self.files.get(p, {}), read_remote=remote,
                    api=lambda p: [], write=save), patch.object(release.subprocess, 'run') as submit:
            release.scheduled_action(Path('job'), path, {'sha': 'old'}, self.d)
        save.assert_not_called()
        submit.assert_not_called()
