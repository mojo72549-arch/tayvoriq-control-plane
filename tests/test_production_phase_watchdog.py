from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from tayvoriq_production_watchdog import assess,due,limits_from_history,operator_event,reconcile

NOW=datetime(2026,11,30,8,0,tzinfo=timezone.utc)
BIND={"request_id":"test-case","source_context_sha256":"a"*64}
PTR={**BIND,"state":"ACTIVE","execution_backend":"contabo_private_runner","golden_path_run_id":33,"execution_run_id":41}
RUN={"id":33,"status":"in_progress","run_started_at":(NOW-timedelta(minutes=12)).isoformat()}
REC={**BIND,"schema":"tayvoriq-contabo-worker-v1","status":"RUNNING","controller_run_id":33,"worker_run_id":41}
def journal(age,elapsed):
    event={"phase":"render","status":"started","at":(NOW-timedelta(seconds=elapsed)).isoformat(),"call_id":"encoded"}
    return {**BIND,"schema":"tayvoriq-production-progress-v1","run_id":33,"run_attempt":1,
        "current":event,"events":[event],"observed_at":(NOW-timedelta(seconds=age)).isoformat(),"updated_at":NOW.isoformat()}

def test_polled_view_cannot_refresh_lost_worker_and_direct_read_may_resume():
    stale=journal(180,400)
    assert assess(PTR,RUN,REC,stale,{},NOW)["reason"]=="PRODUCER_HEARTBEAT_MISSING"
    result={"reason":"VERIFIED_CONTABO_OWNER_ACTIVE"}
    reconcile(result,PTR,RUN,REC,stale,NOW,lambda p,t:(REC,journal(2,400),{"id":41,"status":"in_progress"}),{})
    assert result["state"]=="RUNNING" and result["production_watchdog"]["last_progress_at"] is None
    reconcile({"reason":"TIMED_OUT"},PTR,RUN,REC,stale,NOW,lambda *args:1/0,{})

def test_long_active_render_keeps_ownership_until_its_declared_process_limit():
    live=journal(10,155)
    history={"render":{"samples":6,"p95_seconds":80}}
    assert assess(PTR,RUN,REC,live,history,NOW)["reason"]=="PHASE_SLOW_WITH_HEARTBEAT"
    live["current"]["timeout_seconds"]=150
    assert assess(PTR,RUN,REC,live,history,NOW)["reason"]=="PHASE_PROCESS_LIMIT"
    wrong={**live,"source_context_sha256":"b"*64}
    assert assess(PTR,RUN,REC,wrong,history,NOW)["worker_heartbeat_at"] is None
    assert assess(PTR,RUN,REC,wrong,history,NOW)["reason"]=="JOURNAL_BINDING_MISMATCH"


def test_active_heartbeat_does_not_hide_failed_stale_or_unhanded_off_work():
    live=journal(3,415)
    failed={**live["current"],"status":"failed"}
    finish={**live["current"],"status":"completed","at":(NOW-timedelta(minutes=5)).isoformat()}
    assert assess(PTR,RUN,REC,{**live,"current":failed,"events":[failed]}, {}, NOW)["reason"]=="PHASE_FAILURE_REPORTED"
    assert assess(PTR,RUN,REC,{**live,"events":[live["current"],finish]}, {}, NOW)["reason"]=="PHASE_STATUS_CONTRADICTION"
    assert assess(PTR,RUN,REC,{**live,"current":None,"events":[finish]}, {}, NOW)["reason"]=="PHASE_HANDOFF_STALLED"

    result={"reason":"VERIFIED_CONTABO_OWNER_ACTIVE"}
    reconcile(result,PTR,RUN,REC,{**live,"current":failed,"events":[failed]},NOW,
        lambda *args:(REC,journal(2,20),{"id":41,"status":"in_progress"}),{},
        lambda *args: (_ for _ in ()).throw(AssertionError("an active worker must never be rerun")))
    assert result["production_watchdog"]["reason"]=="PRODUCER_HEARTBEAT_CONFIRMED"

def test_finish_only_recovery_is_bound_to_completed_worker_and_a_missing_result_escalates():
    result={"reason":"VERIFIED_CONTABO_OWNER_ACTIVE"}
    stale=journal(700,720)
    actions=[]
    def restore(pointer,worker,receipt,token):
        actions.append((pointer["request_id"],worker["id"]))
        return "FINALIZER_RETRY_REQUESTED"
    reconcile(result,PTR,RUN,REC,stale,NOW,lambda *a:(REC,stale,{"id":41,"status":"completed","conclusion":"failure"}),{},restore)
    assert actions==[("test-case",41)] and result["production_watchdog"]["recovery_action"]=="FINALIZER_RETRY_REQUESTED"
    result={"reason":"VERIFIED_CONTABO_OWNER_ACTIVE"}
    reconcile(result,PTR,RUN,REC,stale,NOW,lambda *a:({},{},{}),{},restore)
    assert result["state"]=="EXTERNAL_BLOCKER" and "Ergebnisbeleg" in operator_event(result)["decision_required"]
    assert actions==[("test-case",41)]

def test_phase_limits_require_completed_matching_measurements(tmp_path):
    files=[]
    for i in range(3):
        obj=journal(0,0)
        end={**obj["current"],"at":(NOW+timedelta(seconds=i+8)).isoformat(),"status":"completed"}
        obj["events"].extend([end,{**end,"call_id":"unseen"}])
        path=tmp_path/f"{i}.json";path.write_text(json.dumps(obj));files.append(path)
    assert limits_from_history(files)=={"render":{"samples":3,"p95_seconds":10}}
    assert limits_from_history(files[:2])=={}

def test_scheduler_event_cannot_take_over_another_request():
    state={"decision_owner":"tayvoriq-agent-orchestrator-v2","request_id":"test-case","run_id":"33",
        "production_watchdog":{"phase":"voice"},"next_check_at":NOW.isoformat()}
    payload={**BIND,"controller_run_id":33,"scheduled_epoch":int(NOW.timestamp())}
    assert due(payload,PTR,state,NOW)
    assert not due({**payload,"source_context_sha256":"c"*64},PTR,state,NOW)
    assert not due(payload,PTR,state,NOW+timedelta(minutes=6))
