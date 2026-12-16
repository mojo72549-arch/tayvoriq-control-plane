from datetime import datetime
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import tayvoriq_daily_shorts as daily
import tayvoriq_tiktok_accounts as tt
from test_tayvoriq_portfolio_telegram_release import decision


class AccountsTest(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads(daily.POLICY.read_text()) | {'enabled': True, 'tiktok_business_enabled': True}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.job = Path(tmp.name)
        self.at = datetime(2026, 12, 17, 7, tzinfo=daily.ZONE)
        pending = decision(target_date='2026-12-17', telegram_message_id=41,
                           portfolio_delivery=dict(state='READY', message_id=41, buttons_confirmed=True))
        for name, data in [('short_tiktok.mp4', b'fake'), ('tiktok_caption.txt', b'caption')]:
            (self.job / name).write_bytes(data)
            pending['files_sha256'][name] = hashlib.sha256(data).hexdigest()
        self.d = daily.authorization(pending, 'morning', self.policy, self.at)
        self.p = dict(state='YOUTUBE_PUBLISHED', review_id='123', decided_via=daily.VIA,
                      decision_id=self.d['decision_id'], authorization=self.d['daily_release'],
                      youtube_verification={'visibility': 'public'}, tiktok_status=tt.READY)
        self.api = Mock()
        self.media = Mock()
        self.media.return_value.stage.return_value = 'https://media.example.org/123.mp4?mock'
        self.media.return_value.lookup.return_value = 'private-receipt'
        self.saves = []
        self.allowed = {'privacy_level_options': ['PUBLIC_TO_EVERYONE']}

    def save(self, prev, updated):
        self.assertEqual(self.p, prev)
        self.p = updated
        self.saves.append(updated['tiktok_status'])

    def run_transfer(self):
        with patch.object(tt, 'configured', return_value=True), patch.object(daily, 'scheduled_run', return_value=True), patch.object(daily, 'local_now', return_value=self.at):
            return tt.transfer(self.job, self.d, self.p, self.policy, self.save, api=self.api, media=self.media)

    def test_explicit_feature_switch_is_required(self):
        self.policy['tiktok_business_enabled'] = False
        self.assertEqual(self.run_transfer()['tiktok_status'], tt.MANUAL)
        self.api.assert_not_called()
        self.media.assert_not_called()

    def test_settings_block_unsupported_public_post(self):
        self.api.return_value = {'privacy_level_options': ['SELF_ONLY']}
        self.assertEqual(self.run_transfer()['tiktok_status'], tt.MANUAL)
        self.media.assert_not_called()

    def test_async_completion_once_and_no_secrets_in_public_ledger(self):
        self.api.side_effect = [self.allowed, {'share_id': 'private-receipt'},
                                {'status': 'PUBLISH_COMPLETE', 'post_ids': []},
                                {'status': 'PUBLISH_COMPLETE', 'post_ids': ['1234567890123456789']}]
        self.assertEqual(self.run_transfer()['tiktok_status'], tt.PROCESSING)
        self.assertEqual(self.run_transfer()['tiktok_status'], tt.LIVE)
        self.assertEqual(self.run_transfer()['tiktok_status'], tt.LIVE)
        self.assertEqual(self.saves, [tt.STARTED, tt.PROCESSING, tt.PROCESSING, tt.LIVE])
        posts = [call for call in self.api.call_args_list if call.args[0] == 'POST']
        self.assertEqual(len(posts), 1)
        self.assertTrue(posts[0].kwargs['post_info']['is_ai_generated'])
        self.assertNotIn('private-receipt', str(self.p))
        self.assertNotIn('media.example.org', str(self.p))
        self.media.return_value.clear.assert_called_once()

    def test_uncertain_upload_never_retries(self):
        self.api.side_effect = [self.allowed, TimeoutError()]
        self.assertEqual(self.run_transfer()['tiktok_status'], tt.UNKNOWN)
        self.assertEqual(self.run_transfer()['tiktok_status'], tt.UNKNOWN)
        self.assertEqual(self.api.call_count, 2)

    def test_no_post_when_previous_runner_was_interrupted(self):
        self.p['tiktok_status'] = tt.STARTED
        self.assertEqual(self.run_transfer()['tiktok_status'], tt.UNKNOWN)
        self.api.assert_not_called()

    def test_explicit_failure_can_use_telegram(self):
        self.api.side_effect = [self.allowed, {'share_id': 'private-receipt'}, {'status': 'FAILED'}]
        self.assertEqual(self.run_transfer()['tiktok_status'], tt.FAILED)
        self.media.return_value.clear.assert_called_once()

    def test_wrong_package_or_missing_youtube_confirmation_blocks(self):
        (self.job / 'tiktok_caption.txt').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'ASSET_CHANGED'):
            self.run_transfer()
        self.p['state'] = 'YOUTUBE_UPLOADED'
        with self.assertRaisesRegex(ValueError, 'UNBOUND'):
            self.run_transfer()
        self.api.assert_not_called()
