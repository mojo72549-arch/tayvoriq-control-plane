"""Bind private computation to one public controller and unchanged editorial evidence."""
import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

if __package__:
    from .tayvoriq_scheduled_render import scheduled_authority
    from .tayvoriq_story_profile import approved_story
else:
    from tayvoriq_scheduled_render import scheduled_authority
    from tayvoriq_story_profile import approved_story

STUDIO = 'mojo72549-arch/shorts-agent-studio'
POINTER = Path('.github/state/tayvoriq-active-production-request.json')

def read(path):
    return json.loads(Path(path).read_text())

def write(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n')

def production_pin(request):
    story = approved_story(request)
    green = read('config/tayvoriq-story-profile.json' if story else '.github/state/tayvoriq-production-green.json')
    if story and (request.get('scene_rework_route') or request.get('series_pilot_route')):
        if __package__:
            from .tayvoriq_review_rework import verified_free_rework_route
        else:
            from tayvoriq_review_rework import verified_free_rework_route
        green={**green,**verified_free_rework_route(request)}
    if story and request.get('active_story_implementation_sha'):
        selected = request['active_story_implementation_sha']
        assert isinstance(selected,str) and re.fullmatch('[a-f0-9]{40}',selected), 'STORY_IMPLEMENTATION_PIN_INVALID'
        assert not (request.get('scene_rework_route') or request.get('series_pilot_route')) or selected==green['implementation_sha'], 'STORY_FREE_SCENE_PIN_CHANGED'
        green = {**green,'implementation_sha':selected}
    return green

def identity(request, pointer):
    assert request['request_id'] == pointer['request_id'], 'REQUEST_MISMATCH'
    for key in ('source_context_sha256', 'contract_sha256', 'approval_key'):
        assert request[key] and request[key] == pointer[key], 'BINDING_MISMATCH:'+key
    actual = hashlib.sha256(json.dumps(request['source_context'], ensure_ascii=False,
        sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    assert actual == request['source_context_sha256'], 'SOURCES_CHANGED'
    assert request['source_context'].get('quality_gates_weakened') is not True
    assert request.get('quality_gates_weakened') is not True
    assert request.get('approved_at') and (request.get('telegram_message_id') or scheduled_authority(request) or approved_story(request)), 'APPROVAL_MISSING'

def prepare(request,pointer,controller):
    identity(request,pointer)
    assert not request.get('production_completion',{}).get('telegram_message_id'), 'ALREADY_DELIVERED'
    previous=int(request['golden_path_run_id'])
    if previous!=controller:
        request['previous_golden_path_run_ids']=list(dict.fromkeys(request.get('previous_golden_path_run_ids',[])+[previous]))
    request.update(status='DISPATCHED',golden_path_run_id=controller,execution_backend='contabo_private_runner')
    pointer.update(golden_path_run_id=controller,execution_backend='contabo_private_runner',execution_repository=STUDIO,
        execution_run_id=None,allow_recovery=False,reason='contabo-handoff-preparing',updated_at=datetime.now(timezone.utc).isoformat())

def bind(request, pointer, controller, worker, release):
    identity(request, pointer)
    assert not request.get('production_completion', {}).get('telegram_message_id'), 'ALREADY_DELIVERED'
    assert pointer['state'] == 'ACTIVE' and controller > 0 and worker > 0
    previous = int(request['golden_path_run_id'])
    if previous != controller:
        request['previous_golden_path_run_ids'] = list(dict.fromkeys(
            request.get('previous_golden_path_run_ids', []) + [previous]))
    handoff = dict(schema='tayvoriq-contabo-handoff-v1', controller_run_id=controller,
        worker_run_id=worker, execution_repository=STUDIO, checkpoint_release=release,
        request_id=request['request_id'], source_context_sha256=request['source_context_sha256'],
        contract_sha256=request['contract_sha256'], quality_gates_weakened=False)
    checkpoint=Path('implementation/out/recovery-checkpoint/meta.json')
    if checkpoint.is_file():
        meta=read(checkpoint)
        assert meta['source_context_sha256']==request['source_context_sha256']
        handoff['checkpoint_parent']=dict(run_id=int(meta['run_id']),run_attempt=int(meta['run_attempt']),source_request_id=request['request_id'],source_context_sha256=meta['source_context_sha256'],verified_recovery=True)
    green=production_pin(request)
    repair = request.get('quality_recovery') or {}
    pinned_retry = repair.get('repair_kind') in {'PRE_VOICE_RESTART', 'PRE_VOICE_CTA_RESTART', 'EV_VISUAL_CHECKPOINT_RECOVERY'}
    if (pinned_retry or repair.get('ev_two_scene_plan_verified') is True) and repair.get('controller_run_id') == controller:
        assert repair['next_implementation_sha'] == green['implementation_sha'], 'PRE_VOICE_RESTART_PIN_CHANGED'
    completeness = request.get('native_speech_completeness_repair') or {}
    if completeness.get('controller_run_id') == controller:
        from tayvoriq_native_completeness_repair_v1 import PRESERVED_FIELDS, verify_runtime_completeness, digest
        assert completeness['state'] == 'DISPATCHED'
        assert completeness['next_implementation_sha'] == green['implementation_sha']
        assert completeness.get('worker_run_id') in {0, worker}, 'NATIVE_COMPLETENESS_WORKER_ALREADY_BOUND'
        assert all(digest(request[name]) == completeness['preserved_claims_content_sha256'][name]
                   for name in PRESERVED_FIELDS), 'NATIVE_COMPLETENESS_PARENT_CLAIMS_CHANGED'
        bound = {**completeness, 'worker_run_id': worker}
        verify_runtime_completeness(request['editorial_recovery'], request['calibrated_native_delivery'], bound,
            controller=controller, worker=worker, implementation=green['implementation_sha'],
            reusable_workflow_pin=completeness['reusable_workflow_pin'],
            bootstrap_continuation=request['calibrated_native_bootstrap_continuation'])
        completeness['worker_run_id'] = worker
    bootstrap = request.get('calibrated_native_bootstrap_continuation') or {}
    if bootstrap.get('controller_run_id') == controller:
        from tayvoriq_calibrated_bootstrap_continuation_v1 import PRESERVED_FIELDS, project_bootstrap_delivery, digest
        assert bootstrap['state'] == 'DISPATCHED'
        assert bootstrap['next_implementation_sha'] == green['implementation_sha']
        assert bootstrap.get('worker_run_id') in {0, worker}, 'BOOTSTRAP_WORKER_ALREADY_BOUND'
        assert all(digest(request[name]) == bootstrap['preserved_claims_content_sha256'][name]
                   for name in PRESERVED_FIELDS), 'BOOTSTRAP_PARENT_CLAIMS_CHANGED'
        bound = {**bootstrap, 'worker_run_id': worker}
        project_bootstrap_delivery(request['editorial_recovery'], request['calibrated_native_delivery'], bound,
            controller=controller, worker=worker, worker_attempt=1,
            implementation=green['implementation_sha'], reusable_workflow_pin=bootstrap['reusable_workflow_pin'])
        bootstrap['worker_run_id'] = worker
    calibrated = request.get('calibrated_native_delivery') or {}
    if calibrated.get('controller_run_id') == controller:
        assert calibrated['state'] == 'DISPATCHED'
        assert calibrated['next_implementation_sha'] == green['implementation_sha']
        assert calibrated.get('worker_run_id') in {0, worker}, 'CALIBRATED_NATIVE_WORKER_ALREADY_BOUND'
        calibrated['worker_run_id'] = worker
    technical = request.get('editorial_cpu_recovery') or {}
    if technical.get('controller_run_id') == controller:
        assert technical['state'] == 'DISPATCHED'
        assert technical['next_implementation_sha'] == green['implementation_sha']
        assert technical.get('worker_run_id') in {0, worker}, 'TECHNICAL_WORKER_ALREADY_BOUND'
        technical['worker_run_id'] = worker
    recovery=request.get('codefix_recovery',{})
    previous_implementation=recovery.get('replay_implementation_sha')
    if previous_implementation and previous_implementation!=green['implementation_sha']:
        request.setdefault('state_history',[]).append(dict(state='CHECKPOINT_PROVENANCE_RECORDED',
            at=datetime.now(timezone.utc).isoformat(),actor='contabo-controller',meta=dict(
                replay_implementation_sha=previous_implementation,
                golden_path_run_id=recovery.get('replay_run_id'),quality_gates_weakened=False)))
    recovery.update(status='REPLAY_DISPATCHED',request_substate='DISPATCHED',replay_run_id=controller,
        replay_implementation_sha=green['implementation_sha'],codefix_detection_reason='production-green-implementation-changed',
        active_pointer_verified=True,exact_source_request_required=True,same_generation_replay_required=True,
        quality_gates_weakened=False)
    request['codefix_recovery']=recovery
    request.update(status='DISPATCHED', golden_path_run_id=controller,
        execution_backend='contabo_private_runner', contabo_handoff=handoff)
    pointer.update(golden_path_run_id=controller, execution_backend='contabo_private_runner',
        execution_repository=STUDIO, execution_run_id=worker, allow_recovery=False,
        reason='contabo-controller-owns-private-computation', updated_at=datetime.now(timezone.utc).isoformat())

def verify(request, pointer, controller, worker, manifest=None):
    identity(request, pointer)
    handoff = request['contabo_handoff']
    assert handoff['schema'] == 'tayvoriq-contabo-handoff-v1'
    assert pointer['state'] == 'ACTIVE' and pointer['execution_backend'] == 'contabo_private_runner'
    assert int(request['golden_path_run_id']) == int(pointer['golden_path_run_id']) == controller
    assert handoff['controller_run_id'] == controller
    assert handoff['worker_run_id'] == pointer['execution_run_id'] == worker
    assert pointer['execution_repository'] == handoff['execution_repository'] == STUDIO
    assert handoff['source_context_sha256'] == request['source_context_sha256']
    assert handoff['contract_sha256'] == request['contract_sha256']
    assert handoff['quality_gates_weakened'] is False
    if manifest is not None:
        story = approved_story(request)
        green = production_pin(request)
        assert manifest['implementation_sha'] == green['implementation_sha']
        if story:
            assert green['enabled'] is True and green['contract_tests_passed'] is True
            assert manifest['production_profile'] == 'story_explainer_v1'
        else:
            assert green['full_preflight_passed'] is True and green['quality_gates_weakened'] is False
        assert manifest['lightweight_preflight_passed'] is True
        assert manifest['quality_gates_weakened'] is False

def delivery_worker_receipt(request, controller, worker, receipt):
    expected = dict(schema='tayvoriq-contabo-worker-v1', status='SUCCEEDED',
        request_id=request['request_id'], source_context_sha256=request['source_context_sha256'],
        controller_run_id=controller, worker_run_id=worker, result_release=f'contabo-result-{controller}')
    assert all(receipt.get(key) == value for key, value in expected.items()), 'REVIEW_WORKER_RECEIPT_MISMATCH'
    return expected


def main():
    p=argparse.ArgumentParser()
    p.add_argument('operation', choices=['prepare','bind','verify','finalize'])
    p.add_argument('--request', required=True)
    p.add_argument('--controller', type=int, required=True)
    p.add_argument('--worker', type=int, required=True)
    p.add_argument('--release', default='')
    p.add_argument('--manifest')
    p.add_argument('--message', type=int)
    p.add_argument('--delivery-run', type=int)
    p.add_argument('--worker-receipt')
    a=p.parse_args(); request=read(a.request); pointer=read(POINTER)
    if a.operation=='prepare':
        prepare(request,pointer,a.controller)
    elif a.operation=='bind':
        bind(request,pointer,a.controller,a.worker,a.release)
    else:
        verify(request,pointer,a.controller,a.worker,read(a.manifest) if a.manifest else None)
        if a.operation=='finalize':
            assert a.message and a.message>0, 'TELEGRAM_RECEIPT_REQUIRED'
            assert a.worker_receipt, 'REVIEW_WORKER_RECEIPT_REQUIRED'
            worker_receipt = delivery_worker_receipt(request, a.controller, a.worker, read(a.worker_receipt))
            write(Path('run-status/contabo') / f'{a.controller}.json', worker_receipt)
            now=datetime.now(timezone.utc).isoformat()
            request['production_completion']=dict(state='REVIEW_READY',golden_path_run_id=a.controller,
                telegram_message_id=a.message, completed_at=now, quality_gates_weakened=False)
            if a.delivery_run and a.delivery_run != a.controller:
                request['production_completion']['delivery_run_id'] = a.delivery_run
            pointer.update(state='COMPLETED',reason='contabo-review-delivered',completed_at=now,updated_at=now)
    if a.operation!='verify':
        write(a.request,request);write(POINTER,pointer)
    print('CONTABO_'+a.operation.upper()+'_VERIFIED')

if __name__=='__main__':
    main()
