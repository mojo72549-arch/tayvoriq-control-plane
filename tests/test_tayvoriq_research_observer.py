import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parents[1] / 'tools'))

import tayvoriq_ollama_research as ollama
import tayvoriq_research_retry_v1 as retry

spec = importlib.util.spec_from_file_location('observer', Path(__file__).parents[1] / 'tools/tayvoriq_research_observer.py')
observer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer)


class ResearchObserverTests(unittest.TestCase):
    def test_scheduled_timeouts_rotate_pair_then_use_only_an_installed_local_alternate(self):
        first, second = '1' * 64, '2' * 64
        command = ['rank', '--output', '/private/selection.json']
        note = observer.Observation('20261203-morning-agentv2', 'morning', 123, 1)
        calls = []
        now = [1000]

        def rank(command, settings, deadline, note, save, **options):
            calls.append((settings, deadline))
            if len(calls) <= 2:
                note.event({'event': 'source_pair_timed_out', 'model': ollama.COMPACT_MODEL,
                            'source_pair_hash': (first, second)[len(calls) - 1]})
                now[0] = min(deadline, 1180) if len(calls) == 1 else deadline
                return 1
            return 0

        with patch.object(retry, 'scheduled_slot_retry', return_value={}), \
                patch.object(ollama, 'fallback_installed', return_value=True) as installed:
            result = observer.run_bound_ranking(command, {'TAYVORIQ_LOCAL_RESEARCH': 'true'}, 1390, note,
                       origin='scheduled', stopped=lambda: False, clock=lambda: now[0], run=rank)
        self.assertEqual(result, 0)
        installed.assert_called_once_with()
        self.assertEqual(len(calls), 3)
        self.assertEqual([deadline for _, deadline in calls], [1235, 1300, 1380])
        self.assertEqual(json.loads(calls[1][0]['TAYVORIQ_RESEARCH_SKIP_PAIRS']), [first])
        self.assertEqual(calls[2][0]['TAYVORIQ_RESEARCH_MODEL'], ollama.FALLBACK_MODEL)
        self.assertEqual(json.loads(calls[2][0]['TAYVORIQ_OPERATOR_RESUME_PAIRS']), [first, second])
        self.assertEqual({settings['TAYVORIQ_RESEARCH_SOURCE_SNAPSHOT'] for settings, _ in calls},
                         {'/private/research-sources.json'})
        self.assertTrue(all('TAYVORIQ_RESEARCH_TIMEOUT_PROBE' not in settings for settings, _ in calls))

    def test_long_primary_completion_keeps_time_for_the_local_alternate(self):
        note = observer.Observation('20261203-evening-agentv2', 'evening', 125, 1)
        attempts, now = [], [1000]

        def rank(command, settings, deadline, note, save, **options):
            attempts.append((settings, deadline))
            if len(attempts) == 1:
                now[0] = deadline
                note.event({'event': 'source_pair_timed_out', 'model': ollama.COMPACT_MODEL,
                            'source_pair_hash': 'a' * 64})
                return 1
            return 0

        with patch.object(retry, 'scheduled_slot_retry', return_value={}), \
                patch.object(ollama, 'fallback_installed', return_value=True):
            result = observer.run_bound_ranking(['rank', '--output', '/private/selection.json'],
                {'TAYVORIQ_LOCAL_RESEARCH': 'true'}, 1390, note,
                origin='scheduled', stopped=lambda: False, clock=lambda: now[0], run=rank)

        self.assertEqual(result, 0)
        self.assertEqual([deadline for _, deadline in attempts], [1235, 1380])
        self.assertEqual(attempts[1][0]['TAYVORIQ_RESEARCH_MODEL'], ollama.FALLBACK_MODEL)

    def test_scheduled_followup_excludes_persisted_pairs_and_does_not_repeat_the_alternate(self):
        key = 'a' * 64
        previous = {'source_pair_timeouts': {ollama.COMPACT_MODEL: [key]}, 'fallback_source_pairs': [key]}
        note = observer.Observation('20261203-morning-agentv2', 'morning', 124, 1)
        rank = Mock(return_value=1)
        with patch.object(retry, 'scheduled_slot_retry', return_value=previous), \
                patch.object(ollama, 'fallback_installed') as installed:
            result = observer.run_bound_ranking(['rank', '--output', '/private/selection.json'],
                       {'TAYVORIQ_LOCAL_RESEARCH': 'true'}, 1370, note,
                       origin='scheduled', stopped=lambda: False, clock=lambda: 1000, run=rank)
        self.assertEqual(result, 1)
        rank.assert_called_once()
        installed.assert_not_called()
        self.assertEqual(json.loads(rank.call_args.args[1]['TAYVORIQ_RESEARCH_SKIP_PAIRS']), [key])

    def test_bound_verification_injects_only_the_initial_timeout_and_reports_missing_alternate(self):
        note = observer.Observation('20261203-evening-agentv2-rabcdef12', 'evening', 125, 1)
        key = 'b' * 64
        calls = []

        def rank(command, settings, deadline, note, save, **options):
            calls.append(settings)
            if len(calls) == 1:
                note.event({'event': 'source_pair_timed_out', 'model': ollama.COMPACT_MODEL,
                            'source_pair_hash': key})
            return 1

        with patch.object(ollama, 'provision_verification_fallback', return_value=False) as setup, \
                patch.object(ollama, 'fallback_installed', return_value=False):
            result = observer.run_bound_ranking(['rank', '--output', '/private/selection.json'],
                       {'TAYVORIQ_LOCAL_RESEARCH': 'true'}, 1760, note, origin='verification',
                       stopped=lambda: False, clock=lambda: 1000, run=rank)
        self.assertEqual(result, 1)
        self.assertEqual(len(calls), 2)
        setup.assert_called_once_with(180)
        self.assertEqual(calls[0]['TAYVORIQ_RESEARCH_TIMEOUT_PROBE'], 'true')
        self.assertNotIn('TAYVORIQ_RESEARCH_TIMEOUT_PROBE', calls[1])
        self.assertEqual(note.data['history'][-1]['route'], 'LOCAL_FALLBACK_UNAVAILABLE')

    def test_isolated_probe_provisions_alternate_then_runs_its_real_inference(self):
        note = observer.Observation('20261203-evening-agentv2-rabcdef12', 'evening', 125, 1)
        calls = []

        def rank(command, settings, deadline, note, save, **options):
            calls.append(settings)
            if settings.get('TAYVORIQ_RESEARCH_TIMEOUT_PROBE') == 'true':
                key = str(len(calls)) * 64
                note.event({'event': 'source_pair_timed_out', 'model': ollama.COMPACT_MODEL,
                            'source_pair_hash': key})
                return 1
            return 0

        with patch.object(ollama, 'provision_verification_fallback', return_value=True) as setup:
            result = observer.run_bound_ranking(['rank', '--output', '/private/selection.json'],
                       {'TAYVORIQ_LOCAL_RESEARCH': 'true'}, 1760, note, origin='verification',
                       stopped=lambda: False, clock=lambda: 1000, run=rank)
        self.assertEqual(result, 0)
        self.assertEqual(len(calls), 3)
        setup.assert_called_once_with(180)
        self.assertEqual(calls[-1]['TAYVORIQ_RESEARCH_MODEL'], ollama.FALLBACK_MODEL)
        self.assertNotIn('TAYVORIQ_RESEARCH_TIMEOUT_PROBE', calls[-1])

    def test_operator_retry_uses_only_unfinished_source_pairs_in_the_original_queue_window(self):
        ob = observer
        note = ob.Observation('20261128-morning-agentv2-c12345678','morning',123,1)
        key = 'a' * 64
        attempts = []
        def rank(command, env, deadline, observation, save, **options):
            attempts.append((env,deadline))
            if len(attempts) == 1:
                observation.event({'event':'source_pair_timed_out','source_pair_hash':key})
                return 73
            return 0
        result = ob.run_bound_ranking([],{},1760,note,origin='control_center',stopped=lambda:False,
                                      clock=iter([1000,1400,1400]).__next__,run=rank)
        self.assertEqual(result,0)
        self.assertEqual(attempts[0],({},1410))
        self.assertEqual(attempts[1][1],1750)
        self.assertEqual(json.loads(attempts[1][0]['TAYVORIQ_OPERATOR_RESUME_PAIRS']),[key])
        note.event({'event':'provider_success','provider':'ollama','source_pair_hash':key})
        self.assertFalse(note.pending_source_pairs)

    def test_editorial_rejection_preserves_the_unexamined_pair_only(self):
        tried, deferred = '1' * 64, '2' * 64
        for origin in ('control_center', 'scheduled'):
            observation = self.observation()
            attempts = []
            def rank(command, env, deadline, note, save, **options):
                attempts.append(env)
                if len(attempts) == 1:
                    note.event({'event':'provider_success','provider':'ollama','source_pair_hash':tried})
                    note.event({'event':'source_pair_deferred','source_pair_hash':deferred})
                    note.event({'event':'candidate_editorial_rejection','reason':'regional_scorecard'})
                    return 65
                return 0
            result = observer.run_bound_ranking([],{},1760,observation,origin=origin,stopped=lambda:False,
                      clock=iter([1000,1400,1400]).__next__,run=rank)
            self.assertEqual(result,0)
            self.assertEqual(json.loads(attempts[1]['TAYVORIQ_OPERATOR_RESUME_PAIRS']),[deferred])

    def test_delegated_trial_resumes_pending_pair_then_calls_council_in_same_window(self):
        import tempfile
        selection = '20261202-evening-agentv2-cd2a6e202'
        note = observer.Observation(selection, 'evening', 123, 1)
        key = 'a' * 64
        calls = []
        now = [1000]
        with tempfile.TemporaryDirectory() as directory:
            output, audit = Path(directory)/'selection.json', Path(directory)/'audit.json'
            command = ['rank', '--output', str(output), '--audit-output', str(audit)]
            env = {'TAYVORIQ_RESEARCH_SELECTION_ID': selection}
            def rank(cmd, settings, deadline, obs, save, **options):
                calls.append((cmd, settings, deadline))
                if len(calls) == 1:
                    obs.event({'event':'source_pair_timed_out','source_pair_hash':key})
                    now[0] = 1350
                    return 73
                if len(calls) == 2:
                    obs.event({'event':'provider_success','provider':'ollama','source_pair_hash':key})
                    output.write_text('{}')
                    audit.write_text('{}')
                    now[0] = 1550
                return 0
            result = observer.run_bound_ranking(command,env,1760,note,origin='verification',
                      stopped=lambda:False,clock=lambda:now[0],run=rank)
        self.assertEqual(result,0)
        self.assertEqual(len(calls),3)
        self.assertEqual(json.loads(calls[1][1]['TAYVORIQ_OPERATOR_RESUME_PAIRS']),[key])
        self.assertLessEqual(calls[1][2],1610)
        self.assertIn('tools/tayvoriq_editorial_council.py',calls[2][0])
        self.assertLessEqual(calls[2][2],1750)

    def test_delegated_trial_does_not_retry_without_remaining_budget_or_pending_pair(self):
        selection = '20261202-evening-agentv2-cd2a6e202'
        for pending in (False,True):
            note = observer.Observation(selection,'evening',123,1)
            if pending:
                note.event({'event':'source_pair_timed_out','source_pair_hash':'a'*64})
            rank = Mock(return_value=73)
            result = observer.run_bound_ranking([],{'TAYVORIQ_RESEARCH_SELECTION_ID':selection},
                      1300,note,origin='verification',stopped=lambda:False,clock=lambda:1000,run=rank)
            self.assertEqual(result,73)
            rank.assert_called_once()

    def test_unrelated_verification_does_not_gain_retry_authority(self):
        note = self.observation()
        note.event({'event':'source_pair_timed_out','source_pair_hash':'a'*64})
        rank = Mock(return_value=73)
        result = observer.run_bound_ranking([],{},1760,note,origin='verification',
                  stopped=lambda:False,clock=lambda:1000,run=rank)
        self.assertEqual(result,73)
        rank.assert_called_once()

    def observation(self):
        return observer.Observation('20261125-evening-agentv2-c1234abcd', 'evening', 123, 2)

    def test_history_records_the_bound_worker_and_source_outcome_without_raw_inputs(self):
        o = self.observation()
        o.event({'event': 'contabo_worker_wakeup', 'wake_attempt': 1, 'confirmed': False})
        o.event({'event': 'contabo_worker_failure', 'code': 'WORKER_WAKEUP_FAILED',
                 'cause': 'ACCESS', 'error': 'secret-value'})
        o.event({'event': 'contabo_worker_started', 'worker_run_id': 99})
        o.event({'event': 'source_records_loaded', 'total_records': 660, 'url': 'private.example'})
        o.event({'event': 'source_records_loaded', 'total_records': 660})
        o.event({'event': 'insufficient_corroborated_stories', 'corroborated_titles': []})
        o.finish(1)
        history = o.data['history']
        self.assertEqual([row['event'] for row in history], [
            'contabo_worker_wakeup', 'contabo_worker_failure', 'contabo_worker_started',
            'source_records_loaded', 'insufficient_corroborated_stories', 'research_finished'])
        self.assertEqual((history[1]['cause'], history[2]['worker_run_id'], history[3]['count']), ('ACCESS', 99, 660))
        self.assertTrue(all(row['at'] for row in history))
        self.assertNotIn('secret-value', json.dumps(history))
        self.assertNotIn('private.example', json.dumps(history))

    def test_history_is_bounded_per_run(self):
        o = self.observation()
        for count in range(50):
            o.event({'event': 'source_records_loaded', 'total_records': count})
        self.assertEqual(len(o.data['history']), 40)
        self.assertEqual(o.data['history'][0]['count'], 10)
        self.assertEqual(o.data['history'][-1]['count'], 49)

    def test_only_observed_counters_are_reported_and_drafts_are_distinct(self):
        o = self.observation()
        self.assertIsNone(o.data['sources_seen'])
        o.event({'event': 'source_records_loaded', 'total_records': 27})
        o.event({'event': 'research_draft_saved', 'title': 'Bosch'})
        o.event({'event': 'research_draft_saved', 'title': 'Bosch'})
        o.event({'event': 'candidate_editorial_rejection', 'title': 'Other'})
        self.assertEqual((o.data['sources_seen'], o.data['drafts_saved'], o.data['quality_rejections']), (27, 1, 1))
        o.finish(1)
        self.assertEqual(o.data['state'], 'FAILED')

    def test_worker_deadline_survives_receipt_replay_after_verified_sources(self):
        o = self.observation()
        o.event({'event': 'contabo_worker_started', 'worker_run_id': 99})
        o.event({'event': 'contabo_worker_finished', 'status': 'FAILED'})
        o.event({'event': 'source_headline_preflight', 'corroborated_headlines': 2})
        o.event({'event': 'provider_attempt_started', 'provider': 'ollama'})
        o.event({'event': 'research_deadline_reached'})
        o.finish(1)
        self.assertEqual(o.data['corroborated_headlines'], 2)
        self.assertEqual(o.data['issues'], [{'code': 'TIMEOUT', 'provider': 'ollama'}])
        self.assertEqual(o.data['history'][-2]['event'], 'research_deadline_reached')

    def test_provider_fallback_warnings_never_become_false_terminal_states(self):
        o = self.observation()
        o.event({'event': 'provider_attempt_failed', 'provider': 'gemini', 'error': 'HTTP 429 api_key=secret-value https://private.example'})
        o.event({'event': 'provider_attempt_started', 'provider': 'groq:model'})
        self.assertEqual(o.data['provider'], 'groq')
        self.assertEqual(o.data['state'], 'SEARCHING')
        self.assertEqual(o.data['issues'], [{'code': 'QUOTA', 'provider': 'gemini'}])
        self.assertNotIn('secret-value', json.dumps(o.data))
        self.assertNotIn('private.example', json.dumps(o.data))

    def test_binding_and_unknown_events_cannot_pollute_public_telemetry(self):
        with self.assertRaises(ValueError):
            observer.Observation('../private', 'evening', 123, 1)
        with self.assertRaises(ValueError):
            observer.Observation('20261125-evening-agentv2', 'morning', 123, 1)
        o = self.observation()
        self.assertFalse(o.event({'event': 'arbitrary', 'token': 'secret'}))
        self.assertNotIn('secret', json.dumps(o.data))
        self.assertEqual(observer.issue_code('HTTP 402 payment'), 'PAYMENT')
        self.assertEqual(observer.issue_code('source contract insufficient'), 'SOURCES')

    def test_an_old_attempt_or_different_run_cannot_overwrite_a_newer_binding(self):
        import base64
        for old in [{'run_id': 124, 'run_attempt': 1}, {'run_id': 123, 'run_attempt': 3}]:
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.read.return_value = json.dumps({'sha': 'version', 'content': base64.b64encode(json.dumps(old).encode()).decode()}).encode()
            request = Mock(return_value=response)
            self.assertFalse(observer.publish(self.observation().data, 'test-token', request=request))
            self.assertEqual(request.call_count, 1)

    def test_wrapper_is_in_the_explicit_research_path_and_preserves_command_result(self):
        root = Path(__file__).parents[1]
        workflow = (root / '.github/workflows/tayvoriq-telegram-trends-now.yml').read_text()
        self.assertIn('python tools/tayvoriq_research_observer.py --selection-id "$SELECTION_ID"', workflow)
        self.assertIn('python tools/tayvoriq_contabo_research.py', workflow)
        self.assertNotIn('secrets.GEMINI_API_KEY', workflow)
        self.assertIn('return code', (root / 'tools/tayvoriq_research_observer.py').read_text())

    def test_stopping_while_waiting_prevents_the_next_provider_attempt(self):
        import tempfile
        o = self.observation()
        with tempfile.TemporaryDirectory() as directory:
            retry = Path(directory) / 'retry.json'
            state = {'files': {'retry': retry}, 'env': {}, 'deadline': 600}
            def persist():
                retry.write_text(json.dumps({'state': 'WAITING', 'retry_at_epoch': 50}))

            run = Mock(return_value=1)
            stop = Mock(side_effect=[False, False, True])
            result = observer.execute(['test'], state, o, Mock(), persist, clock=lambda: 0,
                                      pause=Mock(), run=run, stopped=stop)
        self.assertEqual(result, observer.STOPPED)
        self.assertEqual(o.data['state'], 'STOPPED')
        self.assertIsNone(o.data['next_retry_at'])
        run.assert_called_once()


class ResearchFailureDiagnosticsTests(unittest.TestCase):
    observation = ResearchObserverTests.observation

    def test_worker_handoff_records_real_recheck_and_terminal_owner_without_invented_rejections(self):
        for started, expected in [(False, 'WORKER_START_TIMEOUT'), (True, 'WORKER_RESULT_TIMEOUT')]:
            o = self.observation()
            o.event({'event': 'contabo_worker_wakeup', 'wake_attempt': 1, 'next_check_epoch': 1090})
            self.assertEqual(o.data['handoff']['next_check_at'], '1970-01-01T00:18:10+00:00')
            if started:
                o.event({'event': 'contabo_worker_started', 'worker_run_id': 99})
            o.finish(124)
            self.assertIn({'code': expected, 'provider': None}, o.data['issues'])
            self.assertEqual(o.data['handoff']['state'], 'BLOCKED')
            self.assertEqual(o.data['handoff']['owner'], 'production_engineering')
            self.assertIsNone(o.data['handoff']['next_check_at'])
            self.assertEqual(o.data['quality_rejections'], 0)
            self.assertIsNone(o.data['sources_seen'])

    def test_wakeup_error_is_explicit_and_raw_errors_are_not_persisted(self):
        o = self.observation()
        o.event({'event': 'contabo_worker_failure', 'code': 'WORKER_WAKEUP_FAILED', 'error': 'secret-value'})
        o.finish(1)
        self.assertEqual(o.data['issues'], [{'code': 'WORKER_WAKEUP_FAILED', 'provider': None}])
        self.assertNotIn('secret-value', json.dumps(o.data))
        self.assertEqual(o.data['handoff']['action_required'], 'CHECK_RESEARCH_WAKEUP_ACCESS')

    def test_confirmed_worker_and_source_failure_replace_the_superseded_start_warning(self):
        o = self.observation()
        o.event({'event': 'contabo_worker_failure', 'code': 'WORKER_WAKEUP_FAILED', 'terminal': False, 'cause': 'ACCESS'})
        o.event({'event': 'contabo_worker_started', 'worker_run_id': 99})
        o.event({'event': 'contabo_worker_finished', 'status': 'FAILED', 'worker_run_id': 99})
        o.event({'event': 'insufficient_corroborated_stories', 'corroborated_titles': []})
        o.finish(1)
        self.assertEqual(o.data['issues'], [{'code': 'SOURCES', 'provider': None}])
        self.assertEqual(o.data['wakeup_failure_cause'], 'ACCESS')
        self.assertEqual(o.data['corroborated_headlines'], 0)
        self.assertEqual(o.data['handoff']['state'], 'BLOCKED')
        self.assertEqual(o.data['handoff']['owner'], 'research_controller')
        self.assertIsNone(o.data['handoff']['next_check_at'])

    def test_successful_article_evidence_clears_the_earlier_feed_warning(self):
        o = self.observation()
        o.event({'event': 'insufficient_corroborated_stories', 'corroborated_titles': []})
        o.event({'event': 'source_headline_preflight', 'corroborated_headlines': 2})
        self.assertEqual(o.data['issues'], [])

    def test_incomplete_scorecards_are_not_labeled_as_weak_tiktok_fit(self):
        o = self.observation()
        o.event({"event": "candidate_editorial_rejection", "reason": "regional_scorecard",
                 "details": ["invalid_or_unexplained_rating:consequence", "tiktok:regional_score_below_75"]})
        self.assertIn({"code": "EDITORIAL_FIELDS", "provider": None}, o.data["issues"])
        self.assertNotIn({"code": "TIKTOK_FIT", "provider": None}, o.data["issues"])

    def test_both_completed_scores_below_minimum_are_an_editorial_rejection(self):
        o = self.observation()
        o.event({'event':'candidate_editorial_rejection','reason':'regional_scorecard_missing',
                 'details':['youtube:regional_score_below_75','tiktok:regional_score_below_75'],
                 'scores':{'youtube':69,'tiktok':49}})
        self.assertEqual(o.data['issues'], [{'code':'EDITORIAL_QUALITY','provider':None}])

    def test_a_regional_summary_does_not_count_as_another_rejected_candidate(self):
        o = self.observation()
        for _ in range(2):
            o.event({"event": "candidate_editorial_rejection", "reason": "regional_scorecard",
                     "details": ["tiktok:regional_score_below_75"]})
        o.event({"event": "regional_editorial_validation", "required": 2, "eligible": 0})
        self.assertEqual(o.data["quality_rejections"], 2)

    def test_terminal_states_remove_an_old_retry_deadline(self):
        for code in (0, 1, 124):
            o = self.observation()
            o.waiting(1000, 2)
            o.finish(code)
            self.assertIsNone(o.data.get("next_retry_at"))

    def test_corroborated_stories_are_counted_separately_from_feed_records(self):
        o = self.observation()
        o.event({"event": "source_records_loaded", "total_records": 660})
        o.event({"event": "source_headline_preflight", "considered_records": 660,
                 "eligible_headlines": 6, "corroborated_headlines": 3})
        self.assertEqual(o.data["sources_seen"], 660)
        self.assertEqual(o.data["corroborated_headlines"], 3)
        self.assertEqual(o.data["drafts_saved"], 0)
