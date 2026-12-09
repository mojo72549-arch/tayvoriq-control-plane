import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tayvoriq_artifact_approval import FILES, validate_decision
from tayvoriq_portfolio_telegram_release import DECISIONS, deliver_review, plan, verify_youtube, work_for


def decision(**changes):
    return {'schema': 'tayvoriq-artifact-approval', 'review_channel': 'portfolio_telegram',
            'review_id': 123, 'portfolio_release_id': 'example-v3', 'request_id': 'story-example',
            'studio_sha': 'a' * 40, 'studio_asset_sha': 'b' * 40, 'source_context_sha256': 'c' * 64,
            'size_bytes': 12000, 'files_sha256': {name: 'd' * 64 for name in FILES},
            'state': 'PENDING', **changes}


class PortfolioReleaseTest(unittest.TestCase):
    def test_only_durable_queue_enters_delivery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / DECISIONS / '123.json'
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(decision()))
            self.assertEqual(plan(root), [])
            path.write_text(json.dumps(decision(portfolio_delivery={'state': 'QUEUED'})))
            self.assertEqual(plan(root)[0]['asset_sha'], 'b' * 40)

    def test_video_is_bound_before_buttons_are_attached(self):
        state = decision(title='Example', portfolio_delivery={'id': 'clicked', 'state': 'QUEUED'})
        phases = []
        latest = state

        def write(path, data, file):
            nonlocal latest
            latest = data
            phases.append(('persist', data['portfolio_delivery']['state']))

        def telegram(method, body, files=None):
            phases.append(('telegram', method))
            if method == 'sendVideo':
                self.assertIn('video', files)
                self.assertNotIn('reply_markup', body)
                return {'message_id': 24, 'chat': {'id': 42}, 'video': {'file_id': 'file', 'file_size': 12000}}
            buttons = json.loads(body['reply_markup'])['inline_keyboard'][0]
            self.assertEqual(buttons[0]['callback_data'], 'tayvoriq:portfolio:approve:123')
            return {'message_id': 24, 'reply_markup': json.loads(body['reply_markup'])}

        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            (job / 'short_youtube.mp4').write_bytes(b'test')
            with patch.dict('os.environ', TELEGRAM_CHAT_ID='42'), patch(
                    'tayvoriq_portfolio_telegram_release.verify_evidence'), patch(
                    'tayvoriq_portfolio_telegram_release.write', side_effect=write), patch(
                    'tayvoriq_portfolio_telegram_release.read_remote', side_effect=lambda path: ({}, latest)), patch(
                    'tayvoriq_portfolio_telegram_release.telegram', side_effect=telegram):
                deliver_review(job, DECISIONS / '123.json', {}, state)
        self.assertEqual(phases, [('telegram', 'sendVideo'), ('persist', 'SENT'),
                                  ('telegram', 'editMessageReplyMarkup'), ('persist', 'READY')])
        self.assertTrue(latest['portfolio_delivery']['buttons_confirmed'])
        self.assertEqual(latest['telegram_message_id'], 24)
        self.assertEqual(latest['state'], 'PENDING')

    def test_only_bound_telegram_approval_can_publish(self):
        approved = decision(state='APPROVED', decision_id='click', telegram_message_id=41,
                            decided_via='telegram_callback',
                            portfolio_delivery={'state': 'READY', 'buttons_confirmed': True, 'message_id': 41})
        validate_decision(approved, '123')
        for change in ({'decided_via': 'control_center'}, {'telegram_message_id': 42},
                       {'portfolio_delivery': {'state': 'QUEUED'}}, {'state': 'PENDING'}):
            with self.assertRaises(ValueError):
                validate_decision({**approved, **change}, '123')

    def test_work_resumes_without_another_youtube_upload(self):
        approved = decision(state='APPROVED', decision_id='click')
        ledger = {'decision_id': 'click'}
        self.assertEqual(work_for(approved, {}), 'publish')
        for state in ('UPLOAD_STARTED', 'UPLOAD_UNCONFIRMED'):
            self.assertIsNone(work_for(approved, {**ledger, 'state': state}))
        self.assertEqual(work_for(approved, {**ledger, 'state': 'YOUTUBE_UPLOADED'}), 'verify')
        self.assertEqual(work_for(approved, {**ledger, 'state': 'YOUTUBE_PUBLISHED'}), 'handoff')
        self.assertIsNone(work_for(approved, {**ledger, 'state': 'YOUTUBE_PUBLISHED',
                                             'telegram_handoff': {'state': 'DELIVERED'}}))
        self.assertIsNone(work_for(approved, {'state': 'YOUTUBE_UPLOADED', 'decision_id': 'other-click'}))

    def test_public_verification_waits_for_matching_processed_video(self):
        video_id = 'abcdefghijk'

        class Response:
            ok = True

            def __init__(self, rows):
                self.rows = rows

            def json(self):
                return {'items': self.rows}

        def row(id, privacy, upload):
            return {'id': id, 'status': {'privacyStatus': privacy, 'uploadStatus': upload}}

        results = iter([Response([]), Response([row(video_id, 'private', 'processed')]),
                        Response([row(video_id, 'public', 'uploaded')]),
                        Response([row('lmnopqrstuv', 'public', 'processed')]),
                        Response([row(video_id, 'public', 'processed')])])
        with patch('tayvoriq_portfolio_telegram_release.now', return_value='2026-12-09T15:00:00+00:00'):
            data = verify_youtube(video_id, 'fake-key', request=lambda *a, **k: next(results), pause=lambda _: None)
        self.assertEqual(data['video_id'], video_id)
        self.assertEqual(data['visibility'], 'public')
        self.assertIsNone(verify_youtube(video_id, 'fake-key', request=lambda *a, **k: Response([]), pause=lambda _: None))


if __name__ == '__main__':
    unittest.main()
