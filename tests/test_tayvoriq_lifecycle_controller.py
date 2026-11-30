import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from tayvoriq_lifecycle_controller_v1 import decide
from tayvoriq_recovery_policy_v1 import classify_failure
from tayvoriq_lifecycle_handoff_v1 import await_completion


def test_correlated_executor_completion_uses_stable_workflow_identity():
    run = dict(id=42, run_attempt=2, status='completed',
               name='TAYVORIQ lifecycle ' + 'a' * 64,
               path='.github/workflows/tayvoriq-delivery-watch.yml')
    assert await_completion(lambda _: run, 42, 2) == 'COMPLETED'
    with unittest.TestCase().assertRaisesRegex(ValueError, 'WORKFLOW_INVALID'):
        await_completion(lambda _: {**run, 'name': 'TAYVORIQ Delivery Watch',
                                   'path': '.github/workflows/unrelated.yml'}, 42, 2)
from tayvoriq_codefix_orphan_reconcile_v1 import _replay_status_allows_rearm


def test_completion_signal_waits_for_real_terminal_status():
    replies = iter(['in_progress', 'in_progress', 'completed'])
    sleeps = []
    def fetch(rid):
        return dict(id=rid, name='TAYVORIQ-X Golden Path', run_attempt=2, status=next(replies))
    assert await_completion(fetch, 42, 2, pause=sleeps.append) == 'COMPLETED'
    assert sleeps == [5, 5]


def test_handoff_is_bounded_and_old_attempt_does_not_hold_new_attempt():
    run = dict(id=42, name='TAYVORIQ Delivery Watch', run_attempt=3, status='in_progress')
    assert await_completion(lambda _: run, 42, 2) == 'SUPERSEDED'
    assert await_completion(lambda _: run, 42, 3, pause=lambda _: None, polls=2) == 'TIMEOUT'
    try:
        await_completion(lambda _: {**run, 'name': 'unrelated workflow'}, 42, 3)
    except ValueError as exc:
        assert 'WORKFLOW_INVALID' in str(exc)
    else:
        raise AssertionError('unknown signal source accepted')


def test_bound_producer_completion_refreshes_health_after_lifecycle_persistence():
    path = Path(__file__).resolve().parents[1] / '.github/workflows/tayvoriq-agent-orchestrator-v2.yml'
    workflow = path.read_text()
    step = 'Refresh Control Center after verified production completion'
    assert workflow.index(step) > workflow.index('Persist actual lifecycle result')
    refresh = workflow.split('- name: ' + step, 1)[1].split('- name:', 1)[0]
    assert "steps.decision.outputs.signal_receipt == 'COMPLETED'" in refresh
    assert 'steps.decision.outputs.signal_run_id == steps.decision.outputs.run_id' in refresh
    assert 'gh workflow run tayvoriq-ops-health.yml --ref main' in refresh


def fixture():
    pointer = {'schema': 'tayvoriq-active-production-request-v1', 'state': 'ACTIVE',
               'request_id': 'telegram-3155-trend-1', 'golden_path_run_id': 42,
               'approval_key': 'approved', 'source_context_sha256': 'sources',
               'contract_sha256': 'contract', 'recovery_generation': 0}
    request = {**pointer, 'source': 'telegram_trend_approval', 'status': 'DISPATCHED',
               'codefix_recovery': {'status': 'ARMED', 'request_substate': 'AWAITING_CODEFIX',
                                   'failed_run_id': 42,
                                   'failure_state': 'LOCAL_REPAIR_CODEFIX_REQUIRED',
                                   'failure_signature': 'same-failure'}}
    run = {'id': 42, 'status': 'completed', 'conclusion': 'failure', 'run_attempt': 3}
    return pointer, request, run


def test_review_rejection_advances_only_with_bound_followup():
    pointer, request, run = fixture()
    pointer['state'] = 'COMPLETED'
    request['production_completion'] = dict(state='REVIEW_READY', golden_path_run_id=42,
                                            telegram_message_id=34, quality_gates_weakened=False)
    plan = dict(request_id=pointer['request_id'], rejected_run_id=42)
    assert decide(pointer, request, run, review_followup=plan)['reason'] == 'REJECTION_REASON_REQUIRED'
    assert decide(pointer, request, run, review_followup={**plan, 'rejected_run_id': 41})['state'] == 'REVIEW_READY'
    plan.update(rejection_reason='Bildmaterial', new_trends_requested=True)
    assert decide(pointer, request, run, review_followup=plan)['reason'] == 'REPLACEMENT_TRENDS_REQUESTED'
    plan['selection_delivered'] = True
    assert decide(pointer, request, run, review_followup=plan)['reason'] == 'REPLACEMENT_TRENDS_DELIVERED_AWAITING_TREND_APPROVAL'


def test_nested_armed_request_is_taken_over_on_builder_completion_and_timer():
    for event in ('', 'TAYVORIQ Autonomous Codefix Builder', 'TAYVORIQ Deterministic Codefix Continuity'):
        result = decide(*fixture(), event_name=event)
        assert result['action'] == 'CODEFIX_CONTINUITY'
        assert result['state'] == 'RECOVERY_REQUIRED'


def test_stale_codefix_flags_cannot_override_current_local_voice_failure():
    pointer, request, run = fixture()
    request['codefix_recovery'].update({
        'status': 'ARMED',
        'request_substate': 'AWAITING_CODEFIX',
        'failed_run_id': 42,
        'failure_state': 'TRANSIENT_AUDIO_FAILURE',
    })
    result = decide(pointer, request, run)
    assert result['action'] == 'DELIVERY_WATCH'
    assert result['state'] == 'RECOVERY_REQUIRED'


def test_armed_codefix_for_other_run_cannot_bypass_delivery_watch():
    pointer, request, run = fixture()
    request['codefix_recovery']['failed_run_id'] = 41
    result = decide(pointer, request, run)
    assert result['action'] == 'DELIVERY_WATCH'
    assert result['state'] == 'RECOVERY_REQUIRED'


def test_successful_helper_without_progress_cannot_create_dispatch_loop():
    first = decide(*fixture(), revision='fixed-code')
    previous = {**first, 'dispatch_verified': True}
    second = decide(*fixture(), revision='fixed-code', previous=previous)
    assert second['action'] == 'NONE'
    assert second['state'] == 'AWAITING_CODEFIX'
    assert second['reason'] == 'LOCAL_REPAIR_CODEFIX_REQUIRED'
    # A relevant revision can unlock a new verified repair; resetting a status cannot.
    changed = decide(*fixture(), revision='new-fix', previous=previous)
    assert changed['action'] == 'CODEFIX_CONTINUITY'


def test_running_replay_is_not_restarted_even_when_old_codefix_is_armed():
    pointer, request, run = fixture()
    for state in ('queued', 'in_progress', 'waiting', 'pending', 'requested'):
        decision = decide(pointer, request, {**run, 'status': state})
        assert decision['state'] == ('RUNNING' if state == 'in_progress' else 'WAITING')
        assert decision['action'] == 'NONE'


def test_completed_github_job_alone_is_not_review_ready():
    pointer, request, run = fixture()
    result = decide(pointer, request, {**run, 'conclusion': 'success'})
    assert result['state'] == 'BLOCKED'
    assert result['reason'] == 'SUCCESS_WITHOUT_REVIEW_DELIVERY_PROOF'
    pointer['state'] = 'COMPLETED'
    request['production_completion'] = {'state': 'REVIEW_READY', 'golden_path_run_id': 42,
                                        'quality_gates_weakened': False}
    result = decide(pointer, request, {**run, 'conclusion': 'success'})
    assert result['state'] == 'BLOCKED'
    assert result['reason'] == 'TERMINAL_POINTER_WITHOUT_REVIEW_PROOF'
    request['production_completion']['telegram_message_id'] = 100
    result = decide(pointer, request, {**run, 'conclusion': 'success'})
    assert result['state'] == 'REVIEW_READY'
    assert result['action'] == 'NONE'
    assert 'USER_APPROVAL' in result['reason']
    pointer['allow_publish'] = False
    request['production_completion']['reference_only'] = True
    result = decide(pointer, request, {**run, 'conclusion': 'success'})
    assert result['state'] == 'REVIEW_READY'
    assert result['reason'] == 'VERIFIED_REFERENCE_REVIEW_DELIVERED'


def test_wrong_source_owner_or_generation_is_never_dispatched():
    pointer, request, run = fixture()
    for field, value in [('request_id', 'other'), ('golden_path_run_id', 41),
                         ('source_context_sha256', 'other'), ('contract_sha256', 'other'),
                         ('approval_key', ''), ('recovery_generation', 1), ('source', 'manual')]:
        result = decide(pointer, {**request, field: value}, run)
        assert result['state'] == 'BLOCKED', field
        assert result['action'] == 'NONE', field


def test_old_event_and_external_blocker_cannot_restart_request():
    assert decide(*fixture(), event_name='TAYVORIQ-X Golden Path', event_run=41)['reason'] == 'STALE_GOLDEN_PATH_EVENT'
    pointer, request, run = fixture()
    request['codefix_recovery']['failure_state'] = 'EXTERNAL_ACTION_REQUIRED'
    assert decide(pointer, request, run)['reason'] == 'EXTERNAL_BLOCKER_FAIL_CLOSED'


def test_real_binding_failure_wins_over_echoed_old_local_repair_error():
    logs = ('2026-10-01T22:16:35Z \x1b[36;1mif "bounded localized repair exhausted" in text:\x1b[0m\n'
            '2026-10-01T22:16:43Z REPLAY_READINESS_CANONICAL_BIND_TIMEOUT:telegram-3155-trend-1:42')
    for evidence in (None, {'state': 'CONTROL_PLANE_BINDING_FAILURE'}):
        result = classify_failure(logs, run_attempt=3, structured_evidence=evidence)
        assert result.mode == 'deterministic'
        assert result.state == 'CONTROL_PLANE_BINDING_CODEFIX_REQUIRED'
        assert result.next_generation == 0
    # Source-code text mentioning the binding marker alone is not runtime proof.
    echoed = 'echo "REPLAY_READINESS_CANONICAL_BIND_TIMEOUT:$SOURCE_REQUEST_ID_PIN:$GITHUB_RUN_ID"'
    result = classify_failure(echoed + '\nbounded localized repair exhausted', run_attempt=3)
    assert result.state == 'LOCAL_REPAIR_CODEFIX_REQUIRED'




def test_binding_gates_agree_on_armed_and_authorized_replay(tmp_path=None):
    import subprocess
    import tempfile
    import textwrap
    workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/tayvoriq-deliver-video-now.yml').read_text()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'request.json'
        for state, expected in [('ARMED', False), ('REPLAY_DISPATCHED', True), ('FRESH_RECOVERY_DISPATCHED', True)]:
            data = {'status': 'DISPATCHED', 'golden_path_run_id': 42, 'previous_golden_path_run_ids': [41],
                    'replacement_reason': 'BOUNDED_REQUEST_RECOVERY', 'codefix_recovery': {
                        'status': state, 'request_substate': 'DISPATCHED' if state != 'ARMED' else 'AWAITING_CODEFIX',
                        'failed_run_id': 42, 'replay_run_id': 42, 'fresh_recovery_run_id': 42}}
            path.write_text(json.dumps(data))
            for name in ('Early recovery binding gate', 'Exact-request replay readiness gate'):
                section = workflow.split('- name: ' + name, 1)[1]
                program = textwrap.dedent(section.split("<<'PY'\n", 1)[1].split('\n          PY', 1)[0])
                output = subprocess.run([sys.executable, '-c', program, str(path), '42', '3'], capture_output=True, text=True)
                assert (output.returncode == 0) == expected, (name, state, output.stderr)



def expired_fixture():
    from datetime import datetime, timezone
    from tayvoriq_stale_news_reconcile_v1 import quarantine
    pointer, request, run = fixture()
    pointer.update(allow_publish=False, allow_recovery=True, telegram_message_id=3155,
                   approval_key="telegram:valid:3155:trend:1")
    request.update(telegram_message_id=3155, approval_key=pointer["approval_key"],
                   approved_at="2026-10-04T00:00:00Z")
    run.update(name="TAYVORIQ-X Golden Path", updated_at="2026-10-12T00:00:00Z")
    request, pointer = quarantine(pointer, request, run, active_executors=0,
                                  now=datetime(2026, 10, 20, tzinfo=timezone.utc))
    return pointer, request, run


def test_exact_stale_expired_news_is_idle_and_never_replayed():
    pointer, request, run = expired_fixture()
    decision = decide(pointer, request, run)
    assert decision["state"] == "IDLE"
    assert decision["action"] == "NONE"
    assert decision["request_status"] == "EXPIRED"
    assert decision["reason"] == "EXPIRED_NEWS_QUARANTINED_AWAITING_FRESH_TREND"
    assert not decision["decision_key"]


def test_unverified_expiry_and_changed_immutable_sources_remain_blocked():
    pointer, request, run = expired_fixture()
    for changed in (
        {"contract_sha256": "different"},
        {"stale_quarantine": {"reason": "other", "review_delivered": False, "upload_permitted": False}},
        {"stale_quarantine": {"reason": "STALE_NEWS_QUARANTINED_AFTER_FAILED_PRODUCTION_NO_REVIEW", "review_delivered": True, "upload_permitted": False}},
        {"production_completion": {"state": "REVIEW_READY"}},
        {"status": "DISPATCHED"},
    ):
        decision = decide(pointer, request | changed, run)
        assert decision["state"] == "BLOCKED", changed
        assert decision["action"] == "NONE", changed


def test_expired_request_never_hides_publication_or_delivery_evidence():
    pointer, request, run = expired_fixture()
    for key in ("youtube_video_id", "youtube_url", "review_url", "telegram_review_message_id",
                "published_at", "uploaded_at", "publication", "upload_receipt", "delivery_receipt"):
        result = decide(pointer, request | {key: "unexpected-evidence"}, run)
        assert result["state"] == "BLOCKED", key
        assert result["action"] == "NONE", key
    for history in ([{"state": "PUBLISHED"}], [{"state": "UPLOADED"}],
                    [{"state": "REVIEW_READY"}], "malformed", [None]):
        assert decide(pointer, request | {"state_history": history}, run)["state"] == "BLOCKED"


def test_expired_quarantine_requires_complete_mirrored_identity_and_proof():
    import copy
    pointer, request, run = expired_fixture()
    for key, value in (("at", "other"), ("reason", "other"), ("request_id", "other"), ("run_id", 99)):
        changed = copy.deepcopy(pointer)
        changed["stale_quarantine"][key] = value
        assert decide(changed, request, run)["state"] == "BLOCKED", key
    for key, value in (("schema", "other"), ("at", "not-a-date"), ("prior_run_id", 99),
                       ("prior_status", "PUBLISHED"), ("quality_gates_weakened", True)):
        changed = copy.deepcopy(request)
        changed["stale_quarantine"][key] = value
        assert decide(pointer, changed, run)["state"] == "BLOCKED", key
    for key, value in (("telegram_message_id", 999), ("recovery_owner", "other"),
                       ("approved_at", "not-a-date")):
        assert decide(pointer, request | {key: value}, run)["state"] == "BLOCKED", key
    for key, value in (("id", 99), ("name", "other"), ("status", "in_progress"), ("conclusion", "success")):
        assert decide(pointer, request, run | {key: value})["state"] == "BLOCKED", key

def load_tests(loader, tests, pattern):
    import unittest
    return unittest.TestSuite(unittest.FunctionTestCase(value) for name, value in globals().items()
                              if name.startswith('test_') and callable(value))


def test_local_retry_dispatch_cannot_be_rearmed_by_codefix_orphan_reconcile():
    current = {
        'status': 'LOCAL_RETRY_DISPATCHED',
        'request_substate': 'DISPATCHED',
        'local_retry_run_id': 42,
        'local_retry_kind': 'same-run',
    }
    assert _replay_status_allows_rearm(current, 42) is False


def test_local_retry_binding_mismatch_also_fails_closed_for_codefix_rearm():
    stale = {
        'status': 'LOCAL_RETRY_DISPATCHED',
        'request_substate': 'DISPATCHED',
        'local_retry_run_id': 41,
        'local_retry_kind': 'same-run',
    }
    assert _replay_status_allows_rearm(stale, 42) is False



def test_orchestrator_promotes_only_the_verified_studio_revision_and_confirms_the_executor():
    from tayvoriq_verified_studio_promotion import verified_candidate, handoff

    sha = "a" * 40
    status = dict(state="TAYVORIQ_QUALITY_GATES_PASSED", tested_sha=sha, run_id="123", compile_passed=True,
                  editorial_selftests_passed=True, all_tayvoriq_tests_passed=True, diff_gate_passed=True)
    assert verified_candidate(status, {"implementation_sha": "b" * 40}) == sha
    assert verified_candidate(status, {"implementation_sha": sha}) is None
    with unittest.TestCase().assertRaises(ValueError):
        verified_candidate({**status, "diff_gate_passed": False}, {"implementation_sha": sha})
    run = {"display_title": "Verify Studio " + sha, "html_url": "https://github.example/run/1", "status": "in_progress"}
    calls = []
    observed = iter([[], [], [run]])
    result = handoff(sha, lambda: next(observed), calls.append, pause=lambda _: None)
    assert calls == [sha] and result == ("Studio-Prüflauf bestätigt", run["html_url"])
    assert handoff(sha, lambda: [run], calls.append)[1] == run["html_url"]
    assert handoff(sha, lambda: [{**run, "display_title": "Scheduled preflight"}], calls.append)[1] == run["html_url"]
    assert calls == [sha]
