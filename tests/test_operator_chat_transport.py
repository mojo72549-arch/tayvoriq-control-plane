import base64
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import tayvoriq_operator_chat_transport as chat


class RelayTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.envelope = dict(reply='a' * 32, intent='eta', request_id='request-123', run_id=123)
        self.pointer = dict(schema='tayvoriq-active-production-request-v1', request_id='request-123',
                            golden_path_run_id=123, source_context_sha256='b' * 64)
        self.binding = chat.bind(self.envelope, self.pointer)
        self.files = {(chat.CONTROL, chat.POINTER): self.pointer}
        self.writes = []; self.model_calls = []
        self.save(chat.POINTER, self.pointer)
        self.save('requests/request-123.json', {**self.pointer, 'topic': 'CANONICAL_FACT_SENTINEL'})
        self.environment = patch.dict(os.environ, CHAT_PUBLIC_TOKEN='test-public',
            CHAT_PRIVATE_READ_TOKEN='test-private', CHAT_PRIVATE_WRITE_TOKEN='test-wake', GITHUB_RUN_ID='456')
        self.environment.start(); self.addCleanup(self.environment.stop)

    def save(self, path, value):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value))

    def api(self, repo, path, token=None, body=None):
        if path == 'actions/runs/123':
            return dict(id=123, status='in_progress')
        self.assertTrue(path.startswith('contents/'))
        name = path.removeprefix('contents/').split('?')[0]
        key = repo, name
        if body is None:
            value = self.files.get(key)
            return None if value is None else dict(content=base64.b64encode(json.dumps(value).encode()).decode(), sha='blob')
        self.assertNotIn(key, self.files, 'Contents queue/result must be written only once')
        value = json.loads(base64.b64decode(body['content']))
        self.files[key] = value; self.writes.append((repo, name, value))
        if repo == chat.STUDIO and name.startswith(chat.QUEUE):
            self.assertEqual(token, 'test-wake')
            self.save(name, value)
        return dict(content={'sha': 'created'})

    def choose(self, question, facts):
        self.model_calls.append((question, facts))
        self.assertEqual(question, chat.QUESTIONS['eta'])
        self.assertEqual(facts['proven'], 'Freigegebener Auftrag: CANONICAL_FACT_SENTINEL')
        return ['eta', 'now']

    def worker(self, ignored_seconds=None):
        chat.consume(self.root, api=self.api, choose=self.choose)

    def test_one_private_queue_and_one_bound_answer_even_when_relay_and_consumer_repeat(self):
        result = chat.relay(self.envelope, self.root, api=self.api, pause=self.worker, polls=2)
        again = chat.relay(self.envelope, self.root, api=self.api, pause=self.worker, polls=2)
        self.worker()
        self.assertEqual(result, again)
        self.assertEqual(result['state'], 'answered')
        self.assertEqual(result['binding'], self.binding)
        self.assertEqual(result['worker_run_id'], 456)
        self.assertEqual(result['keys'], ['eta', 'now'])
        self.assertEqual(len(self.model_calls), 1)
        self.assertEqual(len([row for row in self.writes if row[1].startswith(chat.QUEUE)]), 1)
        public = [row for row in self.writes if row[0] == chat.CONTROL]
        self.assertEqual(len(public), 1)
        self.assertNotIn('CANONICAL_FACT_SENTINEL', json.dumps(public))
        self.assertNotIn('question', json.dumps(public))
        self.assertNotIn('facts', json.dumps(public))

    def test_public_input_cannot_supply_questions_facts_or_an_unknown_intent(self):
        for changed in [dict(question='PRIVATE_QUESTION'), dict(facts={'now': 'PRIVATE_FACTS'}), dict(intent='free-text')]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                chat.relay({**self.envelope, **changed}, self.root, api=self.api, polls=1)
        self.assertFalse(self.writes)

    def test_wrong_active_binding_fails_before_queue_creation(self):
        for changed in [dict(request_id='other-request'), dict(run_id=999)]:
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, 'ACTIVE_REQUEST_CHANGED'):
                chat.relay({**self.envelope, **changed}, self.root, api=self.api, polls=1)
        self.assertFalse(self.writes)

    def test_model_result_must_match_request_run_source_reply_and_fact_allowlist(self):
        job = dict(schema=chat.SCHEMA, reply=self.envelope['reply'], binding=self.binding, facts={'now': 'fact'})
        good = dict(schema=chat.SCHEMA, reply=job['reply'], binding=self.binding,
                    worker_run_id=456, state='answered', model=chat.MODEL, keys=['now'])
        clean = chat.public_result(job, {**good, 'question': 'PRIVATE_QUESTION', 'facts': 'PRIVATE_FACT'})
        self.assertNotIn('PRIVATE_', json.dumps(clean))
        for changed in [dict(request_id='other'), dict(run_id=999), dict(source_context_sha256='c' * 64), dict(reply='b' * 32)]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                chat.public_result(job, {**good, 'binding': {**self.binding, **changed}})
        for keys in [['text from model'], ['eta'], [], ['now'] * 5]:
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                chat.public_result(job, {**good, 'keys': keys})

    def test_current_pointer_change_prevents_ollama_call_for_stale_queue(self):
        self.files[(chat.CONTROL, chat.POINTER)] = {**self.pointer, 'golden_path_run_id': 999}
        result = chat.relay(self.envelope, self.root, api=self.api, pause=self.worker, polls=2)
        self.assertEqual(result['state'], 'unavailable')
        self.assertFalse(self.model_calls)

    def test_pending_worker_is_reported_truthfully_without_model_down_claim(self):
        result = chat.relay(self.envelope, self.root, api=self.api, polls=1)
        self.assertEqual(result['state'], 'unavailable')
        self.assertEqual(result['code'], 'WORKER_RESULT_UNCONFIRMED')
        self.assertIsNone(result['model'])
        self.assertFalse(self.model_calls)

    def test_expired_queue_does_not_call_ollama_or_rewrite_receipts(self):
        self.save(chat.QUEUE + self.envelope['reply'] + '.json', dict(schema=chat.SCHEMA,
            reply=self.envelope['reply'], binding=self.binding, expires_at=int(time.time()) - 10,
            facts={'now': 'Expired fact'}))
        self.worker()
        self.assertFalse(self.model_calls); self.assertFalse(self.writes)

    def test_wake_receipt_lost_ack_is_verified_without_second_write(self):
        original = self.api
        def lost_ack(repo, path, token=None, body=None):
            value = original(repo, path, token, body)
            if body is not None:
                raise OSError('CHAT_GITHUB_HTTP_502')
            return value
        chat.write_once(chat.STUDIO, chat.QUEUE + self.envelope['reply'] + '.json',
                        dict(reply=self.envelope['reply']), 'test-wake', lost_ack)
        self.assertEqual(len(self.writes), 1)


if __name__ == '__main__':
    unittest.main()
