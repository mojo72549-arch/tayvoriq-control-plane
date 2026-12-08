from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from tayvoriq_ready_portfolio import transition


class ReadyPortfolioTest(unittest.TestCase):
    def test_published_previous_review_does_not_block_recall(self):
        inventory, decision, _ = transition(self.request, self.decision, self.delivery,
            self.pointer, {}, self.command, 'now')
        pointer = dict(state='COMPLETED', request_id='previous-story', golden_path_run_id=99,
            source_context_sha256='c'*64)
        previous = dict(state='APPROVED', request_id='previous-story', review_id='99',
            source_context_sha256='c'*64, decision_id='approved-99', telegram_message_id=88)
        publication = dict(state='YOUTUBE_PUBLISHED', review_id='99', decision_id='approved-99',
            telegram_message_id=88, youtube=dict(status='uploaded', video_id='published-video'))
        command = {**self.command, 'operation':'resume', 'id':'recall-test'}
        recalled, pending, restored = transition(self.request, decision, self.delivery, pointer,
            inventory, command, 'later', previous, publication)
        self.assertEqual(restored['golden_path_run_id'], 10)
        self.assertEqual(pending['state'], 'PENDING')
        self.assertFalse(restored['allow_publish'])
        self.assertEqual(recalled['videos'][0]['recall_key'], 'recall-test')
        for bad_pointer, bad_decision, bad_publication in [
                ({**pointer, 'state':'ACTIVE'}, previous, publication),
                (pointer, {**previous, 'state':'PENDING'}, publication),
                (pointer, previous, None),
                (pointer, previous, {**publication, 'state':'IN_PUBLICATION'}),
                (pointer, previous, {**publication, 'review_id':'98'}),
                (pointer, previous, {**publication, 'decision_id':'other'}),
                (pointer, {**previous, 'source_context_sha256':'d'*64}, publication)]:
            with self.subTest(pointer=bad_pointer, publication=bad_publication):
                _, pending, kept = transition(self.request, decision, self.delivery, bad_pointer, inventory,
                    command, 'later', bad_decision, bad_publication)
                self.assertEqual(kept, bad_pointer)
                self.assertEqual(pending['state'], 'PENDING')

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
            stock, pending, kept = transition(self.request,decision,self.delivery,busy,inventory,
                {**self.command,'operation':'resume','id':'independent-recall'},'later')
            self.assertEqual(kept,busy)
            self.assertEqual(pending['state'],'PENDING')
            self.assertEqual(stock['videos'][0]['status'],'AWAITING_TELEGRAM')

