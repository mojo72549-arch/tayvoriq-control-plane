"""Keep an operator-requested story rebuild bound to the delivered, rejected version."""
import hashlib
import json


def reconcile(result, pointer, request, decision):
    completion = request.get('production_completion') or {}
    rework = decision.get('rework') or {}
    run = pointer.get('golden_path_run_id')
    if not (pointer.get('schema') == 'tayvoriq-active-production-request-v1'
            and pointer.get('state') == 'COMPLETED' and type(run) is int and run > 0
            and request.get('golden_path_run_id') == run
            and pointer.get('request_id') == request.get('request_id') == decision.get('request_id')
            and pointer.get('source_context_sha256') == request.get('source_context_sha256') == decision.get('source_context_sha256')
            and pointer.get('source_context_sha256')
            and all(pointer.get(k) and pointer[k] == request.get(k) for k in ('approval_key','contract_sha256'))
            and decision.get('schema') == 'tayvoriq-artifact-approval'
            and decision.get('state') == 'REJECTED' and str(decision.get('review_id')) == str(run)
            and completion.get('state') == 'REVIEW_READY' and completion.get('golden_path_run_id') == run
            and completion.get('quality_gates_weakened') is False
            and type(completion.get('telegram_message_id')) is int and completion['telegram_message_id'] > 0
            and decision.get('telegram_message_id') == completion['telegram_message_id']
            and rework.get('schema') == 'tayvoriq-story-rework-v1'
            and rework.get('state') == 'REFERENCE_REQUIRED' and rework.get('reference_verified') is False
            and rework.get('production_started') is False and rework.get('publish_allowed') is False
            and decision.get('decision_id') and decision.get('decided_at') and decision.get('rejection_reason')):
        return False
    result.update(action='NONE', state='REJECTED', reason='STORY_STYLE_REFERENCE_REQUIRED',
                  dispatch_verified=False, next_check_at=None,
                  review_rework={**decision, 'controller_run_id':run,
                                 'worker_run_id':pointer.get('execution_run_id')})
    result['decision_key'] = hashlib.sha256(decision['decision_id'].encode()).hexdigest()
    return True


def operator_event(result):
    decision = result['review_rework']
    rework = decision['rework']
    event = {k:decision[k] for k in ('request_id','source_context_sha256','controller_run_id','worker_run_id')}
    event.update(schema='tayvoriq-contabo-operator-event-v1', diagnostic_operation='review_rework',
        state='REFERENCE_REQUIRED', owner=rework['owner'], happened_at=decision['decided_at'],
        done='Deine Ablehnung und der Auftrag zur vollständigen Überarbeitung sind gespeichert.',
        cause=decision['rejection_reason'], next=rework['next_action'],
        next_proof='Referenzvideo und daraus abgeleiteter Szenen- und Figurenplan.',
        decision_required='Link oder Dateiname des gemeinten Referenzvideos zuordnen.',
        user_action_required=True, next_check_at=None,
        review_forecast='Eine neue Videofassung ist noch nicht produziert. Es gibt noch keinen bestätigten Liefertermin.')
    event['text']='\n'.join(('TAYVORIQ · Video abgelehnt · Überarbeitung',result.get('topic',decision['request_id']),
        event['done'],event['cause'],event['next'],event['review_forecast'],
        'Aktueller Stand und bisherige Fassung: https://tayvoriq-control-center.vercel.app'))
    event['id']=hashlib.sha256(json.dumps(event,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    return event
