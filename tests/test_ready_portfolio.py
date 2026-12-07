from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from tayvoriq_ready_portfolio import transition


class ReadyPortfolioTest(unittest.TestCase):
    def setUp(self):
        self.request = dict(request_id='story-test', golden_path_run_id=10, source_context_sha256='a'*64,
            topic='Test', production_completion=dict(state='REVIEW_READY', quality_gates_weakened=False,
                golden_path_run_id=10, telegram_message_id=20, completed_at='2026-12-07T10:00:00Z'))
        self.hashes = {k:'b'*64 for k in ['index.html','short_youtube.mp4','short_tiktok.mp4']}
        self.decision = dict(request_id='story-test', review_id='10', source_context_sha256='a'*64,
            telegram_message_id=20, state='PENDING', files_sha256=self.hashes)
        self.delivery = dict(request_id='story-test', controller_run_id=10, source_context_sha256='a'*64,
            message_id=20, status='DELIVERED', file_id='saved-video', files_sha256=self.hashes)
        self.pointer = dict(state='COMPLETED', request_id='story-test', golden_path_run_id=10)
        self.command = dict(operation='park', request_id='story-test', run_id=10, actor='direct_user', content_approved=True)

    def test_park_releases_slot_without_authorizing_publication_and_recall_restores_same_review(self):
        inventory, decision, pointer = transition(self.request,self.decision,self.delivery,self.pointer,{},self.command,'now')
        self.assertEqual(pointer['state'],'IDLE')
        self.assertEqual(decision['state'],'HELD')
        self.assertFalse(inventory['videos'][0]['content_approval']['publication_authorized'])
        command={**self.command,'operation':'resume'}
        inventory,decision,pointer=transition(self.request,decision,self.delivery,pointer,inventory,command,'later')
        self.assertEqual(pointer['golden_path_run_id'],10)
        self.assertEqual(decision['state'],'PENDING')
        self.assertFalse(pointer['allow_publish'])
        self.assertEqual(decision['files_sha256'],self.hashes)

    def test_changed_media_busy_production_and_already_approved_film_are_blocked(self):
        for decision,pointer,delivery in [({**self.decision,'state':'APPROVED'},self.pointer,self.delivery),
                (self.decision,{**self.pointer,'state':'ACTIVE'},self.delivery),
                (self.decision,self.pointer,{**self.delivery,'source_context_sha256':'c'*64})]:
            with self.assertRaises(AssertionError):
                transition(self.request,decision,delivery,pointer,{},self.command,'now')

    def test_recall_does_not_replace_another_open_request(self):
        inventory,decision,pointer=transition(self.request,self.decision,self.delivery,self.pointer,{},self.command,'now')
        for state in ['ACTIVE','COMPLETED']:
            busy=dict(state=state,request_id='another-film',golden_path_run_id=99)
            with self.assertRaisesRegex(AssertionError,'CURRENT_WORK'):
                transition(self.request,decision,self.delivery,busy,inventory,{**self.command,'operation':'resume'},'later')
