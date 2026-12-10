from copy import deepcopy
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import requests

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import tayvoriq_artifact_approval_notice as notice
from tayvoriq_artifact_approval import FILES


class PublishedHandoffTest(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory();self.addCleanup(self.temporary.cleanup)
        self.root=Path(self.temporary.name)
        (self.root/'short_tiktok.mp4').write_bytes(b'approved-video')
        self.caption='Beschreibung mit Quellen.\n\n#Bosch #Stuttgart #Geschichte #TAYVORIQ'
        (self.root/'tiktok_caption.txt').write_text(self.caption+'\n')
        hashes={name:'a'*64 for name in FILES}
        for name in ['short_tiktok.mp4','tiktok_caption.txt']:
            hashes[name]=hashlib.sha256((self.root/name).read_bytes()).hexdigest()
        self.decision=dict(schema='tayvoriq-artifact-approval',state='APPROVED',review_id='100',
            decision_id='click-100',telegram_message_id=10,decided_via='telegram_callback',studio_sha='b'*40,
            files_sha256=hashes,telegram_review_copies=[dict(message_id=11,chat_id='42')])
        self.publication=dict(state='YOUTUBE_PUBLISHED',review_id='100',decision_id='click-100',
            telegram_message_id=10,youtube=dict(status='uploaded',privacy_status='public',video_id='video',
                url='https://www.youtube.com/watch?v=video'))
        self.calls=[];self.saved=[];self.fail_description=False
        def telegram(method,data,files=None):
            self.calls.append((method,data,files))
            if method=='deleteMessage':return True
            if self.fail_description and method=='sendMessage' and data['text']==self.caption:
                raise ValueError('temporary delivery failure')
            result=dict(message_id=20+len(self.calls),chat=dict(id=42))
            if method=='sendDocument':result['document']=dict(file_id='verified',file_size=14)
            return result
        self.addCleanup(patch.stopall)
        patch.object(notice,'telegram',side_effect=telegram).start()
        patch.dict(os.environ,TELEGRAM_CHAT_ID='42').start()

    def run_handoff(self):
        return notice.deliver_package(self.root,self.decision,self.publication,self.saved.append)

    def test_confirmed_youtube_then_review_cleanup_then_download_and_separate_description(self):
        result=self.run_handoff()
        self.assertEqual([x[0] for x in self.calls],['deleteMessage','deleteMessage','sendMessage','sendDocument','sendMessage'])
        self.assertEqual([x[1]['message_id'] for x in self.calls[:2]],[10,11])
        self.assertNotIn('YouTube',self.calls[3][1]['caption'])
        self.assertEqual(self.calls[3][1]['protect_content'],'false')
        self.assertEqual(self.calls[4][1]['text'],self.caption)
        self.assertEqual(result['state'],'DELIVERED')
        self.publication['telegram_handoff']=result
        self.calls.clear();self.run_handoff();self.assertEqual(self.calls,[])

    def test_no_deletion_or_tiktok_package_before_verified_public_youtube_receipt(self):
        for bad in [dict(state='UPLOAD_STARTED'),dict(decision_id='different'),
                dict(youtube={**self.publication['youtube'],'privacy_status':'private'})]:
            original=deepcopy(self.publication);self.publication.update(bad)
            with self.assertRaisesRegex(ValueError,'CONFIRMED_YOUTUBE_PUBLICATION_REQUIRED'):self.run_handoff()
            self.assertEqual(self.calls,[]);self.publication=original

    def test_changed_media_is_blocked_before_deleting_review(self):
        (self.root/'short_tiktok.mp4').write_bytes(b'changed-video')
        with self.assertRaisesRegex(ValueError,'APPROVED_REVIEW_FILE_CHANGED'):self.run_handoff()
        self.assertEqual(self.calls,[])

    def test_retry_after_description_failure_keeps_the_existing_download(self):
        self.fail_description=True
        with self.assertRaisesRegex(ValueError,'temporary'):self.run_handoff()
        self.publication['telegram_handoff']=self.saved[-1]
        self.fail_description=False;self.calls.clear();self.run_handoff()
        self.assertEqual([x[0] for x in self.calls],['sendMessage'])

    def test_old_review_loses_its_buttons_and_tiktok_delivery_remains_idempotent(self):
        original = notice.telegram.side_effect
        def too_old(method, data, files=None):
            if method == 'deleteMessage' and data['message_id'] == 10:
                self.calls.append((method, data, files))
                response = requests.Response()
                response.status_code = 400
                response._content = b'{"ok":false,"description":"Bad Request: message can\'t be deleted"}'
                raise requests.HTTPError(response=response)
            return original(method, data, files)
        notice.telegram.side_effect = too_old
        result = self.run_handoff()
        self.assertEqual([x[0] for x in self.calls],
            ['deleteMessage', 'editMessageReplyMarkup', 'deleteMessage', 'sendMessage', 'sendDocument', 'sendMessage'])
        self.assertEqual(result['cleared_review_messages'], [10])
        self.assertEqual(result['deleted_review_messages'], [11])
        self.assertEqual(result['state'], 'DELIVERED')
        self.publication['telegram_handoff'] = result
        self.calls.clear()
        self.run_handoff()
        self.assertEqual(self.calls, [])


class TelegramCleanupTest(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, TELEGRAM_BOT_TOKEN='test-token')
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def response(self, status, description):
        import json
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps(dict(ok=False, description=description)).encode()
        return response

    def test_already_removed_review_or_buttons_are_safe_to_retry(self):
        for method, description in [('deleteMessage', 'message to delete not found'),
                ('editMessageReplyMarkup', 'message to edit not found'),
                ('editMessageReplyMarkup', 'message is not modified'),
                ('editMessageReplyMarkup', 'message is not modified: specified new reply markup is exactly the same')]:
            with self.subTest(method=method, description=description), patch.object(notice.requests,
                    'post', return_value=self.response(400, 'Bad Request: ' + description)):
                self.assertTrue(notice.telegram(method, dict(chat_id='42', message_id=10)))

    def test_permission_and_network_failures_are_not_treated_as_cleaned_reviews(self):
        for status, description in [(403, 'Forbidden'), (429, 'Too Many Requests'),
                (500, 'Internal Server Error'), (400, 'Bad Request: chat not found')]:
            with self.subTest(status=status), patch.object(notice.requests, 'post',
                    return_value=self.response(status, description)) as post:
                with self.assertRaises(requests.HTTPError):
                    notice.retire_review_message('42', 10)
                self.assertEqual(post.call_count, 1)


if __name__=='__main__':unittest.main()

