import copy
import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_review_rework import reconcile, operator_event


def inputs():
    pointer=dict(schema='tayvoriq-active-production-request-v1',state='COMPLETED',golden_path_run_id=10,execution_run_id=11,
                 approval_key='original-approval',contract_sha256='b'*64,
                 request_id='story-example',source_context_sha256='a'*64)
    request={**pointer,'production_completion':dict(state='REVIEW_READY',golden_path_run_id=10,
        telegram_message_id=123,quality_gates_weakened=False)}
    decision=dict(schema='tayvoriq-artifact-approval',state='REJECTED',review_id='10',request_id='story-example',
        source_context_sha256='a'*64,telegram_message_id=123,decision_id='user-rejection',decided_at='2026-11-30T16:00:00Z',
        rejection_reason='Passende bewegte Szenen und konsistente Figur fehlen.',
        rework=dict(schema='tayvoriq-story-rework-v1',state='REFERENCE_REQUIRED',reference_verified=False,
            production_started=False,publish_allowed=False,owner='TAYVORIQ',next_action='Referenzvideo zuordnen.'))
    return pointer,request,decision


def test_rejection_uses_existing_orchestrator_without_claiming_a_running_repair():
    result={'topic':'Wie die Eisenbahn unsere Uhrzeit veränderte'}
    assert reconcile(result,*inputs())
    assert result['action']=='NONE' and result['state']=='REJECTED' and result['next_check_at'] is None
    event=operator_event(result)
    assert event['diagnostic_operation']=='review_rework'
    assert 'noch nicht produziert' in event['text'] and event['user_action_required'] is True
    again=copy.deepcopy(result);again['checked_at']='2026-11-30T17:00:00Z'
    assert operator_event(again)['id']==event['id']


@pytest.mark.parametrize('field,value',[('request_id','other'),('source_context_sha256','b'*64),
    ('telegram_message_id',999),('review_id','99'),('state','APPROVED')])
def test_foreign_or_approved_decisions_cannot_request_a_rework(field,value):
    pointer,request,decision=inputs();decision[field]=value
    result={'action':'NONE','state':'REVIEW_READY'}
    assert not reconcile(result,pointer,request,decision)
    assert 'review_rework' not in result
