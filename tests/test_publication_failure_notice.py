import base64
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import tayvoriq_publication_failure_notice as notice


class PublicationFailureNoticeTest(unittest.TestCase):
    def setUp(self):
        self.youtube = dict(status='uploaded', privacy_status='public', video_id='yGEIGyM4UKM',
            url='https://www.youtube.com/watch?v=yGEIGyM4UKM')
        self.publication = dict(state='YOUTUBE_PUBLISHED', review_id='100', youtube=self.youtube)
        self.run_url = 'https://github.com/owner/repo/actions/runs/500'

    def test_handoff_failure_reports_the_confirmed_public_upload(self):
        text = notice.failure_message('100', self.publication, self.run_url)
        self.assertIn(self.youtube['url'], text)
        self.assertIn('Telegram-Nachbereitung offen', text)
        self.assertNotIn('Veröffentlichung gestoppt', text)
        self.assertNotIn('Upload wurde nicht als erfolgreich bestätigt', text)

    def test_unconfirmed_wrong_review_or_nonpublic_receipt_does_not_claim_publication(self):
        for bad in [dict(state='UPLOAD_STARTED'), dict(review_id='101'),
                dict(youtube={**self.youtube, 'privacy_status':'private'}),
                dict(youtube={**self.youtube, 'url':'https://example.com/'}),
                dict(youtube={**self.youtube, 'status':'failed'})]:
            with self.subTest(bad=bad):
                text = notice.failure_message('100', {**self.publication, **bad}, self.run_url)
                self.assertIn('Veröffentlichung gestoppt', text)
                self.assertNotIn(self.youtube['url'], text)

    def test_successful_upload_with_failed_remote_record_still_uses_local_receipt(self):
        text = notice.failure_message('100', {}, self.run_url,
            dict(results={'youtube_shorts':self.youtube}))
        self.assertIn(self.youtube['url'], text)
        self.assertNotIn('Veröffentlichung gestoppt', text)

    def test_report_reads_the_remote_receipt_created_after_checkout(self):
        sent = []
        def open_request(request, timeout):
            if request.get_method() == 'GET':
                self.assertIn('?ref=main', request.full_url)
                return BytesIO(json.dumps(dict(content=base64.b64encode(
                    json.dumps(self.publication).encode()).decode())).encode())
            sent.append(json.loads(request.data))
            return BytesIO(b'{"ok":true}')
        with patch.object(notice, 'urlopen', side_effect=open_request), \
                patch.object(sys, 'argv', ['notice', '100']), patch.dict(os.environ, {
                    'GITHUB_REPOSITORY':'owner/repo', 'GH_TOKEN':'test',
                    'GITHUB_SERVER_URL':'https://github.com', 'GITHUB_RUN_ID':'500',
                    'TELEGRAM_BOT_TOKEN':'test', 'TELEGRAM_CHAT_ID':'42', 'APPROVED_JOB_DIR':''}):
            notice.main()
        self.assertEqual(len(sent), 1)
        self.assertIn(self.youtube['url'], sent[0]['text'])
        self.assertNotIn('Veröffentlichung gestoppt', sent[0]['text'])


if __name__ == '__main__':
    unittest.main()
