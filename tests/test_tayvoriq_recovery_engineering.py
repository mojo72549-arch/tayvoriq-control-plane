import copy
import sys
from pathlib import Path
import unittest
sys.path.insert(0, str(Path(__file__).parents[1] / 'tools'))
from tayvoriq_recovery_engineering import reconcile, record, task_for
from tayvoriq_contabo_operator_event import build_event


class EngineeringTests(unittest.TestCase):
    def setUp(self):
        self.pointer = dict(request_id='approved', source_context_sha256='a'*64,
                            golden_path_run_id=10, execution_run_id=20)
        repair = dict(request_id='approved', source_context_sha256='a'*64, controller_run_id=10,
                      worker_run_id=20, artifact_id=30, implementation_sha='b'*40,
                      state='RECOVERY_EXHAUSTED', quality_gates_weakened=False,
                      diagnostic_state='VERIFIED', failure_code='AMBIGUOUS_SCENE_FRAME_BOUNDARY')
        self.result = dict(action='NONE', state='REPAIR_REQUIRED', contabo_repair=repair)

    def test_exhaustion_creates_work_without_a_production_retry(self):
        reconcile(self.result, self.pointer, lambda _: {})
        self.assertEqual(self.result['action'], 'CONTABO_ENGINEERING')
        self.assertFalse(self.result['recovery_engineering']['publish_allowed'])
        self.assertNotIn('private log', str(self.result))

    def test_canonical_identity_and_quality_are_mandatory(self):
        for key, value in [('worker_run_id', 21), ('controller_run_id', 11),
                           ('source_context_sha256', 'other'), ('quality_gates_weakened', True)]:
            result = copy.deepcopy(self.result)
            result['contabo_repair'][key] = value
            self.assertIsNone(task_for(result, self.pointer))

    def test_polling_or_state_only_code_changes_do_not_duplicate_the_task(self):
        task = task_for(self.result, self.pointer)
        calls = []
        saved = record(task, lambda path, payload=None: calls.append((path, payload)) or
                       ([] if payload is None else dict(number=4, html_url='https://github.com/x/y/issues/4')))
        reconcile(self.result, self.pointer, lambda _: saved)
        self.assertEqual(self.result['action'], 'NONE')
        self.assertEqual(self.result['state'], 'TECHNICAL_ESCALATION')
        self.assertEqual(len([c for c in calls if c[1]]), 1)
        event = build_event(self.result)
        self.assertIn('Schnittgrenzen', event['cause'])
        self.assertIn(saved['issue_url'], event['next'])
        self.assertNotIn('läuft', event['next'])

    def test_lost_issue_receipt_recovers_existing_issue(self):
        task = task_for(self.result, self.pointer)
        issue = dict(number=5, html_url='https://github.com/x/y/issues/5',
                     body='tayvoriq-recovery-engineering:' + task['decision_key'])
        def api(path, payload=None):
            self.assertIsNone(payload)
            return [issue]
        self.assertEqual(record(task, api)['issue_number'], 5)


if __name__ == '__main__':
    unittest.main()


def test_progress_restores_verified_checkpoint_steps_without_inventing_quality_or_events():
    from tayvoriq_recovery_engineering import checkpoint_progress
    repair = dict(request_id='approved', source_context_sha256='a'*64, controller_run_id=10,
        artifact_id=30, quality_gates_weakened=False, checkpoint_proof_sha256='b'*64,
        checkpoint_completed_phases=['script', 'voice', 'render', 'quality'])
    result = checkpoint_progress({'contabo_repair': repair}, {})
    assert result['completed_phases'] == ['render', 'script', 'voice']
    assert result['checkpoint_evidence']['quality_passed'] is False
    assert result['events'] == []
    assert checkpoint_progress({'contabo_repair': repair}, {'run_id': 9}) is None
    repair['checkpoint_confirmed_at'] = '2026-12-04T19:33:41Z'
    confirmed = checkpoint_progress({'contabo_repair': repair}, {})
    assert len(confirmed['events']) == 6
    assert all(row['proof_source'] == 'retained_checkpoint' and row['at'] == repair['checkpoint_confirmed_at']
               for row in confirmed['events'])
    assert checkpoint_progress({'contabo_repair': repair}, confirmed)['events'] == confirmed['events']


def test_refined_diagnosis_keeps_the_existing_failure_task_identity():
    sample = EngineeringTests()
    sample.setUp()
    old = task_for(sample.result, sample.pointer)
    sample.result['contabo_repair']['failure_code'] = 'REPEATED_SCENE_MOTIF'
    reconcile(sample.result, sample.pointer, lambda _: {}, previous=old)
    assert sample.result['decision_key'] == old['decision_key']


def test_a_recorded_engineering_task_keeps_the_regular_reconciliation_due():
    sample = EngineeringTests()
    sample.setUp()
    saved = {**task_for(sample.result, sample.pointer), 'state':'ESCALATED',
             'issue_url':'https://github.com/x/y/issues/4'}
    reconcile(sample.result, sample.pointer, lambda _: saved)
    from datetime import datetime
    assert datetime.fromisoformat(sample.result['next_check_at']).tzinfo is not None
    assert build_event(sample.result)['next_check_at'] == sample.result['next_check_at']
