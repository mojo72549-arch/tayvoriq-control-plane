import copy
import base64
import hashlib
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_artifact_approval import FILES,verify_package,validate_decision
from tayvoriq_contabo_review_binding import approval_markup_confirmed, evidence_attempt, pending, publish_metadata_page, verify_delivery
from tayvoriq_contabo_review_evidence import collect
from tayvoriq_platform_metadata import metadata_page

WORKFLOW = Path(__file__).resolve().parents[1] / '.github/workflows/tayvoriq-contabo-review-binding.yml'

@pytest.fixture
def package(tmp_path):
    for name in FILES:(tmp_path/name).write_bytes(b'actual-content-fixture')
    (tmp_path/'job.json').write_text(json.dumps(dict(github_run_id='88',render_status='DONE',quality_report={'passed':True})))
    (tmp_path/'publication_quality_gate.json').write_text(json.dumps(dict(passed=True,quality_gates_weakened=False,targets=['youtube_shorts','tiktok'])))
    request=dict(request_id='telegram-3751-trend-1',golden_path_run_id=100,source_context_sha256='b'*64,
        execution_backend='contabo_private_runner',contabo_handoff={'worker_run_id':101},previous_golden_path_run_ids=[88],
        production_completion=dict(golden_path_run_id=100,state='REVIEW_READY',quality_gates_weakened=False,telegram_message_id=234))
    return tmp_path,request

def test_only_delivered_pair_is_bound_and_still_needs_user_approval(package):
    root,request=package
    before=(root/'short_youtube.mp4').read_bytes()
    decision=pending(root,request,100,200,'a'*40)
    assert decision['state']=='PENDING' and decision['artifact_run_id']==200
    assert decision['telegram_message_id']==234 and decision['request_id']==request['request_id']
    assert (root/'short_youtube.mp4').read_bytes()==before
    assert json.loads((root/'job.json').read_text())['checkpoint_origin_run_id']=='88'
    with pytest.raises(ValueError,match='TELEGRAM_BOUND_APPROVAL_REQUIRED'):verify_package(root,decision,'100')
    approved={**decision,'state':'APPROVED','decided_via':'control_center','decision_id':'user-action'}
    verify_package(root,approved,'100')
    with pytest.raises(ValueError,match='APPROVED_ARTIFACT_RUN_INVALID'):
        validate_decision({**approved,'artifact_run_id':'other-run'},'100')

def test_foreign_provenance_and_failed_quality_cannot_be_bound(package):
    root,request=package
    foreign=copy.deepcopy(request);foreign['previous_golden_path_run_ids']=[]
    with pytest.raises(AssertionError,match='REVIEW_PROVENANCE_MISMATCH'):pending(root,foreign,100,200,'a'*40)
    (root/'publication_quality_gate.json').write_text(json.dumps(dict(passed=False,quality_gates_weakened=False,targets=['youtube_shorts','tiktok'])))
    with pytest.raises(ValueError,match='APPROVED_REVIEW_GATE_UNCONFIRMED'):pending(root,request,100,200,'a'*40)

def test_sealed_delivered_review_accepts_the_recorded_historical_worker(package):
    root,request=package
    job=json.loads((root/'job.json').read_text())
    (root/'job.json').write_text(json.dumps({**job,'github_run_id':'77'}))
    recovery=dict(schema='tayvoriq-contabo-quality-decision-v1',request_id=request['request_id'],
        source_context_sha256=request['source_context_sha256'],quality_gates_weakened=False,
        parent_run_id=88,controller_run_id=100,worker_run_id=77)
    request['quality_recovery_history']=[recovery]
    with pytest.raises(AssertionError,match='REVIEW_PROVENANCE_MISMATCH'):
        pending(root,request,100,200,'a'*40)
    wrong_source={**request,'quality_recovery_history':[{**recovery,'source_context_sha256':'c'*64}]}
    with pytest.raises(AssertionError,match='REVIEW_PROVENANCE_MISMATCH'):
        pending(root,wrong_source,100,200,'a'*40,seal_verified=True)
    assert pending(root,request,100,200,'a'*40,seal_verified=True)['state']=='PENDING'
    assert json.loads((root/'job.json').read_text())['checkpoint_origin_run_id']=='77'


def test_delivery_receipt_is_mandatory(package):
    root,request=package
    request['production_completion']['telegram_message_id']=0
    with pytest.raises(AssertionError):pending(root,request,100,200,'a'*40)


def test_platform_copy_is_previewed_and_sealed_with_the_exact_upload_inputs(package):
    root, request = package
    request.update(topic='Die Geisterarmee: Panzer aus Luft', source_context={'story_plan': {
        'season_name': 'Täuschungen im Zweiten Weltkrieg', 'episode_id': 'geisterarmee'}})
    job = json.loads((root / 'job.json').read_text())
    yt = {'title': request['topic'] + ' #shorts', 'description': 'Archivquelle: <Museum>\n\n#Wissen #shorts'}
    tt = {'caption': 'Die Geschichte der Geisterarmee. #fyp #shorts'}
    job['text_package'] = {'youtube_metadata': yt, 'tiktok_metadata': tt}
    job['variants'] = {name: {'text_package': job['text_package']} for name in ('youtube_shorts', 'tiktok')}
    (root / 'job.json').write_text(json.dumps(job))
    decision = pending(root, request, 100, 200, 'a'*40, include_metadata=True)
    production = json.loads((root / 'job.json').read_text())
    metadata = decision['platform_metadata']
    assert metadata['youtube'] == production['variants']['youtube_shorts']['text_package']['youtube_metadata']
    assert metadata['tiktok'] == production['variants']['tiktok']['text_package']['tiktok_metadata']
    assert {'Geisterarmee', 'Ghost Army', 'Zweiter Weltkrieg', 'Panzerattrappen'} <= set(metadata['youtube']['tags'])
    assert 'Archivquelle: &lt;Museum&gt;' in metadata_page(metadata)
    caption = (root / 'tiktok_caption.txt').read_text().strip()
    assert caption == metadata['tiktok']['caption'] and '#Geisterarmee' in caption and '#shorts' not in caption
    approved = {**decision, 'state': 'APPROVED', 'decided_via': 'telegram_callback', 'decision_id': 'user-action'}
    verify_package(root, approved, '100')
    (root / 'tiktok_caption.txt').write_text('Abweichender Text')
    with pytest.raises(ValueError, match='APPROVED_REVIEW_FILE_CHANGED:tiktok_caption.txt'):
        verify_package(root, approved, '100')


def test_contabo_binding_requires_the_delivered_files_and_message(package):
    root, request = package
    delivery = dict(status='DELIVERED', controller_run_id=100, worker_run_id=101, message_id=234,
                    request_id=request['request_id'], source_context_sha256=request['source_context_sha256'],
                    files_sha256={name: hashlib.sha256((root / name).read_bytes()).hexdigest()
                                  for name in ('index.html', 'short_youtube.mp4', 'short_tiktok.mp4')})
    verify_delivery(root, request, 100, delivery)
    with pytest.raises(ValueError, match='REVIEW_DELIVERY_RECEIPT_MISMATCH'):
        verify_delivery(root, request, 100, {**delivery, 'message_id': 235})


def test_platform_preview_waits_for_the_exact_public_bytes():
    metadata = {'youtube': {'title': 'Geisterarmee', 'description': 'Archivquellen', 'tags': ['Ghost Army']},
                'tiktok': {'caption': 'Die Geisterarmee #GhostArmy'}}
    content = metadata_page(metadata).encode()
    existing = Mock(status_code=200)
    existing.json.return_value = {'content': base64.b64encode(content).decode()}
    responses = [existing, Mock(ok=False), Mock(ok=True, content=b'stale'), Mock(ok=True, content=content)]
    with patch.dict(os.environ, {'PAGES_TOKEN': 'test-token'}), \
            patch('tayvoriq_contabo_review_binding.requests.get', side_effect=responses) as get, \
            patch('tayvoriq_contabo_review_binding.time.sleep') as wait:
        publish_metadata_page(100, metadata)
    assert get.call_count == 4 and wait.call_count == 2
    assert get.call_args.args[0].endswith('/100/posting.html')


def test_review_controls_accept_an_identical_edit_but_reject_a_missing_message():
    assert approval_markup_confirmed(200, {'ok': True})
    assert approval_markup_confirmed(400, {
        'ok': False, 'description': 'Bad Request: message is not modified: reply markup is the same',
    })
    assert not approval_markup_confirmed(400, {'ok': False, 'description': 'Bad Request: message to edit not found'})


def test_story_evidence_uses_the_bound_scene_plan_without_numeric_scores(package):
    root, request = package
    profile = 'story_explainer_v1'
    request['production_profile'] = profile
    platforms = ('youtube_shorts', 'tiktok')
    text = {'script': 'Ein geprüfter deutscher Sprechertext.'}
    variant = {'text_package': text, 'audio': {'postmux_transcript_validation': {'passed': True}},
               'render': {'asset_report': [{'subtitle_present': True}]}}
    job = {'github_run_id': 100, 'production_profile': profile, 'render_status': 'DONE',
           'quality_report': {'passed': True}, 'variants': dict.fromkeys(platforms, variant),
           'text_package': {'retention_contract_v5': {key: request[key] for key in ('request_id', 'source_context_sha256')}},
           'story_plan': {'language': 'de', 'scenes': [{'id': 'hook', 'spoken': text['script']}]}}
    audit = {'passed': True, 'visual_review': {'passed': True},
             'audio_reports': dict.fromkeys(platforms, {'passed': True})}
    gate = {'passed': True, 'quality_gates_weakened': False, 'targets': platforms, 'gate_version': profile}
    for name, value in [('job.json', job), ('preapproval_ai_audit.json', audit), ('publication_quality_gate.json', gate)]:
        (root / name).write_text(json.dumps(value))
    for name in ('short_youtube.mp4', 'short_tiktok.mp4'):
        (root / name).write_bytes(b'x' * 500001)
    decision = pending(root, request, 100, 200, 'a' * 40)
    report = collect(root, request, decision, 1)
    assert report['scores'] == []
    assert {'script', 'scenes', 'voice', 'visuals', 'captions', 'render', 'quality'} <= {
        row['id'] for row in report['stations']}


@pytest.mark.parametrize(('delivery_id', 'event', 'trigger_id', 'expected'), [
    (None, 'workflow_run', '100', 'review_id=100\n'),
    (150, 'workflow_run', '150', 'review_id=100\n'),
    (150, 'workflow_run', '100', ''),
    (150, 'workflow_run', '151', ''),
    (150, 'workflow_dispatch', '100', 'review_id=100\n'),
    (150, 'workflow_dispatch', '150', ''),
])
def test_review_workflow_resolves_the_original_review_after_delivery_retry(
        package, delivery_id, event, trigger_id, expected):
    root, request = package
    if delivery_id is not None:
        request['production_completion']['delivery_run_id'] = delivery_id
    requests_dir = root / 'requests'
    requests_dir.mkdir()
    (requests_dir / 'request.json').write_text(json.dumps(request), encoding='utf-8')
    output = root / 'output'
    output.touch()
    step = WORKFLOW.read_text(encoding='utf-8').split('id: review\n', 1)[1]
    script = step.split('run: |\n', 1)[1].split('\n      - name:', 1)[0]
    result = subprocess.run(['bash', '-c', textwrap.dedent(script)], cwd=root,
                            env={**os.environ, 'GITHUB_EVENT_NAME': event, 'EVENT_REVIEW': trigger_id,
                                 'GITHUB_OUTPUT': str(output)}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert output.read_text(encoding='utf-8') == expected
    if expected:
        decision = pending(root, request, 100, 200, 'a' * 40)
        assert decision['telegram_message_id'] == 234 and decision['state'] == 'PENDING'


def test_evidence_verifies_successful_redelivery_and_uses_original_attempt(package):
    _, request = package
    request['production_completion']['delivery_run_id'] = 150
    runs = {
        100: {'id': 100, 'status': 'completed', 'conclusion': 'failure', 'run_attempt': 2},
        150: {'id': 150, 'status': 'completed', 'conclusion': 'success', 'run_attempt': 1},
    }
    assert evidence_attempt(request, runs.__getitem__) == 2
    runs[150]['conclusion'] = 'failure'
    with pytest.raises(ValueError, match='CONTABO_REVIEW_DELIVERY_RUN_UNVERIFIED'):
        evidence_attempt(request, runs.__getitem__)
